"""Import existing journey IDs on a consistent copy; never write the source DB."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

from rail_tracker.contracts import Journey
from rail_tracker.public_identity import create_schema, key_for, fingerprint
import os
import tempfile
from contextlib import closing

from rail_tracker.public_store import PublicStore

PUBLIC_TABLES = {'snapshots', 'current_snapshot', 'public_store_marker', 'source_state',
                 'response_cache', 'snapshot_scopes', 'public_scope_state', 'snapshot_categories',
                 'journey_identity_evidence', 'journey_identity_records', 'journey_identity_fingerprints', 'journey_identity_ambiguities', 'identity_migration_copy_marker'}


def validate_public(db):
    # Compare every schema object against a store created by this version. Never
    # execute source-provided DDL; autoindexes are implied by canonical tables.
    objects = db.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'reference.sqlite3'
        PublicStore(path)
        with closing(sqlite3.connect(path)) as reference:
            expected = reference.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    expected = {(row[0], row[1]): row for row in expected}
    present = {(row[0], row[1]): row for row in objects}
    if ('table', 'journey_identity_revision') in present:
        required = {key for key in expected if key[0] in ('trigger', 'index') and (key[1].startswith('revision_journey_identity_') or key[1].startswith('identity_'))}
        if ('table', 'journey_identity_ambiguities') not in present:
            required = {key for key in required if not key[1].startswith('revision_journey_identity_ambiguities_')}
        if not required <= set(present):
            raise ValueError('incomplete identity schema')
    if (any(expected.get(key) != row for key, row in present.items())
            or not {('table', name) for name in ('public_store_marker', 'snapshots', 'current_snapshot')} <= set(present)
            or db.execute('SELECT id FROM public_store_marker').fetchall() != [(1,)]):
        raise ValueError('database is not a canonical isolated public store')
    if db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
        raise ValueError('source integrity check failed')


def snapshot_checksum(db):
    rows = db.execute('SELECT revision, received_at, coverage, payload FROM snapshots ORDER BY revision').fetchall()
    has_scopes = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_scopes'").fetchone()
    scopes = db.execute('SELECT corridor, day, revision FROM snapshot_scopes ORDER BY corridor, day').fetchall() if has_scopes else []
    current = db.execute('SELECT singleton, revision FROM current_snapshot ORDER BY singleton').fetchall()
    ids = sorted({j['id'] for row in rows for j in json.loads(row[3]).get('journeys', [])})
    encoded = json.dumps([rows, scopes, current, ids], ensure_ascii=False, separators=(',', ':')).encode()
    return len(rows), hashlib.sha256(encoded).hexdigest(), len(ids), len(scopes), len(current)


def migrate(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or any(Path(str(target) + suffix).exists() for suffix in ('', '-wal', '-shm', '-journal')):
        raise ValueError('target must not exist')
    created = False
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
            original.execute('BEGIN')
            validate_public(original)
            before = snapshot_checksum(original)
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            created = True
            PublicStore(target)
            with closing(sqlite3.connect(target)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                source_tables = {row[0] for row in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in sorted((PUBLIC_TABLES - {'identity_migration_copy_marker'}) & source_tables):
                    db.execute(f'DELETE FROM "{table}"')
                    rows = original.execute(f'SELECT * FROM "{table}"').fetchall()
                    if rows:
                        db.executemany(f'INSERT INTO "{table}" VALUES ({",".join("?" for _ in rows[0])})', rows)
                if snapshot_checksum(db) != before:
                    raise ValueError('copy snapshots differ from source')
                create_schema(db)
                # The destination schema already exists, so import historical
                # fingerprints from legacy sources that lack the history table.
                db.execute('INSERT OR IGNORE INTO journey_identity_fingerprints SELECT journey_id, fingerprint FROM journey_identity_records')
                db.execute('INSERT OR IGNORE INTO journey_identity_fingerprints SELECT journey_id, fingerprint FROM journey_identity_evidence')
                inserted = skipped = 0
                candidates = {}
                claims = {}
                already_proven = {r[0] for r in db.execute('SELECT DISTINCT journey_id FROM journey_identity_evidence')}
                for (encoded,) in db.execute('SELECT payload FROM snapshots').fetchall():
                    payload = json.loads(encoded)
                    for data in payload.get('journeys', []):
                        journey = Journey.model_validate(data)
                        fp = fingerprint(journey)
                        db.execute('INSERT OR IGNORE INTO journey_identity_records VALUES (?, ?)', (journey.id, fp))
                        db.execute('INSERT OR IGNORE INTO journey_identity_fingerprints VALUES (?, ?)', (journey.id, fp))
                        aliases = payload.get('aliases', {}).get(journey.id, [])
                        for alias in aliases:
                            try:
                                claims.setdefault(key_for(journey, alias), set()).add(journey.id)
                            except ValueError:
                                pass
                        if journey.id in already_proven:
                            continue
                        if len(aliases) != 1:
                            candidates.setdefault(journey.id, set()).add(None)
                            skipped += 1
                            continue
                        try:
                            key = key_for(journey, aliases[0])
                        except ValueError:
                            candidates.setdefault(journey.id, set()).add(None)
                            skipped += 1
                            continue
                        candidates.setdefault(journey.id, set()).add((key, fp))
                for identity, values in candidates.items():
                    for candidate in values:
                        if candidate is not None:
                            key, _ = candidate
                            claims.setdefault(key, set()).add(identity)
                ambiguous_keys = {key for key, identities in claims.items() if len(identities) > 1}
                db.executemany('INSERT OR IGNORE INTO journey_identity_ambiguities VALUES (?, ?, ?, ?, ?)', sorted(ambiguous_keys))
                for identity, values in candidates.items():
                    if len(values) != 1 or None in values:
                        skipped += 1
                        continue
                    key, fp = next(iter(values))
                    if key in ambiguous_keys:
                        skipped += 1
                        continue
                    existing = db.execute('SELECT journey_id FROM journey_identity_evidence WHERE provider=? AND uid=? AND service_date=? AND origin_station=? AND origin_time=?', key).fetchall()
                    if existing and any(row[0] != identity for row in existing):
                        skipped += 1
                        continue
                    cursor = db.execute('INSERT OR IGNORE INTO journey_identity_evidence VALUES (?, ?, ?, ?, ?, ?, ?)', (*key, identity, fp))
                    inserted += cursor.rowcount
                conflicting_keys = set(db.execute('''SELECT provider,uid,service_date,origin_station,origin_time
                    FROM journey_identity_evidence GROUP BY provider,uid,service_date,origin_station,origin_time
                    HAVING count(DISTINCT journey_id)>1'''))
                conflicting_keys.update(db.execute('SELECT provider,uid,service_date,origin_station,origin_time FROM journey_identity_ambiguities'))
                conflicts = len(conflicting_keys)
                if snapshot_checksum(db) != before:
                    raise ValueError('snapshot checksum changed')
                return {'snapshots': before[0], 'checksum': before[1], 'journey_ids': before[2], 'scopes': before[3], 'current': before[4], 'inserted': inserted, 'unknown': skipped, 'conflicts': conflicts}
    except BaseException:
        if created:
            for suffix in ('', '-wal', '-shm', '-journal'):
                Path(str(target) + suffix).unlink(missing_ok=True)
        raise



if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source')
    parser.add_argument('copy')
    args = parser.parse_args()
    print(json.dumps(migrate(args.source, args.copy), ensure_ascii=False))
