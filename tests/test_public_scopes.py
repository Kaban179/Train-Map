from datetime import datetime, timezone
from rail_tracker.public_store import PublicStore


def test_empty_scopes_keep_independent_dates_and_receipts(tmp_path):
    store = PublicStore(tmp_path / 'public.sqlite')
    first = datetime(2026, 11, 29, tzinfo=timezone.utc)
    second = datetime(2026, 11, 30, tzinfo=timezone.utc)
    store.scoped('a', '2026-11-29').publish([], first)
    store.scoped('b', '2026-11-30').publish([], second)
    result = store.read()
    assert {(x['corridor_id'], x['service_date'], x['checked_at']) for x in result['scopes']} == {
        ('a', '2026-11-29', first), ('b', '2026-11-30', second)}
    assert result['received_at'] == second


def test_failure_is_scoped_and_visible_without_snapshot(tmp_path):
    import asyncio
    import httpx
    from rail_tracker.public_api import create_app
    store = PublicStore(tmp_path / 'public.sqlite')
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    def journey(c):
        return dict(id=c, corridor_id=c, service_date=day, origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[])
    store.scoped('a', day).publish([journey('a')], now)
    store.scoped('a', day).record_failure(now)
    store.scoped('missing', day).record_failure(now)
    store.scoped('b', day).publish([journey('b')], now)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url='http://test') as client:
            status = (await client.get('/api/v1/public/status')).json()
            assert status['sources'][0]['state'] == 'stale'
            assert any(x['corridor_id'] == 'missing' and x['state'] == 'unavailable' for x in status['coverage'])
            for corridor, expected in [('a', True), ('b', False)]:
                data = (await client.get('/api/v1/public/positions', params={'corridor_id': corridor})).json()
                assert data['positions'][0]['stale'] is expected
    asyncio.run(check())


def test_cursor_rejected_when_failed_scope_changes(tmp_path):
    import asyncio
    import httpx
    from rail_tracker.public_api import create_app
    store = PublicStore(tmp_path / 'public.sqlite')
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    def journey(i):
        return dict(id=i, corridor_id='a', service_date=day, origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[])
    store.scoped('a', day).publish([journey('1'), journey('2')], now)
    store.scoped('a', day).record_failure(now)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url='http://test') as client:
            response = await client.get('/api/v1/public/positions', params={'corridor_id': 'a', 'limit': 1})
            cursor = response.json()['next_cursor']
            store.scoped('a', day).publish([journey('1'), journey('2')], now)
            store.scoped('b', day).record_failure(now)
            response = await client.get('/api/v1/public/positions', params={'corridor_id': 'a', 'limit': 1, 'cursor': cursor})
            assert response.status_code == 409
    asyncio.run(check())


def test_same_observation_id_across_corridors_and_prune(tmp_path):
    store = PublicStore(tmp_path / 'shared.sqlite')
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    def observation(corridor):
        return dict(id='shared', corridor_id=corridor, source='yandex', train_number='1', category='train', station_id='station', arrival_utc=None, departure_utc=now, query_date=day, query_event='departure', received_at=now, linked_journey_id=None, missing_reason='unresolved_match')
    for corridor in ('a', 'b'):
        store.scoped(corridor, day).publish([], now, observations=[observation(corridor)])
    assert {o.corridor_id for o in store.read()['observations']} == {'a', 'b'}
    store.scoped('b', day).record_failure(now)
    store.prune_disabled({'a'})
    assert {o.corridor_id for o in store.read()['observations']} == {'a'}
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM public_scope_state WHERE corridor='b'").fetchone()[0] == 0


def test_prune_disabled_migrates_legacy_without_losing_active_metadata(tmp_path):
    store = PublicStore(tmp_path / 'legacy.sqlite')
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    def journey(c):
        return dict(id=c, corridor_id=c, service_date=day, origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[])
    store.publish([journey('a'), journey('b')], now, cancelled=['a', 'b'], aliases={'a': ['A'], 'b': ['B']}, journey_receipts={'a': now, 'b': now})
    store.prune_disabled({'a'})
    result = store.read()
    assert [j.id for j in result['journeys']] == ['a']
    assert result['cancelled'] == ['a'] and result['aliases'] == {'a': ['A']}
    assert result['received_at'] == now
    with store.connect() as db:
        payload = __import__('json').loads(db.execute('SELECT payload FROM snapshots').fetchone()[0])
        assert set(payload['journey_receipts']) == {'a'}
        assert db.execute('SELECT count(*) FROM snapshots').fetchone()[0] == 1
    store.prune_disabled(set())
    assert store.read() is None
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM snapshots').fetchone()[0] == 0
