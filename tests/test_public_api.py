import asyncio
from datetime import date, datetime, timezone, timedelta
import json

import httpx
import pytest

from rail_tracker.public_api import create_app
from rail_tracker.public_store import PublicStore
from rail_tracker.public_geometry import GeometryCatalog, coordinates_checksum, load_catalog
from rail_tracker.positioning import distance
from rail_tracker.public_normalize import normalize_thread
from rail_tracker.public_collector import ProductionLedger, collect
from rail_tracker.quota import QuotaLedger
from rail_tracker.schedule_probe import ProbeClient, ProbeError


def test_public_api_snapshot_and_cursor(tmp_path):
    store = PublicStore(tmp_path / 'public.db')
    now = datetime.now(timezone.utc)
    def journey(identifier):
        return dict(id=identifier, corridor_id='c', service_date='2026-01-01', origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[])
    store.publish([journey('a'), journey('b')], now)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url='http://test') as client:
            first = await client.get('/api/v1/public/journeys', params={'corridor_id': 'c', 'limit': 1})
            assert first.status_code == 200
            assert first.json()['journeys'][0]['id'] == 'a'
            cursor = first.json()['next_cursor']
            second = await client.get('/api/v1/public/journeys', params={'corridor_id': 'c', 'cursor': cursor})
            assert [j['id'] for j in second.json()['journeys']] == ['b']
            assert (await client.get('/api/v1/public/journeys', params={'corridor_id': 'other', 'cursor': cursor})).status_code == 409
            pos = await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'limit': 1})
            assert pos.json()['positions'][0]['missing_reason'] == 'insufficient_geometry'
            next_pos = await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'cursor': pos.json()['next_cursor']})
            assert next_pos.json()['generated_at'] == pos.json()['generated_at']
            assert (await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'at': '2026-01-01T00:00:00'})).status_code == 422
            assert (await client.get('/api/v1/owner/status')).status_code == 404
            store.publish([journey('a')], now)
            assert (await client.get('/api/v1/public/journeys', params={'corridor_id': 'c', 'cursor': cursor})).status_code == 409
    asyncio.run(run())


def topology(coords):
    ids = [str(i) for i in range(len(coords))]
    return {'ordered_nodes': ids, 'nodes': dict(zip(ids, coords)), 'edges': list(zip(ids, ids[1:]))}


def test_catalog_rejects_discontinuity_checksum_and_length():
    coords = [(37.0, 55.0), (37.001, 55.0)]
    base = dict(id='g', version='v', coordinates=coords, length_m=distance(*coords), provenance='osm', license='ODbL', imported_at=datetime(2026, 1, 1, tzinfo=timezone.utc), checksum=coordinates_checksum(coords), verified=True)
    with pytest.raises(ValueError): GeometryCatalog([base])
    broken = topology(coords)
    broken['edges'] = []
    with pytest.raises(ValueError): GeometryCatalog([base], topology={('g', 'v'): broken})
    base.update(coordinates=coords, length_m=distance(*coords), checksum='bad')
    with pytest.raises(ValueError): GeometryCatalog([base], topology={('g', 'v'): topology(coords)})
    base.update(checksum=coordinates_checksum(coords), length_m=1)
    with pytest.raises(ValueError): GeometryCatalog([base], topology={('g', 'v'): topology(coords)})


def test_reviewed_geometry_and_schedule_over_http(tmp_path):
    store = PublicStore(tmp_path / 'geometry.db')
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stops = [dict(station_id='a', sequence=0, timezone='UTC', kind='stop', chainage_m=0, arrival_utc='2026-01-01T00:00:00Z', departure_utc='2026-01-01T00:10:00Z'), dict(station_id='b', sequence=1, timezone='UTC', kind='stop', chainage_m=1000, arrival_utc='2026-01-01T00:20:00Z', departure_utc='2026-01-01T00:25:00Z')]
    j = dict(id='a', corridor_id='c', service_date='2026-01-01', origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id='g', geometry_version='v', stops=stops)
    store.publish([j], datetime.now(timezone.utc))
    coordinates = [(37.0, 55.0), (37.005, 55.0), (37.01, 55.0), (37.015, 55.0)]
    length = sum(distance(a, b) for a, b in zip(coordinates, coordinates[1:]))
    stops[1]['chainage_m'] = length
    store.publish([j], datetime.now(timezone.utc))
    geometry = dict(id='g', version='v', coordinates=coordinates, length_m=length, provenance='osm', license='ODbL', imported_at=now, checksum=coordinates_checksum(coordinates), verified=True)
    proof = {'evidence': 'synthetic reviewed test', 'stops': [{'station_id': 'a', 'sequence': 0, 'chainage_m': 0}, {'station_id': 'b', 'sequence': 1, 'chainage_m': length}]}
    catalog = GeometryCatalog([geometry], {'a': ('g', 'v')}, {('g', 'v'): topology(coordinates)}, {'a': proof})
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store, catalog)), base_url='http://test') as client:
            assert (await client.get('/api/v1/public/geometries/g', params={'version': 'v'})).status_code == 200
            dwell = await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'at': '2026-01-01T00:05:00Z'})
            moving = await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'at': '2026-01-01T00:15:00Z'})
            assert dwell.json()['positions'][0]['coordinates'] == [37, 55]
            assert moving.json()['positions'][0]['coordinates'][0] > 37
            assert moving.json()['positions'][0]['method'] == 'schedule_estimate'
    asyncio.run(run())


def test_empty_store_is_safe(tmp_path):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(PublicStore(tmp_path / 'empty.db'))), base_url='http://test') as client:
            response = await client.get('/api/v1/public/status')
            assert response.status_code == 503
            assert set(response.json()) == {'code', 'message', 'request_id'}
    asyncio.run(run())


def test_normalized_thread_reviewed_binding_to_http(tmp_path):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    raw = {'uid': 'u', 'number': '1', 'transport_type': 'train', 'start_date': '2026-01-01', 'stops': [
        {'station': {'code': 'a'}, 'arrival': None, 'departure': '2026-01-01 00:00:00'},
        {'station': {'code': 'b'}, 'arrival': '2026-01-01 00:20:00', 'departure': None}]}
    journey = normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='UTC', corridor_id='c').journey
    assert journey.stops[0].chainage_m is None
    coordinates = [(37.0, 55.0), (37.001, 55.0)]
    length = distance(*coordinates)
    geometry = dict(id='g', version='v', coordinates=coordinates, length_m=length, provenance='osm', license='ODbL', imported_at=now, checksum=coordinates_checksum(coordinates), verified=True)
    proof = {'evidence': 'synthetic reviewed test', 'stops': [{'station_id': 'a', 'sequence': 0, 'chainage_m': 0}, {'station_id': 'b', 'sequence': 1, 'chainage_m': length}]}
    catalog = GeometryCatalog([geometry], {journey.id: ('g', 'v')}, {('g', 'v'): topology(coordinates)}, {journey.id: proof})
    bound = catalog.bind_journey(journey)
    store = PublicStore(tmp_path / 'bound.db')
    store.publish([bound], datetime.now(timezone.utc))
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store, catalog)), base_url='http://test') as client:
            response = await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'at': '2026-01-01T00:10:00Z'})
            assert response.json()['positions'][0]['coordinates'][0] == pytest.approx(37.0005)
    asyncio.run(run())


def test_collector_configured_binding_to_api(tmp_path):
    now = datetime.now(timezone.utc)
    raw = {'uid': 'u', 'number': '1', 'transport_type': 'train', 'start_date': '2026-01-01', 'stops': [
        {'station': {'code': 'a'}, 'arrival': None, 'departure': '2026-01-01 00:00:00'},
        {'station': {'code': 'b'}, 'arrival': '2026-01-01 00:20:00', 'departure': None}]}
    journey = normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='UTC', corridor_id='c').journey
    coords = [(37.0, 55.0), (37.001, 55.0)]
    length = distance(*coords)
    geometry = dict(id='g', version='v', coordinates=coords, length_m=length, provenance='osm', license='ODbL', imported_at=now.isoformat(), checksum=coordinates_checksum(coords), verified=True)
    config = {'geometries': [geometry], 'bindings': {journey.id: ['g', 'v']},
        'topology': [{'geometry_id': 'g', 'version': 'v', **topology(coords)}],
        'stop_bindings': {journey.id: {'evidence': 'synthetic test', 'stops': [{'station_id': 'a', 'sequence': 0, 'chainage_m': 0}, {'station_id': 'b', 'sequence': 1, 'chainage_m': length}]}}}
    path = tmp_path / 'catalog.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    catalog = load_catalog(path)
    def handler(request):
        if 'schedule' in request.url.path:
            return httpx.Response(200, json={'pagination': {'total': 1, 'offset': 0, 'limit': 100}, 'schedule': [{'departure': '2026-01-01 00:00:00', 'thread': {'uid': 'u', 'number': '1', 'transport_type': 'train'}}]})
        return httpx.Response(200, json=raw)
    ledger = QuotaLedger(tmp_path / 'quota.db')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    store = PublicStore(tmp_path / 'public.db')
    collect(client, store, [{'station': 'a', 'date': '2026-01-01', 'category': 'train', 'event': 'departure'}], corridor_id='c', timezone_name='UTC', geometry_catalog=catalog)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store, load_catalog(path))), base_url='http://test') as http:
            result = await http.get('/api/v1/public/positions', params={'corridor_id': 'c', 'at': '2026-01-01T00:10:00Z'})
            assert result.json()['positions'][0]['coordinates'][0] == pytest.approx(37.0005)
    asyncio.run(run())


def test_reference_catalog_collector_to_default_api(tmp_path, monkeypatch):
    from rail_tracker.public_bindings import load_reference_catalog
    monkeypatch.delenv('RAIL_PUBLIC_GEOMETRY_CATALOG', raising=False)
    catalog = load_reference_catalog()
    variant = catalog.variants[0]
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    def thread(uid, stations):
        return {'uid': uid, 'number': uid, 'transport_type': variant['category'], 'start_date': '2026-01-01',
                'stops': [{'station': {'code': station},
                           'arrival': (start + timedelta(minutes=i)).strftime('%Y-%m-%d %H:%M:%S') if i else None,
                           'departure': (start + timedelta(minutes=i)).strftime('%Y-%m-%d %H:%M:%S') if i < len(stations)-1 else None}
                          for i, station in enumerate(stations)]}
    known = thread('known', variant['stations'])
    unknown = thread('unknown', ['unknown-a', 'unknown-b'])
    def handler(request):
        if 'schedule' in request.url.path:
            return httpx.Response(200, json={'pagination': {'total': 2, 'offset': 0, 'limit': 100}, 'schedule': [{'departure': '2026-01-01 00:00:00', 'thread': {'uid': uid, 'number': uid, 'transport_type': variant['category']}} for uid in ('known', 'unknown')]})
        return httpx.Response(200, json=known if request.url.params['uid'] == 'known' else unknown)
    now = datetime.now(timezone.utc)
    ledger = QuotaLedger(tmp_path / 'quota.db')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    store = PublicStore(tmp_path / 'public.db')
    collect(client, store, [{'station': variant['stations'][0], 'date': '2026-01-01', 'category': variant['category'], 'event': 'departure'}], corridor_id='moscow-klin', timezone_name='UTC', geometry_catalog=catalog)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store)), base_url='http://test') as http:
            result = await http.get('/api/v1/public/positions', params={'corridor_id': 'moscow-klin', 'at': '2026-01-01T00:00:30Z'})
            positions = result.json()['positions']
            assert len(positions) == 1
            assert positions[0]['coordinates'] is not None
            observations = (await http.get('/api/v1/public/schedule-observations', params={'corridor_id': 'moscow-klin'})).json()
            assert len(observations['observations']) == 2
            assert observations['unresolved_count'] == 1
    asyncio.run(run())


def test_metadata_endpoints_and_repeated_pages_avoid_payload_reads(tmp_path, monkeypatch):
    store = PublicStore(tmp_path / 'cache.db')
    now = datetime.now(timezone.utc)
    def journey(i):
        return dict(id=i, corridor_id='c', service_date='2026-01-01', origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[])
    store.scoped('c', '2026-01-01').publish([journey('a'), journey('b')], now)
    calls = []
    original = store.read
    def counted(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(store, 'read', counted)
    app = create_app(store)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            await client.get('/api/v1/public/corridors')
            await client.get('/api/v1/public/geometries/missing', params={'version': 'v'})
            assert calls == []
            first = await client.get('/api/v1/public/journeys', params={'corridor_id': 'c', 'limit': 1})
            cursor = first.json()['next_cursor']
            await client.get('/api/v1/public/journeys', params={'corridor_id': 'c', 'cursor': cursor})
            assert calls == [('c',)]
            await client.get('/api/v1/public/status')
            await client.get('/api/v1/public/status')
            assert calls == [('c',)]
            store.scoped('c', '2026-01-01').publish([journey('a')], now)
            assert (await client.get('/api/v1/public/journeys', params={'corridor_id': 'c', 'cursor': cursor})).status_code == 409
    asyncio.run(run())


def test_configured_corridors_hide_disabled_snapshot_data(tmp_path):
    store = PublicStore(tmp_path / 'disabled.db')
    now = datetime.now(timezone.utc)
    def journey(c):
        return dict(id=c, corridor_id=c, service_date='2026-01-01', origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[])
    for c in ('a', 'b'):
        store.scoped(c, '2026-01-01').publish([journey(c)], now)
    app = create_app(store, corridors=[dict(id='a', name='A', station_ids=[], coverage_version='v')])
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.get('/api/v1/public/journeys', params={'corridor_id': 'b'})).json()['journeys'] == []
            assert (await client.get('/api/v1/public/journeys/b')).status_code == 404
            coverage = (await client.get('/api/v1/public/status')).json()['coverage']
            assert {x['corridor_id'] for x in coverage} == {'a'}
    asyncio.run(run())


def test_failed_refresh_keeps_fresh_overnight_positions_and_warning(tmp_path):
    now = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day = (midnight - timedelta(days=1)).date().isoformat()
    receipt = now - timedelta(minutes=30)
    coords = [(37.0, 55.0), (37.001, 55.0)]
    length = distance(*coords)
    stops = [dict(station_id='a', sequence=0, timezone='UTC', kind='stop', chainage_m=0, arrival_utc=(midnight-timedelta(minutes=20)).isoformat(), departure_utc=(midnight-timedelta(minutes=10)).isoformat()), dict(station_id='b', sequence=1, timezone='UTC', kind='stop', chainage_m=length, arrival_utc=(midnight+timedelta(minutes=10)).isoformat(), departure_utc=(midnight+timedelta(minutes=20)).isoformat())]
    base = dict(corridor_id='c', service_date=day, origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id='g', geometry_version='v', stops=stops)
    ids = ['fresh', 'old', 'future', 'cancelled', 'unbound']
    journeys = [dict(base, id=i, **({'geometry_id': None, 'geometry_version': None, 'stops': [dict(stop, chainage_m=None) for stop in stops]} if i == 'unbound' else {})) for i in ids]
    geometry = dict(id='g', version='v', coordinates=coords, length_m=length, provenance='osm', license='ODbL', imported_at=receipt, checksum=coordinates_checksum(coords), verified=True)
    proof = {'evidence': 'synthetic test', 'stops': [{'station_id': 'a', 'sequence': 0, 'chainage_m': 0}, {'station_id': 'b', 'sequence': 1, 'chainage_m': length}]}
    bound = [i for i in ids if i != 'unbound']
    catalog = GeometryCatalog([geometry], {i: ('g', 'v') for i in bound}, {('g', 'v'): topology(coords)}, {i: proof for i in bound})
    store = PublicStore(tmp_path / 'public.db')
    scoped = store.scoped('c', day)
    revision = scoped.publish(journeys, receipt, cancelled=['cancelled'], journey_receipts={'old': now - timedelta(hours=24, seconds=5), 'future': now + timedelta(hours=1)})
    ledger = QuotaLedger(tmp_path / 'quota.db')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    def failure(request):
        raise httpx.ConnectError('offline', request=request)
    source = ProbeClient('test', ProductionLedger(ledger), transport=httpx.MockTransport(failure))
    with pytest.raises(ProbeError):
        collect(source, scoped, [{'station': 'a', 'date': day, 'category': 'train', 'event': 'departure'}], corridor_id='c', timezone_name='UTC', now=now)
    assert scoped.read()['revision'] == revision and scoped.read()['received_at'] == receipt
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(store, catalog)), base_url='http://test') as client:
            response = await client.get('/api/v1/public/positions', params={'corridor_id': 'c', 'at': midnight.isoformat()})
            assert response.status_code == 200
            positions = {x['journey_id']: x for x in response.json()['positions']}
            assert positions['fresh']['coordinates'] is not None and positions['fresh']['method'] == 'schedule_estimate'
            assert datetime.fromisoformat(positions['fresh']['source_received_at'].replace('Z', '+00:00')) == receipt
            assert positions['old']['missing_reason'] == 'stale' and positions['future']['missing_reason'] == 'stale'
            assert positions['cancelled']['missing_reason'] == 'cancelled'
            assert positions['unbound']['missing_reason'] == 'insufficient_geometry'
            status = (await client.get('/api/v1/public/status')).json()['sources'][0]
            assert status['failure_reason'] == 'source_unavailable' and status['state'] == 'stale'
            assert datetime.fromisoformat(status['last_success_at'].replace('Z', '+00:00')) == receipt
    asyncio.run(run())


def test_partial_representation_and_cursor():
    from rail_tracker.contracts import Journey, RouteGeometry, Model, StopCall
    from pydantic import create_model, ValidationError
    from datetime import date
    LegacyJourney = create_model('LegacyJourney', __base__=Model, id=(str, ...), corridor_id=(str, ...), service_date=(date, ...), origin_timezone=(str, ...), train_number=(str, ...), category=(str, ...), schedule_revision=(str, ...), geometry_id=(str | None, ...), geometry_version=(str | None, ...), stops=(list[StopCall], ...))
    LegacyPosition = create_model('LegacyPosition', __base__=Model, **{name: (field.annotation, ... if field.is_required() else field.default) for name, field in __import__('rail_tracker.contracts', fromlist=['PublicPositionSnapshot']).PublicPositionSnapshot.model_fields.items() if name != 'schedule_revision'})
    now = datetime.now(timezone.utc)
    stops = [dict(station_id=str(i), sequence=i, timezone='UTC', kind='stop', chainage_m=None, arrival_utc=(now + timedelta(minutes=i*10)).isoformat(), departure_utc=(now + timedelta(minutes=i*10)).isoformat()) for i in range(3)]
    def make(identifier):
        return Journey.model_validate(dict(id=identifier, corridor_id='c', service_date=now.date(), origin_timezone='UTC', train_number='1', category='train', schedule_revision='rev', geometry_id=None, geometry_version=None, stops=stops, corridor_binding=dict(geometry_id='g', geometry_version='v', start_sequence=1, end_sequence=2, chainages_m=[0, 100])))
    geom = RouteGeometry.model_validate(dict(id='g', version='v', coordinates=[[37,55],[38,55]], length_m=100, provenance='osm', license='ODbL', imported_at=now, checksum='x', verified=True))
    class Store:
        def read(self): return dict(journeys=[make('a'), make('b')], observations=[], revision='r', received_at=now, rejected_threads_count=0)
    class Catalog:
        def for_journey(self, journey): return geom
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(Store(), Catalog())), base_url='http://test') as client:
            base = {'corridor_id':'c', 'limit':1}
            old = (await client.get('/api/v1/public/journeys', params=base)).json()
            legacy = LegacyJourney.model_validate(old['journeys'][0])
            assert legacy.geometry_id is None and all(stop.chainage_m is None for stop in legacy.stops)
            assert 'geometry_version' in old['journeys'][0] and 'arrival_utc' in old['journeys'][0]['stops'][0]
            detail = (await client.get('/api/v1/public/journeys/a')).json()
            LegacyJourney.model_validate(detail)
            assert 'corridor_binding' not in old['journeys'][0]
            assert old['journeys'][0]['geometry_id'] is None and old['journeys'][0]['stops'][0]['chainage_m'] is None
            assert (await client.get('/api/v1/public/journeys', params={**base, 'cursor':old['next_cursor'], 'include_corridor_binding':'true'})).status_code == 409
            extended = (await client.get('/api/v1/public/journeys/a', params={'include_corridor_binding':'true'})).json()
            assert extended['corridor_binding']['start_sequence'] == 1
            with pytest.raises(ValidationError): LegacyJourney.model_validate(extended)
            at = (now + timedelta(minutes=15)).isoformat()
            oldpos = (await client.get('/api/v1/public/positions', params={**base, 'at':at})).json()
            LegacyPosition.model_validate(oldpos['positions'][0])
            assert all(key in oldpos['positions'][0] for key in ('coordinates', 'source_observed_at', 'source_received_at', 'method'))
            assert oldpos['positions'][0]['coordinates'] is None and 'schedule_revision' not in oldpos['positions'][0]
            assert (await client.get('/api/v1/public/positions', params={**base, 'cursor':oldpos['next_cursor'], 'include_corridor_binding':'true'})).status_code == 409
            newpos = (await client.get('/api/v1/public/positions', params={**base, 'at':at, 'include_corridor_binding':'true'})).json()['positions'][0]
            assert newpos['coordinates'] == pytest.approx([37.5,55]) and newpos['schedule_revision'] == 'rev'
            with pytest.raises(ValidationError): LegacyPosition.model_validate(newpos)
    asyncio.run(run())
