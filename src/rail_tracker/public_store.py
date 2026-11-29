"""Public-only SQLite snapshots; a batch is published in one transaction."""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone

from rail_tracker.contracts import Journey, ScheduleObservation


class PublicStore:
    def __init__(self, path):
        self.path = str(path)
        with self.connect() as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if tables - {'snapshots', 'current_snapshot', 'public_store_marker', 'source_state', 'response_cache'}:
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
            ''')

    def connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def publish(self, journeys, received_at, coverage='partial', *, cancelled=(), aliases=None, source_refreshed=True, observations=(), rejected_threads_count=0):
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
        payload = json.dumps({'journeys': [j.model_dump(mode='json') for j in parsed], 'cancelled': cancelled, 'aliases': aliases, 'observations': [o.model_dump(mode='json') for o in observed], 'rejected_threads_count': rejected_threads_count}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        receipt = received_at.astimezone(timezone.utc).isoformat()
        revision = hashlib.sha256((payload + '\n' + receipt + '\n' + coverage).encode()).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?)',
                       (revision, receipt, coverage, payload))
            db.execute('INSERT INTO current_snapshot VALUES (1, ?) ON CONFLICT(singleton) DO UPDATE SET revision=excluded.revision', (revision,))
            if source_refreshed:
                db.execute('INSERT INTO source_state VALUES (1, ?, NULL) ON CONFLICT(singleton) DO UPDATE SET last_attempt=excluded.last_attempt, failure=NULL', (receipt,))
        return revision

    def read(self):
        with self.connect() as db:
            row = db.execute('SELECT s.revision, s.received_at, s.coverage, s.payload FROM snapshots s JOIN current_snapshot c ON c.revision=s.revision WHERE c.singleton=1').fetchone()
            state = db.execute('SELECT last_attempt, failure FROM source_state WHERE singleton=1').fetchone()
        if row is None:
            return None
        payload = json.loads(row[3])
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

