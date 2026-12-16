"""Durable provider evidence for dated journey identities."""
import uuid
import hashlib
import json
import sqlite3


def create_schema(db):
    db.execute('SAVEPOINT identity_schema')
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS journey_identity_evidence (
            provider TEXT NOT NULL, uid TEXT NOT NULL, service_date TEXT NOT NULL,
            origin_station TEXT NOT NULL, origin_time TEXT NOT NULL, journey_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
            PRIMARY KEY(provider, uid, service_date, origin_station, origin_time, journey_id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS journey_identity_records (
            journey_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS journey_identity_fingerprints (
            journey_id TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(journey_id, fingerprint))''')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='journey_identity_revision'").fetchone():
            db.execute('INSERT OR IGNORE INTO journey_identity_fingerprints SELECT journey_id, fingerprint FROM journey_identity_records')
            db.execute('INSERT OR IGNORE INTO journey_identity_fingerprints SELECT journey_id, fingerprint FROM journey_identity_evidence')
            db.execute('CREATE TABLE journey_identity_revision (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL)')
            db.execute('INSERT INTO journey_identity_revision VALUES (1, 0)')
            db.execute('CREATE INDEX identity_fingerprint_lookup ON journey_identity_fingerprints(fingerprint)')
            db.execute('CREATE INDEX identity_journey_uid_lookup ON journey_identity_evidence(journey_id, uid)')
            for table in ('journey_identity_records', 'journey_identity_fingerprints', 'journey_identity_evidence'):
                for operation in ('INSERT', 'UPDATE', 'DELETE'):
                    db.execute(f"CREATE TRIGGER revision_{table}_{operation.lower()} AFTER {operation} ON {table} BEGIN UPDATE journey_identity_revision SET revision=revision+1 WHERE id=1; END")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='journey_identity_ambiguities'").fetchone():
            db.execute('''CREATE TABLE journey_identity_ambiguities (
                provider TEXT NOT NULL, uid TEXT NOT NULL, service_date TEXT NOT NULL,
                origin_station TEXT NOT NULL, origin_time TEXT NOT NULL,
                PRIMARY KEY(provider, uid, service_date, origin_station, origin_time))''')
            for operation in ('INSERT', 'UPDATE', 'DELETE'):
                db.execute(f"CREATE TRIGGER revision_journey_identity_ambiguities_{operation.lower()} AFTER {operation} ON journey_identity_ambiguities BEGIN UPDATE journey_identity_revision SET revision=revision+1 WHERE id=1; END")

        db.execute('RELEASE identity_schema')
    except BaseException:
        db.execute('ROLLBACK TO identity_schema')
        db.execute('RELEASE identity_schema')
        raise


def fingerprint(journey):
    data = [journey.service_date.isoformat(), journey.train_number, journey.category, [s.station_id for s in journey.stops]]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def key_for(journey, uid):
    first = journey.stops[0]
    moment = first.departure_utc
    if moment is None:
        raise ValueError('origin departure is unknown')
    return ('yandex', uid, journey.service_date.isoformat(), first.station_id, moment.isoformat())


class IdentityBatch:
    """Indexed stable read snapshot plus only this batch's pending evidence."""
    def __init__(self, source):
        self.source = source
        self.source.execute('BEGIN')
        self.revision = source.execute('SELECT revision FROM journey_identity_revision WHERE id=1').fetchone()[0]
        self.records = {}
        self.fingerprints = set()
        self.evidence = {}

    def close(self):
        if self.source is not None:
            self.source.close()
            self.source = None

    def __del__(self):
        self.close()

    def exact(self, key):
        rows = {r[0]: r[1] for r in self.source.execute('SELECT journey_id, fingerprint FROM journey_identity_evidence WHERE provider=? AND uid=? AND service_date=? AND origin_station=? AND origin_time=?', key)}
        rows.update({identity: fp for (k, identity), fp in self.evidence.items() if k == key})
        return rows

    def has_evidence(self, identity, key):
        return identity in self.exact(key)

    def prior_times(self, identity, uid):
        values = {r[0] for r in self.source.execute('SELECT origin_time FROM journey_identity_evidence WHERE journey_id=? AND uid=?', (identity, uid))}
        values.update(k[4] for (k, i) in self.evidence if i == identity and k[1] == uid)
        return values

    def resolve(self, journey, uid, confirmed_id=None, *, new_departure=False):
        key = key_for(journey, uid)
        if self.source.execute('SELECT 1 FROM journey_identity_ambiguities WHERE provider=? AND uid=? AND service_date=? AND origin_station=? AND origin_time=?', key).fetchone():
            raise ValueError('unresolved ambiguous journey evidence')
        fp = fingerprint(journey)
        rows = self.exact(key)
        identities = set(rows)
        if new_departure and confirmed_id:
            raise ValueError('new departure conflicts with existing evidence')
        if len(identities) > 1 or (any(value != fp for value in rows.values()) and not (confirmed_id and identities == {confirmed_id})) or (confirmed_id and identities and confirmed_id not in identities):
            raise ValueError('ambiguous journey evidence')
        if not identities and not confirmed_id and not new_departure:
            has_fp = any(value == fp for _, value in self.fingerprints) or self.source.execute('SELECT 1 FROM journey_identity_fingerprints WHERE fingerprint=? LIMIT 1', (fp,)).fetchone()
            has_uid = any(k[:3] == key[:3] for k, _ in self.evidence) or self.source.execute('SELECT 1 FROM journey_identity_evidence WHERE provider=? AND uid=? AND service_date=? LIMIT 1', key[:3]).fetchone()
            if has_fp or has_uid:
                raise ValueError('unresolved possible revision or departure')
        if confirmed_id and confirmed_id not in self.records and not self.source.execute('SELECT 1 FROM journey_identity_records WHERE journey_id=?', (confirmed_id,)).fetchone():
            raise ValueError('confirmation does not identify a known journey')
        identity = next(iter(identities)) if identities else confirmed_id or uuid.uuid4().hex
        self.records.setdefault(identity, fp)
        self.fingerprints.add((identity, fp))
        self.evidence[(key, identity)] = fp
        return identity

    def commit(self, db, published_ids):
        if db.execute('SELECT revision FROM journey_identity_revision WHERE id=1').fetchone()[0] != self.revision:
            raise ValueError('identity registry changed')
        for identity, fp in self.records.items():
            if identity in published_ids:
                db.execute('INSERT OR IGNORE INTO journey_identity_records VALUES (?, ?)', (identity, fp))
        for identity, fp in self.fingerprints:
            if identity in published_ids:
                db.execute('INSERT OR IGNORE INTO journey_identity_fingerprints VALUES (?, ?)', (identity, fp))
        for (key, identity), fp in self.evidence.items():
            if identity in published_ids:
                db.execute('INSERT INTO journey_identity_evidence VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(provider,uid,service_date,origin_station,origin_time,journey_id) DO UPDATE SET fingerprint=excluded.fingerprint', (*key, identity, fp))
