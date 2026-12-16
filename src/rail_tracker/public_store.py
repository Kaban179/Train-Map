"""Public-only SQLite snapshots; a batch is published in one transaction."""
import hashlib
import json
import sqlite3
from contextlib import nullcontext, closing
from datetime import datetime, timezone

from rail_tracker.contracts import Journey, ScheduleObservation


class PublicStore:
    def __init__(self, path):
        self.path = str(path)
        with closing(self.connect()) as db, db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if tables - {'snapshots', 'current_snapshot', 'public_store_marker', 'source_state', 'response_cache', 'snapshot_scopes', 'public_scope_state', 'snapshot_categories', 'journey_identity_evidence', 'journey_identity_records', 'journey_identity_fingerprints', 'journey_identity_revision', 'journey_identity_ambiguities', 'identity_migration_copy_marker'}:
                raise ValueError('database is not an isolated public store')
            if tables and 'public_store_marker' not in tables:
                raise ValueError('unmarked database is not a public store')
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS public_store_marker (id INTEGER PRIMARY KEY CHECK(id=1));
                INSERT OR IGNORE INTO public_store_marker VALUES (1);
                CREATE TABLE IF NOT EXISTS snapshots (
                    revision TEXT PRIMARY KEY, received_at TEXT NOT NULL,
                    coverage TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS current_snapshot (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS source_state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_attempt TEXT, failure TEXT);
                CREATE TABLE IF NOT EXISTS response_cache (cache_key TEXT PRIMARY KEY, received_at TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS public_scope_state (corridor TEXT NOT NULL, day TEXT NOT NULL, last_attempt TEXT NOT NULL, failure TEXT, PRIMARY KEY(corridor, day));
                CREATE TABLE IF NOT EXISTS snapshot_categories (revision TEXT PRIMARY KEY, categories TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS snapshot_scopes (corridor TEXT NOT NULL, day TEXT NOT NULL, revision TEXT NOT NULL, PRIMARY KEY(corridor, day));
            ''')
            from rail_tracker.public_identity import create_schema
            create_schema(db)
            # Upgrade pre-index public stores once; subsequent status reads only metadata.
            missing = db.execute('SELECT s.revision, s.payload FROM snapshots s LEFT JOIN snapshot_categories m ON m.revision=s.revision WHERE m.revision IS NULL').fetchall()
            for revision, encoded in missing:
                payload = json.loads(encoded)
                categories = sorted({j['category'] for j in payload.get('journeys', [])} | {o['category'] for o in payload.get('observations', [])})
                db.execute('INSERT OR IGNORE INTO snapshot_categories VALUES (?, ?)', (revision, json.dumps(categories)))

    def connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def identity_batch(self):
        from rail_tracker.public_identity import IdentityBatch
        from pathlib import Path
        db = sqlite3.connect(Path(self.path).resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
        try:
            return IdentityBatch(db)
        except BaseException:
            db.close()
            raise

    def publish(self, journeys, received_at, coverage='partial', *, cancelled=(), aliases=None, source_refreshed=True, observations=(), rejected_threads_count=0, scope=None, journey_receipts=None, identity_batch=None, _db=None):
        if received_at.tzinfo is None or received_at.utcoffset() is None:
            raise ValueError('received_at must be timezone-aware')
        if coverage not in ('partial', 'complete', 'unknown', 'unavailable'):
            raise ValueError('invalid coverage')
        parsed = [Journey.model_validate(j) for j in journeys]
        if len({j.id for j in parsed}) != len(parsed):
            raise ValueError('duplicate journey identity')
        ids = {j.id for j in parsed}
        cancelled = sorted(cancelled)
        aliases = aliases or {}
        if len(set(cancelled)) != len(cancelled) or not set(cancelled) <= ids or not isinstance(aliases, dict) or not set(aliases) <= ids:
            raise ValueError('invalid snapshot metadata')
        if any(not isinstance(v, list) or not v or any(not isinstance(x, str) or not x for x in v) or len(set(v)) != len(v) for v in aliases.values()):
            raise ValueError('invalid aliases')
        observed = [ScheduleObservation.model_validate(o) for o in observations]
        if len({o.id for o in observed}) != len(observed) or any(o.linked_journey_id is not None and o.linked_journey_id not in ids for o in observed):
            raise ValueError('invalid observation identity or link')
        if type(rejected_threads_count) is not int or rejected_threads_count < 0:
            raise ValueError('invalid rejected thread count')
        journey_receipts = journey_receipts or {}
        if not set(journey_receipts) <= ids or any(v.tzinfo is None or v.utcoffset() is None for v in journey_receipts.values()):
            raise ValueError('invalid journey receipts')
        payload = json.dumps({'journeys': [j.model_dump(mode='json') for j in parsed], 'cancelled': cancelled, 'aliases': aliases, 'observations': [o.model_dump(mode='json') for o in observed], 'rejected_threads_count': rejected_threads_count, 'journey_receipts': {k: v.astimezone(timezone.utc).isoformat() for k, v in journey_receipts.items()}}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        receipt = received_at.astimezone(timezone.utc).isoformat()
        revision = hashlib.sha256((payload + '\n' + receipt + '\n' + coverage).encode()).hexdigest()
        with (self.connect() if _db is None else nullcontext(_db)) as db:
            if _db is None:
                db.execute('BEGIN IMMEDIATE')
            if identity_batch is not None:
                identity_batch.commit(db, ids)
            db.execute('INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?)',
                       (revision, receipt, coverage, payload))
            categories = sorted({j.category for j in parsed} | {o.category for o in observed})
            db.execute('INSERT OR IGNORE INTO snapshot_categories VALUES (?, ?)', (revision, json.dumps(categories)))
            if scope is None:
                db.execute('INSERT INTO current_snapshot VALUES (1, ?) ON CONFLICT(singleton) DO UPDATE SET revision=excluded.revision', (revision,))
            else:
                corridor, day = scope
                if any(j.corridor_id != corridor for j in parsed) or any(o.corridor_id != corridor for o in observed):
                    raise ValueError('scope mismatch')
                db.execute('INSERT INTO snapshot_scopes VALUES (?, ?, ?) ON CONFLICT(corridor, day) DO UPDATE SET revision=excluded.revision', (corridor, day, revision))
            if scope is not None and source_refreshed:
                db.execute('INSERT INTO public_scope_state VALUES (?, ?, ?, NULL) ON CONFLICT(corridor, day) DO UPDATE SET last_attempt=excluded.last_attempt, failure=NULL', (*scope, receipt))
            if scope is None and source_refreshed:
                db.execute('INSERT INTO source_state VALUES (1, ?, NULL) ON CONFLICT(singleton) DO UPDATE SET last_attempt=excluded.last_attempt, failure=NULL', (receipt,))
        return revision

    def publish_many(self, batches):
        """Publish scoped batches together if their expected revisions still match."""
        batches = [dict(batch) for batch in batches]
        scopes = [tuple(batch['scope']) for batch in batches]
        if len(set(scopes)) != len(scopes):
            raise ValueError('duplicate scope')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for batch, scope in zip(batches, scopes):
                expected = batch.pop('expected_revision')
                row = db.execute('SELECT revision FROM snapshot_scopes WHERE corridor=? AND day=?', scope).fetchone()
                if (row[0] if row else None) != expected:
                    raise ValueError('snapshot revision changed')
            identities = {}
            for batch in batches:
                staged = batch.pop('identity_batch', None)
                if staged is not None:
                    identities.setdefault(staged, set()).update(Journey.model_validate(j).id for j in batch['journeys'])
            for staged, ids in identities.items():
                staged.commit(db, ids)
            return [self.publish(**batch, _db=db) for batch in batches]

    def scoped(self, corridor, day):
        return ScopedPublicStore(self, corridor, day)

    def import_legacy(self, corridor, today, timezone_name):
        from datetime import date, timedelta
        from zoneinfo import ZoneInfo
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT s.revision, s.payload FROM snapshots s JOIN current_snapshot c ON c.revision=s.revision WHERE c.singleton=1').fetchone()
            if not row:
                return
            payload = json.loads(row[1])
            items = payload['journeys'] + payload.get('observations', [])
            if not items or not all(item['corridor_id'] == corridor for item in items):
                return
            journey_days = {}
            for journey in payload['journeys']:
                days = {journey['service_date']}
                for stop in journey['stops']:
                    for key in ('arrival_utc', 'departure_utc'):
                        if stop.get(key):
                            days.add(datetime.fromisoformat(stop[key].replace('Z', '+00:00')).astimezone(ZoneInfo(timezone_name)).date().isoformat())
                journey_days[journey['id']] = days
            days = set().union(*journey_days.values()) if journey_days else set()
            days.update(o['query_date'] for o in payload.get('observations', []))
            original = db.execute('SELECT received_at, coverage FROM snapshots WHERE revision=?', (row[0],)).fetchone()
            for day in sorted(days):
                obs = [o.copy() for o in payload.get('observations', []) if o['query_date'] == day]
                ids = {j['id'] for j in payload['journeys'] if day in journey_days[j['id']]}
                ids.update(o['linked_journey_id'] for o in obs if o.get('linked_journey_id'))
                part = dict(payload)
                part['journeys'] = [j for j in payload['journeys'] if j['id'] in ids]
                part['observations'] = obs
                part['cancelled'] = [i for i in payload['cancelled'] if i in ids]
                part['aliases'] = {k: v for k, v in payload['aliases'].items() if k in ids}
                part['journey_receipts'] = {k: v for k, v in payload.get('journey_receipts', {}).items() if k in ids}
                encoded = json.dumps(part, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
                revision = hashlib.sha256((encoded + '\n' + original[0] + '\n' + original[1]).encode()).hexdigest()
                db.execute('INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?)', (revision, original[0], original[1], encoded))
                categories = sorted({j['category'] for j in part['journeys']} | {o['category'] for o in obs})
                db.execute('INSERT OR IGNORE INTO snapshot_categories VALUES (?, ?)', (revision, json.dumps(categories)))
                db.execute('INSERT OR IGNORE INTO snapshot_scopes VALUES (?, ?, ?)', (corridor, day, revision))
            db.execute('DELETE FROM current_snapshot WHERE singleton=1')

    def prune(self, corridor, oldest_day, at):
        """Keep the previous local date for overnight journeys and bounded cache."""
        from datetime import timedelta
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT p.day, s.payload FROM snapshot_scopes p JOIN snapshots s ON s.revision=p.revision WHERE p.corridor=? AND p.day<?', (corridor, str(oldest_day))).fetchall()
            for day, encoded in old:
                journeys = json.loads(encoded).get('journeys', [])
                def active(journey):
                    last = journey.get('stops', [])[-1:]
                    if not last:
                        return True
                    end = last[0].get('arrival_utc') or last[0].get('departure_utc')
                    return end is None or datetime.fromisoformat(end.replace('Z', '+00:00')) >= at
                if not any(active(journey) for journey in journeys):
                    db.execute('DELETE FROM snapshot_scopes WHERE corridor=? AND day=?', (corridor, day))
            db.execute('DELETE FROM public_scope_state WHERE corridor=? AND day<?', (corridor, str(oldest_day)))
            db.execute('DELETE FROM snapshots WHERE revision NOT IN (SELECT revision FROM snapshot_scopes UNION SELECT revision FROM current_snapshot)')
            db.execute('DELETE FROM snapshot_categories WHERE revision NOT IN (SELECT revision FROM snapshots)')
            db.execute('DELETE FROM response_cache WHERE received_at<?', ((at - timedelta(hours=48)).isoformat(),))

    def prune_disabled(self, enabled_corridors):
        enabled = set(enabled_corridors)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT s.revision, s.received_at, s.coverage, s.payload FROM snapshots s JOIN current_snapshot c ON c.revision=s.revision WHERE c.singleton=1').fetchone()
            if row:
                payload = json.loads(row[3])
                journeys = payload.get('journeys', [])
                observations = payload.get('observations', [])
                kept_journeys = [j for j in journeys if j['corridor_id'] in enabled]
                kept_observations = [o for o in observations if o['corridor_id'] in enabled]
                if len(kept_journeys) != len(journeys) or len(kept_observations) != len(observations):
                    if not kept_journeys and not kept_observations:
                        db.execute('DELETE FROM current_snapshot WHERE singleton=1')
                    else:
                        ids = {j['id'] for j in kept_journeys}
                        for observation in kept_observations:
                            if observation.get('linked_journey_id') is not None and observation['linked_journey_id'] not in ids:
                                observation['linked_journey_id'] = None
                                observation['missing_reason'] = 'unresolved_match'
                        payload['journeys'] = kept_journeys
                        payload['observations'] = kept_observations
                        payload['cancelled'] = [i for i in payload.get('cancelled', []) if i in ids]
                        payload['aliases'] = {k: v for k, v in payload.get('aliases', {}).items() if k in ids}
                        payload['journey_receipts'] = {k: v for k, v in payload.get('journey_receipts', {}).items() if k in ids}
                        payload['rejected_threads_count'] = 0
                        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
                        revision = hashlib.sha256((encoded + '\n' + row[1] + '\n' + row[2]).encode()).hexdigest()
                        db.execute('INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?)', (revision, row[1], row[2], encoded))
                        categories = sorted({j['category'] for j in kept_journeys} | {o['category'] for o in kept_observations})
                        db.execute('INSERT OR IGNORE INTO snapshot_categories VALUES (?, ?)', (revision, json.dumps(categories)))
                        db.execute('UPDATE current_snapshot SET revision=? WHERE singleton=1', (revision,))
            for table in ('snapshot_scopes', 'public_scope_state'):
                for (corridor,) in db.execute(f'SELECT DISTINCT corridor FROM {table}').fetchall():
                    if corridor not in enabled:
                        db.execute(f'DELETE FROM {table} WHERE corridor=?', (corridor,))
            db.execute('DELETE FROM snapshots WHERE revision NOT IN (SELECT revision FROM snapshot_scopes UNION SELECT revision FROM current_snapshot)')
            db.execute('DELETE FROM snapshot_categories WHERE revision NOT IN (SELECT revision FROM snapshots)')

    def status_metadata(self):
        with self.connect() as db:
            db.execute('BEGIN')
            rows = db.execute('SELECT c.corridor, c.day, s.received_at, s.coverage, m.categories FROM snapshot_scopes c JOIN snapshots s ON s.revision=c.revision LEFT JOIN snapshot_categories m ON m.revision=s.revision').fetchall()
            state = db.execute('SELECT failure FROM source_state WHERE singleton=1').fetchone()
            failures = db.execute('SELECT corridor, day, last_attempt FROM public_scope_state WHERE failure IS NOT NULL').fetchall()
        if not rows or any(row[4] is None for row in rows):
            return None
        categories = {}
        for corridor, day, receipt, coverage, encoded in rows:
            categories.setdefault(corridor, set()).update(json.loads(encoded))
        return {'received_at': max(datetime.fromisoformat(row[2]) for row in rows),
                'coverage': 'partial', 'scopes': [dict(corridor_id=r[0], service_date=r[1], checked_at=datetime.fromisoformat(r[2]), coverage=r[3]) for r in rows],
                'categories': categories, 'scope_failures': failures,
                'failure_reason': (state[0] if state else None) or ('source_unavailable' if failures else None),
                'legacy_failure': state[0] if state else None}

    def signature(self):
        """Read only revision and failure metadata, without loading snapshot payloads."""
        with self.connect() as db:
            db.execute('BEGIN')
            scopes = db.execute('SELECT corridor, day, revision FROM snapshot_scopes ORDER BY corridor, day').fetchall()
            current = db.execute('SELECT revision FROM current_snapshot WHERE singleton=1').fetchone()
            state = db.execute('SELECT last_attempt, failure FROM source_state WHERE singleton=1').fetchone()
            failures = db.execute('SELECT corridor, day, last_attempt FROM public_scope_state WHERE failure IS NOT NULL ORDER BY corridor, day').fetchall()
        return (tuple(scopes), current, state, tuple(failures))

    def read(self, corridor=None):
        with self.connect() as db:
            db.execute('BEGIN')
            scoped = db.execute('SELECT s.revision, s.received_at, s.coverage, s.payload, c.corridor, c.day FROM snapshots s JOIN snapshot_scopes c ON c.revision=s.revision WHERE (? IS NULL OR c.corridor=?) ORDER BY s.received_at, c.corridor, c.day', (corridor, corridor)).fetchall()
            row = db.execute('SELECT s.revision, s.received_at, s.coverage, s.payload FROM snapshots s JOIN current_snapshot c ON c.revision=s.revision WHERE c.singleton=1').fetchone()
            state = db.execute('SELECT last_attempt, failure FROM source_state WHERE singleton=1').fetchone()
            failures = db.execute('SELECT corridor, day, last_attempt FROM public_scope_state WHERE failure IS NOT NULL AND (? IS NULL OR corridor=?)', (corridor, corridor)).fetchall()
            other_receipt = db.execute('SELECT MAX(s.received_at) FROM snapshots s JOIN snapshot_scopes c ON c.revision=s.revision').fetchone()[0] if corridor is not None and not scoped else None
        if scoped:
            journeys, observations, aliases, cancelled, journey_received_at = {}, {}, {}, set(), {}
            rejected = 0
            journey_scopes = {}
            for revision, receipt, coverage, encoded, corridor, day in scoped:
                payload = json.loads(encoded)
                for journey in payload['journeys']:
                    journey_scopes.setdefault(journey['id'], set()).add((corridor, day))
                    journeys[journey['id']] = journey
                    journey_received_at[journey['id']] = datetime.fromisoformat(payload.get('journey_receipts', {}).get(journey['id'], receipt))
                    cancelled.discard(journey['id'])
                cancelled.update(payload['cancelled'])
                aliases.update(payload['aliases'])
                observations.update(((o['corridor_id'], o['id']), o) for o in payload.get('observations', []))
                rejected += payload.get('rejected_threads_count', 0)
            for obs in observations.values():
                linked = journeys.get(obs.get('linked_journey_id'))
                if obs.get('linked_journey_id') is None:
                    continue
                matches = [] if linked is None else [stop for stop in linked['stops'] if stop['station_id'] == obs['station_id'] and all(obs[k] is None or obs[k] == stop[k] for k in ('arrival_utc', 'departure_utc'))]
                if linked is None or len(matches) != 1 or linked['train_number'] != obs['train_number'] or linked['category'] != obs['category']:
                    obs['linked_journey_id'] = None
                    obs['missing_reason'] = 'unresolved_match'
            digest = hashlib.sha256(json.dumps({'revisions': [x[0] for x in scoped], 'scope_failures': sorted(failures)}, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
            return {'revision': digest, 'received_at': max(datetime.fromisoformat(x[1]) for x in scoped), 'journey_received_at': journey_received_at, 'journey_scopes': {key: sorted(value) for key, value in journey_scopes.items()}, 'journey_failed': {k for k, v in journey_scopes.items() if v.intersection({(f[0], f[1]) for f in failures})}, 'scope_failures': failures, 'coverage': 'partial', 'scopes': [{'corridor_id': x[4], 'service_date': x[5], 'checked_at': datetime.fromisoformat(x[1]), 'coverage': x[2]} for x in scoped], 'journeys': [Journey.model_validate(j) for j in journeys.values()], 'cancelled': sorted(cancelled), 'aliases': aliases, 'observations': [ScheduleObservation.model_validate(o) for o in observations.values()], 'rejected_threads_count': rejected, 'last_event_at': None, 'failure_reason': (state[1] if state else None) or ('source_unavailable' if failures else None), 'legacy_failure': state[1] if state else None}
        if row is None:
            if other_receipt and not failures:
                return {'revision': '', 'received_at': datetime.fromisoformat(other_receipt), 'coverage': 'partial', 'scopes': [], 'scope_failures': [], 'journeys': [], 'observations': [], 'cancelled': [], 'aliases': {}, 'rejected_threads_count': 0, 'failure_reason': None, 'last_event_at': None}
            if not failures:
                return None
            return {'revision': hashlib.sha256(repr(failures).encode()).hexdigest(), 'received_at': datetime.fromisoformat(max(x[2] for x in failures)), 'no_success': True, 'coverage': 'unavailable', 'scopes': [], 'scope_failures': failures, 'journeys': [], 'observations': [], 'cancelled': [], 'aliases': {}, 'rejected_threads_count': 0, 'failure_reason': 'source_unavailable', 'last_event_at': None}
        payload = json.loads(row[3])
        if corridor is not None:
            payload['journeys'] = [j for j in payload['journeys'] if j['corridor_id'] == corridor]
            payload['observations'] = [o for o in payload.get('observations', []) if o['corridor_id'] == corridor]
        return {'revision': row[0], 'received_at': datetime.fromisoformat(row[1]), 'coverage': row[2],
                'journeys': [Journey.model_validate(j) for j in payload['journeys']],
                'cancelled': payload['cancelled'], 'aliases': payload['aliases'],
                'observations': [ScheduleObservation.model_validate(o) for o in payload.get('observations', [])],
                'rejected_threads_count': payload.get('rejected_threads_count', 0),
                'last_event_at': None,
                'failure_reason': state[1] if state else None}

    def record_failure(self, at):
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError('aware timestamp required')
        with self.connect() as db:
            db.execute("INSERT INTO source_state VALUES (1, ?, 'source_unavailable') ON CONFLICT(singleton) DO UPDATE SET last_attempt=excluded.last_attempt, failure=excluded.failure", (at.astimezone(timezone.utc).isoformat(),))

    def status(self):
        with self.connect() as db:
            row = db.execute('SELECT last_attempt, failure FROM source_state WHERE singleton=1').fetchone()
        return {'last_event_at': None,
                'failure_reason': row[1] if row else None}

    def cache_get(self, key, at, ttl):
        with self.connect() as db:
            row = db.execute('SELECT received_at, payload FROM response_cache WHERE cache_key=?', (key,)).fetchone()
        if row:
            age = at - datetime.fromisoformat(row[0])
            if 0 <= age.total_seconds() < ttl:
                return datetime.fromisoformat(row[0]), json.loads(row[1])
        return None

    def cache_put(self, key, at, payload):
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self.connect() as db:
            db.execute('INSERT INTO response_cache VALUES (?, ?, ?) ON CONFLICT(cache_key) DO UPDATE SET received_at=excluded.received_at, payload=excluded.payload', (key, at.isoformat(), encoded))


class ScopedPublicStore:
    def __init__(self, store, corridor, day):
        self.store, self.scope = store, (corridor, str(day))

    def publish(self, *args, **kwargs):
        return self.store.publish(*args, scope=self.scope, **kwargs)

    def read(self):
        with self.store.connect() as db:
            row = db.execute('SELECT s.revision, s.received_at, s.coverage, s.payload FROM snapshots s JOIN snapshot_scopes c ON c.revision=s.revision WHERE c.corridor=? AND c.day=?', self.scope).fetchone()
            related = db.execute('SELECT s.payload FROM snapshots s JOIN snapshot_scopes c ON c.revision=s.revision WHERE c.corridor=?', (self.scope[0],)).fetchall()
        aliases = {}
        for (encoded,) in related:
            for identity, values in json.loads(encoded).get('aliases', {}).items():
                aliases[identity] = sorted(set(aliases.get(identity, []) + values))
        if not row:
            return {'aliases': aliases} if aliases else None
        payload = json.loads(row[3])
        return {'revision': row[0], 'received_at': datetime.fromisoformat(row[1]), 'journey_received_at': {j['id']: datetime.fromisoformat(payload.get('journey_receipts', {}).get(j['id'], row[1])) for j in payload['journeys']}, 'coverage': row[2], 'journeys': [Journey.model_validate(j) for j in payload['journeys']], 'cancelled': payload['cancelled'], 'aliases': aliases, 'observations': [ScheduleObservation.model_validate(o) for o in payload.get('observations', [])], 'rejected_threads_count': payload.get('rejected_threads_count', 0)}

    def record_failure(self, at):
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError('aware timestamp required')
        with self.store.connect() as db:
            db.execute("INSERT INTO public_scope_state VALUES (?, ?, ?, 'source_unavailable') ON CONFLICT(corridor, day) DO UPDATE SET last_attempt=excluded.last_attempt, failure=excluded.failure", (*self.scope, at.astimezone(timezone.utc).isoformat()))

    def __getattr__(self, name):
        return getattr(self.store, name)


def plan_geometry_rebind(path, catalogs):
    """Plan geometry changes from accepted dated cache evidence, without writes."""
    from pathlib import Path
    from rail_tracker.public_normalize import normalize_thread
    from rail_tracker.public_bindings import raw_response_allows_binding

    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as db:
        db.execute('BEGIN')
        pointers = [(('scope', corridor, day), revision) for corridor, day, revision in db.execute('SELECT corridor, day, revision FROM snapshot_scopes')]
        pointers += [(('current',), revision) for (revision,) in db.execute('SELECT revision FROM current_snapshot WHERE singleton=1')]
        cache = dict(db.execute('SELECT cache_key, payload FROM response_cache'))
        changes, reasons = [], {'no_proof': 0, 'unchanged': 0, 'changed': 0}
        for pointer, revision in pointers:
            row = db.execute('SELECT received_at, coverage, payload FROM snapshots WHERE revision=?', (revision,)).fetchone()
            if row is None:
                raise ValueError('missing active snapshot')
            received, coverage, encoded = row
            payload = json.loads(encoded)
            changed = False
            for original in payload['journeys']:
                journey = Journey.model_validate(original)
                catalog = catalogs.get(journey.corridor_id)
                proof = None
                veto = False
                clean = journey.model_dump(mode='json')
                clean['geometry_id'] = clean['geometry_version'] = None
                clean.pop('corridor_binding', None)
                for stop in clean['stops']:
                    stop['chainage_m'] = None
                clean_journey = Journey.model_validate(clean)
                dates = {journey.service_date.isoformat()} | {str(o['query_date']) for o in payload.get('observations', []) if o.get('linked_journey_id') == journey.id}
                extra_dates = {str(o['query_date']) for o in payload.get('observations', [])} - dates
                for uid, query_day in ((uid, day) for uid in payload.get('aliases', {}).get(journey.id, []) for day in sorted(dates | extra_dates)):
                    params = {'uid': uid, 'date': query_day, 'format': 'json'}
                    key = hashlib.sha256(json.dumps(['thread', params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                    if key not in cache:
                        if query_day in dates:
                            veto = True
                            break
                        continue
                    try:
                        raw = json.loads(cache[key])
                        cancelled = raw.get('cancelled', False)
                        if type(cancelled) is not bool:
                            veto = True
                            break
                        from datetime import date
                        origin = date.fromisoformat(raw.get('start_date', ''))
                        normalized = normalize_thread(raw, service_date=origin, origin_timezone=journey.origin_timezone, corridor_id=journey.corridor_id, cancelled=cancelled)
                        if origin != journey.service_date:
                            if normalized.uid_alias != uid or query_day in dates:
                                veto = True
                                break
                            continue
                        if normalized.uid_alias != uid or normalized.journey.id != journey.id:
                            veto = True
                            break
                        if normalized.journey.schedule_revision != journey.schedule_revision:
                            continue
                        if (cancelled != (journey.id in payload.get('cancelled', []))
                                or normalized.journey != clean_journey
                                or not raw_response_allows_binding(raw, normalized.journey)):
                            veto = True
                            break
                        proof = normalized.journey
                    except (ValueError, TypeError, KeyError, AttributeError):
                        veto = True
                        break
                if veto:
                    proof = None
                if proof is None or catalog is None:
                    reasons['no_proof'] += 1
                    continue
                bound = catalog.bind_journey(proof).model_dump(mode='json')
                replacement = dict(original)
                for field in ('geometry_id', 'geometry_version'):
                    replacement[field] = bound[field]
                replacement.pop('corridor_binding', None)
                if 'corridor_binding' in bound:
                    replacement['corridor_binding'] = bound['corridor_binding']
                replacement['stops'] = [dict(old, chainage_m=new['chainage_m']) for old, new in zip(original['stops'], bound['stops'])]
                if replacement == original:
                    reasons['unchanged'] += 1
                else:
                    original.clear()
                    original.update(replacement)
                    changed = True
                    reasons['changed'] += 1
            if changed:
                new_payload = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
                new_revision = hashlib.sha256((new_payload + '\n' + received + '\n' + coverage).encode()).hexdigest()
                changes.append({'pointer': pointer, 'expected_revision': revision, 'payload': new_payload, 'revision': new_revision, 'received_at': received, 'coverage': coverage})
        return {'changes': changes, 'reasons': reasons}

def apply_geometry_rebind(path, plan):
    """Apply a plan atomically; the operator must first stop writers and drain readers."""
    from pathlib import Path
    changes = plan['changes']
    if not changes:
        return 0
    uri = Path(path).resolve().as_uri() + '?mode=rw'
    with sqlite3.connect(uri, uri=True) as db:
        db.execute('BEGIN IMMEDIATE')
        seen = set()
        for change in changes:
            pointer = tuple(change['pointer'])
            if pointer in seen:
                raise ValueError('duplicate pointer')
            seen.add(pointer)
            if len(pointer) == 3 and pointer[0] == 'scope':
                row = db.execute('SELECT revision FROM snapshot_scopes WHERE corridor=? AND day=?', pointer[1:]).fetchone()
            elif pointer == ('current',):
                row = db.execute('SELECT revision FROM current_snapshot WHERE singleton=1').fetchone()
            else:
                raise ValueError('invalid pointer')
            if row is None or row[0] != change['expected_revision']:
                raise ValueError('snapshot pointer changed')
            original = db.execute('SELECT received_at, coverage FROM snapshots WHERE revision=?', (row[0],)).fetchone()
            if original != (change['received_at'], change['coverage']):
                raise ValueError('snapshot metadata changed')
            digest = hashlib.sha256((change['payload'] + '\n' + change['received_at'] + '\n' + change['coverage']).encode()).hexdigest()
            if digest != change['revision']:
                raise ValueError('invalid planned revision')
            json.loads(change['payload'])
        for change in changes:
            payload = json.loads(change['payload'])
            db.execute('INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?)', (change['revision'], change['received_at'], change['coverage'], change['payload']))
            categories = sorted({j['category'] for j in payload.get('journeys', [])} | {o['category'] for o in payload.get('observations', [])})
            db.execute('INSERT OR IGNORE INTO snapshot_categories VALUES (?, ?)', (change['revision'], json.dumps(categories)))
            pointer = tuple(change['pointer'])
            if pointer[0] == 'scope':
                db.execute('UPDATE snapshot_scopes SET revision=? WHERE corridor=? AND day=?', (change['revision'], *pointer[1:]))
            else:
                db.execute('UPDATE current_snapshot SET revision=? WHERE singleton=1', (change['revision'],))
    return len(changes)


def consistent_backup(path, dest):
    """Copy a consistent SQLite snapshot to a new file and validate it."""
    from pathlib import Path
    import os
    source, target = Path(path).resolve(), Path(dest).resolve()
    if source == target:
        raise ValueError('backup must differ from source')
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(str(target)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('backup integrity check failed')
    except BaseException:
        target.unlink(missing_ok=True)
        raise
