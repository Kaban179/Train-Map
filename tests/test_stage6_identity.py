from datetime import date, datetime, timezone
from copy import deepcopy
import sqlite3

import pytest
import httpx
from datetime import timedelta

from rail_tracker.public_identity import IdentityBatch
from rail_tracker.public_normalize import normalize_thread
from rail_tracker.public_store import PublicStore
from tools.migrate_public_identity import migrate
from rail_tracker.public_collector import collect, ProductionLedger
from rail_tracker.quota import QuotaLedger
from rail_tracker.schedule_probe import ProbeClient


def journey(corridor='a', departure='2026-01-01T10:00:00Z'):
    raw = {'number': '1', 'transport_type': 'train', 'uid': 'u', 'start_date': '2026-01-01', 'stops': [
        {'station': {'code': 'a'}, 'departure': departure},
        {'station': {'code': 'b'}, 'arrival': '2026-01-01T15:00:00Z'}]}
    return normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='UTC', corridor_id=corridor).journey


def test_identity_durable_distinct_and_confirmation(tmp_path):
    store = PublicStore(tmp_path / 'db')
    batch = store.identity_batch()
    first = journey()
    identifier = batch.resolve(first, 'u')
    assert batch.resolve(journey('other'), 'u') == identifier
    with pytest.raises(ValueError, match='unresolved'):
        batch.resolve(journey(departure='2026-01-01T11:00:00Z'), 'u')
    assert batch.resolve(first, 'new', identifier) == identifier
    incompatible = first.model_copy(update={'train_number': 'different'})
    with pytest.raises(ValueError):
        batch.resolve(incompatible, 'u')
    accepted = first.model_copy(update={'id': identifier})
    store.publish([accepted], datetime.now(timezone.utc), aliases={identifier: ['u', 'new']}, identity_batch=batch)
    assert store.identity_batch().resolve(journey('other'), 'u') == identifier
    assert store.identity_batch().resolve(first, 'new') == identifier


def test_confirmed_schedule_revision_and_proven_new_departure(tmp_path):
    store = PublicStore(tmp_path / 'db')
    batch = store.identity_batch()
    original = journey()
    identity = batch.resolve(original, 'u')
    revised = original.model_copy(update={'train_number': '2'})
    with pytest.raises(ValueError):
        batch.resolve(revised, 'u')
    assert batch.resolve(revised, 'u', identity) == identity
    new = journey(departure='2026-01-01T11:00:00Z')
    with pytest.raises(ValueError, match='unresolved'):
        batch.resolve(new, 'u')
    assert batch.resolve(new, 'u', new_departure=True) != identity


def test_confirmed_pattern_history_blocks_unconfirmed_uid(tmp_path):
    store = PublicStore(tmp_path / 'db')
    batch = store.identity_batch()
    first = journey()
    identity = batch.resolve(first, 'u')
    revised = first.model_copy(update={'train_number': '2'})
    assert batch.resolve(revised, 'u', identity) == identity
    third = first.model_copy(update={'train_number': '3'})
    assert batch.resolve(third, 'u', identity) == identity
    for version in (first, revised, third):
        with pytest.raises(ValueError, match='unresolved'):
            batch.resolve(version, 'unconfirmed')


def test_stale_identity_batch_is_fenced(tmp_path):
    store = PublicStore(tmp_path / 'db')
    a, b = store.identity_batch(), store.identity_batch()
    first = journey()
    first_id = a.resolve(first, 'u')
    other_id = b.resolve(first, 'v')
    now = datetime.now(timezone.utc)
    store.publish([first.model_copy(update={'id': first_id})], now, identity_batch=a)
    with pytest.raises(ValueError, match='identity registry changed'):
        store.publish([first.model_copy(update={'id': other_id})], now, identity_batch=b)
    fresh = store.identity_batch()
    with pytest.raises(ValueError, match='unresolved'):
        fresh.resolve(first, 'v')
    assert fresh.resolve(first, 'v', first_id) == first_id


def test_identity_batch_uses_index_and_bounded_overlay(tmp_path):
    store = PublicStore(tmp_path / 'db')
    with store.connect() as db:
        db.executemany('INSERT INTO journey_identity_records VALUES (?, ?)', [(f'id-{i}', f'fp-{i}') for i in range(1000)])
        db.executemany('INSERT INTO journey_identity_fingerprints VALUES (?, ?)', [(f'id-{i}', f'fp-{i}') for i in range(1000)])
        plan = db.execute('EXPLAIN QUERY PLAN SELECT 1 FROM journey_identity_fingerprints WHERE fingerprint=?', ('fp-1',)).fetchall()
    assert any('identity_fingerprint_lookup' in row[3] for row in plan)
    batch = store.identity_batch()
    try:
        assert not batch.records and not batch.fingerprints and not batch.evidence
        batch.resolve(journey(), 'u')
        assert len(batch.records) == len(batch.fingerprints) == len(batch.evidence) == 1
    finally:
        batch.close()


def test_legacy_identity_schema_upgrades_once_and_reopens(tmp_path):
    path = tmp_path / 'old'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE public_store_marker (id INTEGER PRIMARY KEY CHECK(id=1))')
        db.execute('INSERT INTO public_store_marker VALUES (1)')
        db.execute('CREATE TABLE journey_identity_records (journey_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)')
        db.execute("INSERT INTO journey_identity_records VALUES ('old', 'legacy-fp')")
    PublicStore(path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT * FROM journey_identity_fingerprints').fetchall() == [('old', 'legacy-fp')]
        revision = db.execute('SELECT revision FROM journey_identity_revision').fetchone()[0]
    PublicStore(path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT revision FROM journey_identity_revision').fetchone()[0] == revision


def test_migration_backfills_legacy_records_without_snapshots(tmp_path):
    source, target = tmp_path / 'old', tmp_path / 'copy'
    PublicStore(source)
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO journey_identity_records VALUES ('old', 'legacy-fp')")
        triggers = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")]
        for trigger in triggers:
            db.execute(f'DROP TRIGGER "{trigger}"')
        db.execute('DROP INDEX identity_journey_uid_lookup')
        db.execute('DROP TABLE journey_identity_fingerprints')
        db.execute('DROP TABLE journey_identity_revision')
    migrate(source, target)
    with sqlite3.connect(target) as db:
        assert db.execute('SELECT * FROM journey_identity_fingerprints').fetchall() == [('old', 'legacy-fp')]


def test_migration_preserves_exact_evidence_without_alias_cross_product(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first = journey()
    batch = store.identity_batch()
    identity = batch.resolve(first, 'u')
    now = datetime.now(timezone.utc)
    store.publish([first.model_copy(update={'id': identity})], now, aliases={identity: ['u']}, identity_batch=batch)
    changed = journey(departure='2026-01-01T11:00:00Z').model_copy(update={'train_number': '2'})
    batch = store.identity_batch()
    batch.resolve(changed, 'v', identity)
    store.publish([changed.model_copy(update={'id': identity})], now + timedelta(seconds=1), aliases={identity: ['u', 'v']}, identity_batch=batch)
    migrate(source, target)
    copied = PublicStore(target).identity_batch()
    assert copied.resolve(first, 'u') == identity
    assert copied.resolve(changed, 'v') == identity
    with pytest.raises(ValueError, match='unresolved'):
        copied.resolve(changed, 'u')
    with pytest.raises(ValueError, match='unresolved'):
        copied.resolve(changed, 'unconfirmed')


def test_legacy_migration_does_not_infer_accumulated_aliases(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first = journey()
    now = datetime.now(timezone.utc)
    store.publish([first], now, aliases={first.id: ['u']})
    changed = journey(departure='2026-01-01T11:00:00Z').model_copy(update={'id': first.id})
    store.publish([changed], now + timedelta(seconds=1), aliases={first.id: ['u', 'v']})
    migrate(source, target)
    copied = PublicStore(target).identity_batch()
    for candidate_uid in ('u', 'v'):
        with pytest.raises(ValueError, match='unresolved'):
            copied.resolve(changed, candidate_uid)


def test_legacy_migration_rejects_competing_ids_for_same_key(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first, second = journey('a'), journey('b')
    now = datetime.now(timezone.utc)
    store.publish([first], now, aliases={first.id: ['u']}, scope=('a', '2026-01-01'))
    store.publish([second], now, aliases={second.id: ['u']}, scope=('b', '2026-01-01'))
    result = migrate(source, target)
    assert result['conflicts'] == 1 and result['inserted'] == 0
    with pytest.raises(ValueError, match='unresolved'):
        PublicStore(target).identity_batch().resolve(first, 'u')


def test_legacy_migration_counts_ambiguous_alias_as_potential_claim(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first, second = journey('a'), journey('b')
    now = datetime.now(timezone.utc)
    store.publish([first], now, aliases={first.id: ['u']}, scope=('a', '2026-01-01'))
    store.publish([second], now, aliases={second.id: ['v', 'u']}, scope=('b', '2026-01-01'))
    result = migrate(source, target)
    assert result['conflicts'] == 1 and result['inserted'] == 0
    with pytest.raises(ValueError, match='unresolved'):
        PublicStore(target).identity_batch().resolve(first, 'u')


@pytest.mark.parametrize('aliases', [['u'], ['v', 'u']])
def test_legacy_ambiguity_persists_after_reopen_and_pattern_change(tmp_path, aliases):
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first, second = journey('a'), journey('b')
    now = datetime.now(timezone.utc)
    store.publish([first], now, aliases={first.id: ['u']}, scope=('a', '2026-01-01'))
    store.publish([second], now, aliases={second.id: aliases}, scope=('b', '2026-01-01'))
    migrate(source, target)
    stops = [stop.model_copy() for stop in first.stops]
    stops[-1] = stops[-1].model_copy(update={'station_id': 'c'})
    changed = first.model_copy(update={'stops': stops})
    reopened = PublicStore(target).identity_batch()
    try:
        with pytest.raises(ValueError, match='unresolved'):
            reopened.resolve(changed, 'u')
    finally:
        reopened.close()
    second_copy = tmp_path / 'second-copy'
    assert migrate(target, second_copy)['conflicts'] == 1
    copied = PublicStore(second_copy).identity_batch()
    try:
        with pytest.raises(ValueError, match='unresolved'):
            copied.resolve(changed, 'u')
    finally:
        copied.close()


def test_legacy_claims_include_ids_with_other_proven_evidence(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first = journey('a', '2026-01-01T09:00:00Z')
    batch = store.identity_batch()
    identity = batch.resolve(first, 'v')
    now = datetime.now(timezone.utc)
    store.publish([first.model_copy(update={'id': identity})], now, aliases={identity: ['v']}, identity_batch=batch, scope=('a', '2026-01-01'))
    batch.close()
    changed = journey('a').model_copy(update={'id': identity})
    other = journey('b')
    store.publish([changed], now + timedelta(seconds=1), aliases={identity: ['u', 'v']}, scope=('a', '2026-01-01'))
    store.publish([other], now, aliases={other.id: ['u']}, scope=('b', '2026-01-01'))
    result = migrate(source, target)
    assert result['conflicts'] == 1
    copied = PublicStore(target).identity_batch()
    try:
        assert copied.resolve(first, 'v') == identity
        with pytest.raises(ValueError, match='unresolved'):
            copied.resolve(other, 'u')
    finally:
        copied.close()


def test_migration_copy_preserves_snapshots_and_refuses_existing_target(tmp_path):
    source, target = tmp_path / 'source.db', tmp_path / 'copy.db'
    store = PublicStore(source)
    first = journey()
    store.publish([first], datetime.now(timezone.utc), aliases={first.id: ['u']})
    one = migrate(source, target)
    with pytest.raises(ValueError, match='must not exist'):
        migrate(source, target)
    assert one['inserted'] == 1 and one['snapshots'] == 1
    assert PublicStore(target).identity_batch().resolve(journey('other'), 'u') == first.id
    with sqlite3.connect(source) as db:
        assert db.execute('SELECT count(*) FROM journey_identity_evidence').fetchone()[0] == 0
    with pytest.raises(ValueError):
        migrate(source, source)


def test_failed_batch_does_not_commit_evidence(tmp_path):
    store = PublicStore(tmp_path / 'db')
    batch = store.identity_batch()
    batch.resolve(journey(), 'u')
    with pytest.raises(ValueError):
        store.publish([], datetime.now(timezone.utc), aliases={'not-published': ['u']}, identity_batch=batch)
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM journey_identity_evidence').fetchone()[0] == 0


def test_publish_many_rolls_back_on_invalid_second_batch(tmp_path):
    store = PublicStore(tmp_path / 'db')
    now = datetime.now(timezone.utc)
    batches = [dict(journeys=[journey('a')], received_at=now, scope=('a', '2026-01-01'), expected_revision=None),
               dict(journeys=[journey('wrong')], received_at=now, scope=('b', '2026-01-01'), expected_revision=None)]
    with pytest.raises(ValueError, match='scope mismatch'):
        store.publish_many(batches)
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM snapshots').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM snapshot_scopes').fetchone()[0] == 0


def test_publish_many_shared_identity_batch_across_scopes(tmp_path):
    store = PublicStore(tmp_path / 'db')
    batch = store.identity_batch()
    first, second = journey('a'), journey('b')
    identity = batch.resolve(first, 'u')
    assert batch.resolve(second, 'u') == identity
    now = datetime.now(timezone.utc)
    store.publish_many([dict(journeys=[first.model_copy(update={'id': identity})], received_at=now,
                             scope=('a', '2026-01-01'), expected_revision=None, identity_batch=batch),
                        dict(journeys=[second.model_copy(update={'id': identity})], received_at=now,
                             scope=('b', '2026-01-01'), expected_revision=None, identity_batch=batch)])
    assert store.scoped('a', '2026-01-01').read()['journeys'][0].id == identity
    assert store.scoped('b', '2026-01-01').read()['journeys'][0].id == identity


@pytest.mark.parametrize('ddl', [
    'CREATE TABLE private_data (secret TEXT)',
    'CREATE VIEW hidden AS SELECT * FROM snapshots',
    'CREATE TRIGGER hidden AFTER INSERT ON snapshots BEGIN DELETE FROM snapshots; END',
    'ALTER TABLE snapshots ADD COLUMN private_data TEXT',
    'DELETE FROM public_store_marker',
])
def test_migration_rejects_modified_source_before_creating_target(tmp_path, ddl):
    source, target = tmp_path / 'source', tmp_path / 'target'
    PublicStore(source)
    with sqlite3.connect(source) as db:
        db.execute(ddl)
    with pytest.raises(ValueError):
        migrate(source, target)
    assert not target.exists()


def test_prune_retains_multiday_and_unknown_end(tmp_path):
    store = PublicStore(tmp_path / 'db')
    start = journey()
    stops = [stop.model_copy() for stop in start.stops]
    stops[-1] = stops[-1].model_copy(update={'arrival_utc': datetime(2026, 1, 8, 10, tzinfo=timezone.utc)})
    long_trip = start.model_copy(update={'stops': stops})
    store.publish([long_trip], datetime(2026, 1, 1, tzinfo=timezone.utc), scope=('a', '2026-01-01'))
    store.prune('a', date(2026, 1, 5), datetime(2026, 1, 6, tzinfo=timezone.utc))
    assert store.scoped('a', '2026-01-01').read()['journeys'][0].id == long_trip.id
    stops[-1] = stops[-1].model_copy(update={'arrival_utc': None, 'departure_utc': None})
    unknown = start.model_copy(update={'stops': stops})
    store.publish([unknown], datetime(2026, 1, 6, tzinfo=timezone.utc), scope=('a', '2026-01-01'))
    store.prune('a', date(2026, 1, 7), datetime(2026, 1, 8, tzinfo=timezone.utc))
    assert store.scoped('a', '2026-01-01').read()['journeys'][0].id == unknown.id


def test_migration_uses_one_wal_snapshot_during_concurrent_write(tmp_path, monkeypatch):
    import tools.migrate_public_identity as migration
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    first = journey()
    now = datetime.now(timezone.utc)
    store.publish([first], now, aliases={first.id: ['u']})
    real_checksum = migration.snapshot_checksum
    called = False
    def concurrent(db):
        nonlocal called
        result = real_checksum(db)
        if not called:
            called = True
            store.publish([], now + timedelta(seconds=1))
        return result
    monkeypatch.setattr(migration, 'snapshot_checksum', concurrent)
    result = migration.migrate(source, target)
    assert result['snapshots'] == 1
    assert len(PublicStore(target).read()['journeys']) == 1
    assert len(store.read()['journeys']) == 0


def test_failed_migration_cleans_target(tmp_path, monkeypatch):
    import tools.migrate_public_identity as migration
    source, target = tmp_path / 'source', tmp_path / 'target'
    store = PublicStore(source)
    item = journey()
    store.publish([item], datetime.now(timezone.utc))
    monkeypatch.setattr(migration, 'fingerprint', lambda _: (_ for _ in ()).throw(ValueError('injected')))
    with pytest.raises(ValueError, match='injected'):
        migration.migrate(source, target)
    assert all(not (tmp_path / ('target' + suffix)).exists() for suffix in ('', '-wal', '-shm', '-journal'))


def test_signature_reads_one_snapshot_during_concurrent_publish(tmp_path, monkeypatch):
    path = tmp_path / 'public'
    reader, writer = PublicStore(path), PublicStore(path)
    now = datetime.now(timezone.utc)
    writer.publish([journey()], now, scope=('a', '2026-01-01'))
    old = reader.signature()
    connect = reader.connect
    class Cursor:
        def __init__(self, cursor):
            self.cursor = cursor
        def fetchall(self):
            rows = self.cursor.fetchall()
            writer.publish([journey()], now + timedelta(seconds=1), scope=('a', '2026-01-01'))
            return rows
    class Connection:
        def __init__(self):
            self.db = connect()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.db.close()
        def execute(self, sql, *args):
            cursor = self.db.execute(sql, *args)
            return Cursor(cursor) if sql.startswith('SELECT corridor, day, revision') else cursor
    monkeypatch.setattr(reader, 'connect', Connection)
    assert reader.signature() == old
    assert writer.signature() != old


def test_collector_reuses_identity_across_corridors_and_restart(tmp_path):
    now = datetime.now(timezone.utc)
    def handler(request):
        if request.url.path.endswith('schedule/'):
            return httpx.Response(200, json={'pagination': {'total': 1, 'offset': 0, 'limit': 100},
                'schedule': [{'departure': '2026-01-01T10:00:00Z', 'thread': {'uid': 'u', 'number': '1', 'transport_type': 'train'}}]})
        return httpx.Response(200, json={'number': '1', 'transport_type': 'train', 'uid': 'u', 'start_date': '2026-01-01', 'stops': [
            {'station': {'code': 'a'}, 'departure': '2026-01-01T10:00:00Z'},
            {'station': {'code': 'b'}, 'arrival': '2026-01-01T15:00:00Z'}]})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    path = tmp_path / 'public'
    groups = [{'station': 'a', 'date': '2026-01-01', 'category': 'train', 'event': 'departure'}]
    for corridor in ('a', 'b'):
        store = PublicStore(path)
        scope = store.scoped(corridor, '2026-01-01')
        collect(client, scope, groups, corridor_id=corridor, timezone_name='UTC')
    a = store.scoped('a', '2026-01-01').read()
    b = store.scoped('b', '2026-01-01').read()
    assert a['journeys'][0].id == b['journeys'][0].id
    assert a['observations'][0].linked_journey_id == b['observations'][0].linked_journey_id == a['journeys'][0].id
    assert ledger.snapshot()['used'] == 2


def test_collector_scoped_confirmation_revision_and_new_departure(tmp_path):
    from rail_tracker.public_identity import fingerprint
    now = datetime.now(timezone.utc)
    raw = {'number': '1', 'transport_type': 'train', 'uid': 'u', 'start_date': '2026-01-01', 'stops': [
        {'station': {'code': 'a'}, 'departure': '2026-01-01T10:00:00Z'},
        {'station': {'code': 'b'}, 'arrival': '2026-01-01T15:00:00Z'}]}
    def handler(request):
        if request.url.path.endswith('schedule/'):
            return httpx.Response(200, json={'pagination': {'total': 1, 'offset': 0, 'limit': 100},
                'schedule': [{'departure': raw['stops'][0]['departure'], 'thread': {'uid': raw['uid'], 'number': '1', 'transport_type': 'train'}}]})
        return httpx.Response(200, json=raw)
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    store = PublicStore(tmp_path / 'public')
    scope = store.scoped('a', '2026-01-01')
    groups = [dict(station='a', date='2026-01-01', category='train', event='departure')]
    def run(**kwargs):
        with sqlite3.connect(store.path) as db:
            db.execute('DELETE FROM response_cache')
        collect(client, scope, groups, corridor_id='a', timezone_name='UTC', **kwargs)
        return scope.read()['journeys']
    old = run()[0]
    raw['stops'][0]['departure'] = '2026-01-01T11:00:00Z'
    raw['stops'][1]['station']['code'] = 'c'
    changed = normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='UTC', corridor_id='a').journey
    assert run() == []
    proof = dict(provider='yandex', service_date='2026-01-01', old_uid='u', old_origin_station='a',
                 old_origin_time='2026-01-01T10:00:00+00:00', new_uid='u', origin_station='a',
                 origin_time='2026-01-01T11:00:00+00:00', fingerprint=fingerprint(changed), source_confirmation='fixture proof')
    wrong = dict(proof, old_origin_station='wrong')
    assert run(approved_aliases={old.id: wrong}) == []
    revised = run(approved_aliases={old.id: proof})[0]
    assert revised.id == old.id and revised.schedule_revision != old.schedule_revision
    raw['stops'][0]['departure'] = '2026-01-01T12:00:00Z'
    new = normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='UTC', corridor_id='a').journey
    departure_proof = dict(proof, prior_id=old.id, old_origin_time='2026-01-01T11:00:00+00:00',
                           origin_time='2026-01-01T12:00:00+00:00', fingerprint=fingerprint(new))
    assert run(new_departure_confirmations=[departure_proof])[0].id != old.id
