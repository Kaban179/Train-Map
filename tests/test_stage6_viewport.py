import asyncio
from datetime import datetime, timezone

import httpx
from types import SimpleNamespace
from rail_tracker.contracts import Journey
from rail_tracker.public_api import create_app
from rail_tracker.public_store import PublicStore


def test_viewport_current_position_cursor_and_null(tmp_path):
    now = datetime.now(timezone.utc)
    stamps = ['2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z']
    def journey(id, geometry=True):
        return dict(id=id, corridor_id='c', service_date='2026-01-01', origin_timezone='UTC', train_number=id, category='train', schedule_revision='1', geometry_id='g' if geometry else None, geometry_version='v' if geometry else None, stops=[dict(station_id=str(i), sequence=i, timezone='UTC', kind='stop', chainage_m=i*1000 if geometry else None, arrival_utc=t, departure_utc=t) for i,t in enumerate(stamps)])
    store = PublicStore(tmp_path / 'test.db')
    unknown = journey('unknown', False)
    for stop in unknown['stops']:
        stop['arrival_utc'] = stop['departure_utc'] = None
    store.publish([journey('a'), journey('b'), unknown], now)
    g = SimpleNamespace(id='g', version='v', coordinates=[(0,0),(1,0)], length_m=1000, provenance='fixture', verified=True)
    class Catalog:
        def for_journey(self, j): return g if j.geometry_id else None
        def get(self, *args): return g
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store, Catalog())), base_url='http://test') as client:
            bbox = dict(west=0.4, south=-1, east=0.6, north=1, at='2026-01-01T00:30:00Z', limit=1)
            first = (await client.get('/api/v1/public/viewport', params=bbox)).json()
            aggregate = (await client.get('/api/v1/public/viewport', params={**bbox, 'aggregate': 'true'})).json()
            assert aggregate['localized_count'] == 2
            assert sum(cell['count'] for cell in aggregate['aggregates']) == 2
            assert aggregate['markers'] == [] and aggregate['next_cursor'] is None
            assert first['coverage'] == 'partial'
            assert [x['journey_id'] for x in first['markers']] == ['a']
            cursor = first['next_cursor']
            second = await client.get('/api/v1/public/viewport', params={**bbox, 'cursor': cursor})
            assert [x['journey_id'] for x in second.json()['markers']] == ['b']
            # A freshness transition invalidates paginated views even if the revision is unchanged.
            index = next(iter(client._transport.app.state.viewport_indexes.values()))
            index.cache_until = 1
            assert (await client.get('/api/v1/public/viewport', params={**bbox, 'cursor': cursor})).status_code == 409
            assert (await client.get('/api/v1/public/viewport', params={**bbox, 'east': 0.7, 'cursor': cursor})).status_code == 409
            early = (await client.get('/api/v1/public/viewport', params={**bbox, 'at': stamps[0]})).json()
            assert early['markers'] == []
            assert (await client.get('/api/v1/public/journeys/unknown')).status_code == 200
            search = await client.get('/api/v1/public/search', params={'q': 'station name', 'stations': '0'})
            assert {j['id'] for j in search.json()['journeys']} == {'a', 'b', 'unknown'}
            detail = await client.get('/api/v1/public/position/unknown')
            assert detail.status_code == 200 and detail.json()['coordinates'] is None
            store.publish([journey(f'new{i:03}') for i in range(101)], now)
            assert (await client.get('/api/v1/public/viewport', params={**bbox, 'cursor': cursor})).status_code == 409
            first_many = (await client.get('/api/v1/public/viewport', params={**bbox, 'limit': 100})).json()
            assert first_many['localized_count'] == 101 and len(first_many['markers']) == 100
            last = (await client.get('/api/v1/public/viewport', params={**bbox, 'limit': 100, 'cursor': first_many['next_cursor']})).json()
            assert len(last['markers']) == 1 and last['next_cursor'] is None
            assert first_many['generated_at'] == last['generated_at']
    asyncio.run(run())


def test_fragment_query_does_not_bridge_gap():
    from datetime import timedelta
    from rail_tracker.contracts import CorridorBinding
    from rail_tracker.public_query import ViewportIndex, estimate_journey
    now = datetime.now(timezone.utc)
    stops = [dict(station_id=str(i), sequence=i, timezone='UTC', kind='stop', chainage_m=None, arrival_utc=now+timedelta(minutes=i*30), departure_utc=now+timedelta(minutes=i*30)) for i in range(4)]
    original = Journey(id='j', corridor_id='c', service_date=now.date(), origin_timezone='UTC', train_number='1', category='train', schedule_revision='1', geometry_id=None, geometry_version=None, stops=stops)
    def fragment(name, first, last, xs):
        binding = CorridorBinding(geometry_id=name, geometry_version='v', start_sequence=first, end_sequence=last, chainages_m=[0, 1000])
        j = original.model_copy(update={'corridor_binding': binding})
        g = SimpleNamespace(id=name, version='v', coordinates=[(xs[0],0), (xs[1],0)], length_m=1000, provenance='fixture', verified=True)
        return j, g
    class Catalog:
        def fragments_for_journey(self, j): return [fragment('a',0,1,(0,1)), fragment('b',2,3,(2,3))]
    query = ViewportIndex(dict(journeys=[original], received_at=now), Catalog())
    assert len(query.query((-1,-1,4,1), now+timedelta(minutes=15))) == 1
    assert query.query((-1,-1,4,1), now+timedelta(minutes=45)) == []
    assert estimate_journey(Catalog(), original, now+timedelta(minutes=45), now)[1].coordinates is None
    assert len(query.query((-1,-1,4,1), now+timedelta(minutes=75))) == 1


def test_manifest_station_metadata_has_no_fixture_coordinates(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from rail_tracker.public_catalog import digest
    source = json.loads(Path('configs/stage6-fixtures.json').read_text(encoding='utf-8'))
    source['stations'][0]['name'] = 'Тестовая станция'
    source['checksum'] = digest({k: v for k, v in source.items() if k != 'checksum'})
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(source, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setenv('RAIL_PUBLIC_CONFIG', str(path))
    store = PublicStore(tmp_path / 'test.db')
    store.publish([], datetime.now(timezone.utc))
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url='http://test') as client:
            data = (await client.get('/api/v1/public/stations')).json()
            station = next(x for x in data['stations'] if x['id'] == source['stations'][0]['id'])
            assert station['name'] == 'Тестовая станция'
            assert station['provenance'] == 'manifest:' + source['revision']
            assert 'coordinates' not in station
            corridors = (await client.get('/api/v1/public/corridors')).json()['corridors']
            assert {c['id'] for c in corridors} == {c['id'] for c in source['corridors']}
    asyncio.run(run())


def test_through_journey_membership_search_and_pagination(tmp_path):
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    stops = [dict(station_id=station, sequence=i, timezone='UTC', kind='stop', chainage_m=None,
                  arrival_utc=None, departure_utc=None) for i, station in enumerate(['outer', 'middle', 'far'])]
    def trip(id, corridor):
        return dict(id=id, corridor_id=corridor, service_date=day, origin_timezone='UTC', train_number='123',
                    category='train', schedule_revision='1', geometry_id=None, geometry_version=None, stops=stops)
    class Catalog:
        def for_journey(self, journey): return None
    async def check(order):
        store = PublicStore(tmp_path / ('-'.join(order) + '.db'))
        for corridor in order:
            store.publish([trip('through', corridor), trip('second', corridor)], now, scope=(corridor, day))
        unrestricted = create_app(store, Catalog(), corridor_zones={'a': 'UTC', 'b': 'UTC'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=unrestricted), base_url='http://test') as client:
            for corridor in ('a', 'b'):
                params = {'corridor_id': corridor, 'q': '123', 'membership': 'true'}
                found = (await client.get('/api/v1/public/search', params=params)).json()['journeys']
                assert {item['id'] for item in found} == {'through', 'second'}
                found = (await client.get('/api/v1/public/journeys', params={'corridor_id': corridor, 'membership': 'true'})).json()['journeys']
                assert {item['id'] for item in found} == {'through', 'second'}
            snapshot = store.read()
            legacy_corridor = snapshot['journeys'][0].corridor_id
            for corridor in ('a', 'b'):
                found = (await client.get('/api/v1/public/search', params={'corridor_id': corridor, 'q': '123'})).json()['journeys']
                assert bool(found) == (corridor == legacy_corridor)
        corridors = [dict(id='a', name='A', station_ids=['outer', 'middle'], coverage_version='1')]
        app = create_app(store, Catalog(), corridors=corridors, corridor_zones={'a': 'UTC', 'b': 'UTC'})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            query = {'corridor_id': 'a', 'membership': 'true', 'q': '123', 'limit': 1}
            first = (await client.get('/api/v1/public/search', params=query)).json()
            second = (await client.get('/api/v1/public/search', params={**query, 'cursor': first['next_cursor']})).json()
            assert {x['id'] for x in first['journeys'] + second['journeys']} == {'through', 'second'}
            assert second['next_cursor'] is None
            by_station = (await client.get('/api/v1/public/search', params={**query, 'q': 'external name', 'stations': 'far', 'limit': 100})).json()
            assert {x['id'] for x in by_station['journeys']} == {'through', 'second'}
            assert (await client.get('/api/v1/public/search', params={**query, 'corridor_id': 'b'})).json()['journeys'] == []
            listing = (await client.get('/api/v1/public/journeys', params={'corridor_id': 'a', 'membership': 'true'})).json()
            assert {x['id'] for x in listing['journeys']} == {'through', 'second'}
            detail = (await client.get('/api/v1/public/active-detail/through')).json()
            assert detail['journey']['id'] == 'through' and detail['position']['coordinates'] is None
            store.publish([trip('third', 'a')], now + timedelta(seconds=1), scope=('a', day))
            assert (await client.get('/api/v1/public/search', params={**query, 'cursor': first['next_cursor']})).status_code == 409
    asyncio.run(check(['a', 'b']))
    asyncio.run(check(['b', 'a']))
