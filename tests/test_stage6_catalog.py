import json
import pytest
from rail_tracker.public_catalog import load_catalog, digest, reviewed_axis
from tools.stage6_pipeline import publish


def test_fixture_pipeline_and_revision_conflict(tmp_path):
    src = 'configs/stage6-fixtures.json'
    target = tmp_path / 'catalog.json'
    assert publish(src, target)
    assert not publish(src, target)
    catalog = load_catalog(target)
    assert len(catalog['corridors']) == 2
    assert len(catalog['segments']) == 3
    assert all(path['complete'] for path in catalog['paths'].values())
    altered = json.loads(target.read_text(encoding='utf-8'))
    altered['jobs'][0]['budget'] = 1
    altered['checksum'] = digest({k: v for k, v in altered.items() if k != 'checksum'})
    changed = tmp_path / 'changed.json'
    changed.write_text(json.dumps(altered), encoding='utf-8')
    with pytest.raises(ValueError, match='revision conflict'):
        publish(changed, target)


def test_axis_same_catalog_loader(tmp_path):
    path = tmp_path / 'axis.json'
    path.write_text(json.dumps(reviewed_axis('geometry/reviewed_axis.json')), encoding='utf-8')
    assert next(iter(load_catalog(path)['paths'].values()))['complete']


def test_catalog_date_modes_are_unambiguous(tmp_path):
    data = json.loads(open('configs/stage6-fixtures.json', encoding='utf-8').read())
    path = tmp_path / 'catalog.json'
    def save():
        data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
        path.write_text(json.dumps(data), encoding='utf-8')
    save()
    assert load_catalog(path)['jobs'][0]['dates']
    job = data['jobs'][0]
    job['date_mode'] = 'rolling'
    save()
    with pytest.raises(ValueError, match='date mode'):
        load_catalog(path)
    job['source'] = 'yandex'
    job.pop('dates')
    save()
    assert load_catalog(path)['jobs'][0]['date_mode'] == 'rolling'
    job['dates'] = ['2026-01-01']
    save()
    with pytest.raises(ValueError, match='date mode'):
        load_catalog(path)
    job['date_mode'] = 'invalid'
    save()
    with pytest.raises(ValueError, match='date mode'):
        load_catalog(path)


def test_reviewed_osm_manifest_config_and_bad_proof(tmp_path):
    from rail_tracker.public_config import load_corridors, CorridorCatalog
    data = reviewed_axis('geometry/reviewed_axis.json')
    data['corridors'][0]['axis_policy'] = 'geometry/reviewed_axis.json'
    first = data['stations'][0]['id']
    data['jobs'] = [{'id': 'job', 'corridor_id': data['corridors'][0]['id'],
                     'source': 'yandex', 'timezone': 'Europe/Moscow', 'budget': 1,
                     'dates': ['2026-01-01'], 'discovery_nodes': [first]}]
    data.pop('checksum')
    data['checksum'] = digest(data)
    path = tmp_path / 'axis.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    corridors = load_corridors(path)
    assert CorridorCatalog(corridors).catalogs[corridors[0]['id']].policy['corridor_id'] == corridors[0]['id']
    segment = data['segments'][0]
    segment['coordinates'][0][0] += 0.001
    segment['checksum'] = digest({k: v for k, v in segment.items() if k != 'checksum'})
    data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='OSM node evidence mismatch'):
        load_corridors(path)


def test_reviewed_axis_rejects_unproven_stop_chainage(tmp_path):
    from rail_tracker.public_config import load_corridors
    data = reviewed_axis('geometry/reviewed_axis.json')
    corridor = data['corridors'][0]
    corridor['axis_policy'] = 'geometry/reviewed_axis.json'
    data['jobs'] = [{'id': 'job', 'corridor_id': corridor['id'], 'source': 'yandex',
                     'timezone': 'Europe/Moscow', 'budget': 1, 'dates': ['2026-01-01'],
                     'discovery_nodes': [data['stations'][0]['id']]}]
    data['paths'][0]['stops'][1]['offset_m'] += 10
    data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='stop lacks reviewed axis evidence'):
        load_corridors(path)


def test_manifest_job_uses_namespaced_discovery_codes(tmp_path):
    from rail_tracker.public_config import load_corridors
    data = reviewed_axis('geometry/reviewed_axis.json')
    corridor = data['corridors'][0]
    corridor['axis_policy'] = 'geometry/reviewed_axis.json'
    station = data['stations'][0]
    original = station['id']
    station['id'] = 'internal-station'
    for stop in data['paths'][0]['stops']:
        if stop['station_id'] == original:
            stop['station_id'] = station['id']
    data['jobs'] = [{'id': 'job', 'corridor_id': corridor['id'], 'source': 'yandex',
                     'timezone': 'Europe/Moscow', 'budget': 3, 'dates': ['2026-01-01'],
                     'discovery_nodes': [station['id']]}]
    data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    job = load_corridors(path)[0]['jobs'][0]
    assert job['discovery_nodes'] == [original]
    assert job['dates'] == ['2026-01-01'] and job['budget'] == 3


def test_scheduler_sends_provider_code_from_canonical_manifest(tmp_path):
    from datetime import datetime, timedelta, timezone
    import httpx
    from rail_tracker.public_config import load_corridors
    from rail_tracker.public_scheduler import run_once
    from rail_tracker.public_store import PublicStore
    from rail_tracker.public_collector import ProductionLedger
    from rail_tracker.quota import QuotaLedger
    from rail_tracker.schedule_probe import ProbeClient
    now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    data = reviewed_axis('geometry/reviewed_axis.json')
    corridor = data['corridors'][0]
    corridor['axis_policy'] = 'geometry/reviewed_axis.json'
    station = data['stations'][0]
    external = station['id']
    station['id'] = 'canonical-station'
    for stop in data['paths'][0]['stops']:
        if stop['station_id'] == external:
            stop['station_id'] = station['id']
    data['jobs'] = [{'id': 'job', 'corridor_id': corridor['id'], 'source': 'yandex',
                     'timezone': 'UTC', 'budget': 3, 'dates': [now.date().isoformat()],
                     'discovery_nodes': [station['id']]}]
    data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(data), encoding='utf-8')
    corridors = load_corridors(manifest)
    calls = []
    def handler(request):
        calls.append(request.url.params['station'])
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(days=1), 0)
    client = ProbeClient('test-key', ProductionLedger(ledger, request_limit=3), transport=httpx.MockTransport(handler))
    result = run_once(tmp_path / 'state', client, PublicStore(tmp_path / 'public'), corridors, lambda _: None, now=now)
    assert calls == [external]
    assert any(item['status'] == 'published' for item in result)


def test_rolling_manifest_two_directions_through_production(tmp_path, monkeypatch):
    import hashlib
    from datetime import datetime, timedelta, timezone
    import httpx
    import rail_tracker.public_bindings as bindings
    import rail_tracker.public_catalog as catalog_module
    import rail_tracker.public_config as config
    from rail_tracker.positioning import distance
    from rail_tracker.public_scheduler import run_once
    from rail_tracker.public_store import PublicStore
    from rail_tracker.public_collector import ProductionLedger
    from rail_tracker.quota import QuotaLedger
    from rail_tracker.schedule_probe import ProbeClient

    def write(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return hashlib.sha256(path.read_bytes()).hexdigest()
    data = dict(schema_version=1, revision='synthetic-v1', stations=[], segments=[], paths=[], corridors=[], jobs=[])
    codes = ['shared', 'first', 'second']
    data['stations'] = [dict(id=c, codes=[dict(namespace='yandex', code=c)]) for c in codes]
    for i in range(2):
        coords = [[0.0, 0.0], [0.01, float(i) * 0.01]]
        nodes = ['shared-node', f'node{i}']
        pair = [codes[0], codes[i + 1]]
        length = distance(*coords)
        names = [f'g{i}.json', f's{i}.json', f'e{i}.json']
        values = [dict(geometry=dict(coordinates=coords), properties=dict(osm_node_ids=nodes)),
                  dict(features=[dict(properties=dict(provider_code=c, chainage_m=m, reviewed=True)) for c, m in zip(pair, [0, length])]),
                  dict(source_edges=[nodes])]
        hashes = dict(zip(names, [write(name, value) for name, value in zip(names, values)]))
        policy = dict(corridor_id=f'c{i}', geometry_prefix=f'axis{i}', version='v', geometry_file=names[0],
                      stations_file=names[1], evidence_file=names[2], source_sha256=hashes,
                      stations=[dict(station_id=c, chainage_m=m) for c, m in zip(pair, [0, length])],
                      segments=[pair], imported_at='2026-01-01T00:00:00Z', legacy_reference=False)
        write(f'p{i}.json', policy)
        segment = dict(id=f'seg{i}', version='v', source='osm', nodes=nodes, coordinates=coords,
                       proof=dict(geometry=dict(path=names[0], sha256=hashes[names[0]]), edges=dict(path=names[2], sha256=hashes[names[2]])))
        segment['checksum'] = digest(segment)
        data['segments'].append(segment)
        data['paths'].append(dict(id=f'path{i}', version='v', segments=[dict(id=f'seg{i}', version='v')],
                                  stops=[dict(sequence=j, station_id=c, occurrence=0, node_index=j) for j, c in enumerate(pair)]))
        data['corridors'].append(dict(id=f'c{i}', paths=[[f'path{i}', 'v']], axis_policy=f'p{i}.json', preload_hour=18, thread_limit=0))
        data['jobs'].append(dict(id=f'job{i}', corridor_id=f'c{i}', source='yandex', timezone='UTC', budget=4,
                                 date_mode='rolling', discovery_nodes=pair))
    data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(data), encoding='utf-8')
    original_verify, original_load = catalog_module.verify_osm_segment, bindings.load_axis_catalog
    manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()
    monkeypatch.setattr(catalog_module, 'verify_osm_segment', lambda segment, root: original_verify(segment, tmp_path))
    monkeypatch.setattr(bindings, 'load_axis_catalog', lambda path: original_load(path, root=tmp_path))
    monkeypatch.setattr(config, 'ROOT', tmp_path)
    corridors = config.load_corridors(manifest)
    now = datetime.now(timezone.utc).replace(hour=17, minute=0, second=0, microsecond=0)
    calls = []
    def handler(request):
        calls.append((request.url.params['station'], request.url.params['date']))
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    quota_path, state, path = tmp_path / 'quota', tmp_path / 'state', tmp_path / 'public'
    ledger = QuotaLedger(quota_path)
    ledger.initialize(now - timedelta(days=1), now + timedelta(days=5), 0)
    def client(limit):
        return ProbeClient('test', ProductionLedger(QuotaLedger(quota_path), request_limit=limit), transport=httpx.MockTransport(handler))
    run_once(state, client(2), PublicStore(path), corridors, lambda _: None, now=now)
    assert ledger.snapshot()['used'] == 2
    run_once(state, client(20), PublicStore(path), config.load_corridors(manifest), lambda _: None, now=now, clear_quota_wait=True)
    assert len(calls) == 3 and len(set(calls)) == 3
    assert all(PublicStore(path).scoped(c['id'], now.date()).read() is not None for c in corridors)
    pre = now + timedelta(hours=1)
    run_once(state, client(20), PublicStore(path), config.load_corridors(manifest), lambda _: None, now=pre)
    assert len(calls) == 6
    assert {day for _, day in calls} == {str(now.date()), str(pre.date() + timedelta(days=1))}
    midnight = now.replace(hour=0) + timedelta(days=1)
    previous_count = len(calls)
    run_once(state, client(20), PublicStore(path), config.load_corridors(manifest), lambda _: None, now=midnight)
    assert len(calls) == previous_count + 3
    assert {day for _, day in calls[previous_count:]} == {str(midnight.date())}
    assert all(PublicStore(path).scoped(c['id'], midnight.date()).read() is not None for c in corridors)
    run_once(state, client(30), PublicStore(path), config.load_corridors(manifest), lambda _: None, now=midnight + timedelta(days=1, hours=18))
    assert all(PublicStore(path).scoped(c['id'], midnight.date() + timedelta(days=2)).read() is not None for c in corridors)
    assert ledger.snapshot()['used'] == len(calls)
    assert hashlib.sha256(manifest.read_bytes()).hexdigest() == manifest_hash


def test_manifest_confirmation_structure(tmp_path):
    from rail_tracker.public_config import load_corridors
    data = json.loads(open('configs/stage6-fixtures.json', encoding='utf-8').read())
    fields = ('provider', 'service_date', 'old_uid', 'old_origin_station', 'old_origin_time',
              'new_uid', 'origin_station', 'origin_time', 'fingerprint', 'source_confirmation')
    evidence = {key: 'evidence' for key in fields}
    data['corridors'][0]['identity_confirmations'] = {'journey': evidence}
    data['corridors'][0]['new_departure_confirmations'] = [{**evidence, 'prior_id': 'journey'}]
    path = tmp_path / 'manifest.json'
    def save():
        data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
        path.write_text(json.dumps(data), encoding='utf-8')
    save()
    corridor = load_corridors(path)[0]
    assert corridor['identity_confirmations']['journey'] == evidence
    assert corridor['new_departure_confirmations'][0]['prior_id'] == 'journey'
    data['corridors'][0]['new_departure_confirmations'][0]['source_confirmation'] = ''
    save()
    with pytest.raises(ValueError, match='invalid identity confirmation'):
        load_corridors(path)


def test_two_synthetic_evidence_axes_and_gap(monkeypatch, tmp_path):
    # Synthetic proof files exercise the OSM validation protocol, not real OSM data.
    import hashlib
    from datetime import datetime, timedelta, timezone
    import rail_tracker.public_bindings as bindings
    import rail_tracker.public_catalog as catalog_module
    import rail_tracker.public_config as config
    import rail_tracker.public_api as api
    from rail_tracker.contracts import Journey
    from rail_tracker.positioning import distance
    from rail_tracker.public_query import estimate_journey
    def write(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return hashlib.sha256(path.read_bytes()).hexdigest()
    segments, paths, stations, policies = [], [], [], []
    references, stops = [], []
    for i in range(2):
        coords = [[float(i), 0.0], [float(i) + .01, 0.0]]
        nodes = [f'{i}a', f'{i}b']
        codes = [f's{i}a', f's{i}b']
        length = distance(*coords)
        names = [f'g{i}.json', f's{i}.json', f'e{i}.json']
        feature = {'geometry': {'coordinates': coords}, 'properties': {'osm_node_ids': nodes}}
        station_data = {'features': [{'properties': {'provider_code': c, 'chainage_m': m, 'reviewed': True}}
                                     for c, m in zip(codes, [0, length])]}
        evidence = {'source_edges': [nodes]}
        hashes = dict(zip(names, [write(names[0], feature), write(names[1], station_data), write(names[2], evidence)]))
        policy = dict(corridor_id='c', geometry_prefix=f'axis{i}', version='v', geometry_file=names[0],
                      stations_file=names[1], evidence_file=names[2], source_sha256=hashes,
                      stations=[{'station_id': c, 'chainage_m': m} for c, m in zip(codes, [0, length])],
                      segments=[codes], imported_at='2026-01-01T00:00:00Z', legacy_reference=False)
        policy_name = f'p{i}.json'
        write(policy_name, policy)
        policies.append(policy_name)
        segment = dict(id=f'seg{i}', version='v', source='osm', nodes=nodes, coordinates=coords,
                       proof={'geometry': {'path': names[0], 'sha256': hashes[names[0]]},
                              'edges': {'path': names[2], 'sha256': hashes[names[2]]}})
        segment['checksum'] = digest(segment)
        segments.append(segment)
        references.append({'id': segment['id'], 'version': 'v'})
        for j, code in enumerate(codes):
            stations.append({'id': code, 'codes': [{'namespace': 'yandex', 'code': code}]})
            stops.append({'sequence': i * 2 + j, 'station_id': code, 'occurrence': i, 'node_index': j})
    data = dict(schema_version=1, revision='v', stations=stations, segments=segments,
                paths=[dict(id='p', version='v', segments=references, stops=stops)],
                corridors=[dict(id='c', paths=[['p', 'v']], axis_policies=policies)],
                jobs=[dict(id='job', corridor_id='c', source='yandex', timezone='UTC', budget=1,
                           dates=['2026-01-01'], discovery_nodes=['s0a'])])
    data['checksum'] = digest(data)
    write('manifest.json', data)
    original_verify = catalog_module.verify_osm_segment
    original_load = bindings.load_axis_catalog
    monkeypatch.setattr(catalog_module, 'verify_osm_segment', lambda segment, root: original_verify(segment, tmp_path))
    monkeypatch.setattr(bindings, 'load_axis_catalog', lambda path: original_load(path, root=tmp_path))
    monkeypatch.setattr(config, 'ROOT', tmp_path)
    corridor = config.load_corridors(tmp_path / 'manifest.json')[0]
    axis_catalog = config.load_geometry(corridor)
    now = datetime.now(timezone.utc) - timedelta(minutes=30)
    calls = [dict(station_id=s['station_id'], sequence=s['sequence'], timezone='UTC', kind='stop',
                  chainage_m=None, arrival_utc=now + timedelta(hours=i), departure_utc=now + timedelta(hours=i))
             for i, s in enumerate(stops)]
    journey = Journey(id='j', corridor_id='c', service_date=now.date(), origin_timezone='UTC',
                      train_number='1', category='train', schedule_revision='1', geometry_id=None,
                      geometry_version=None, stops=calls)
    fragments = axis_catalog.fragments_for_journey(journey)
    assert len(fragments) == 2
    assert [fragment.corridor_binding.start_sequence for fragment, _ in fragments] == [0, 2]
    assert estimate_journey(axis_catalog, journey, now + timedelta(minutes=90), now)[1].coordinates is None
    from fastapi.testclient import TestClient
    from rail_tracker.public_api import create_app
    from rail_tracker.public_store import PublicStore
    store = PublicStore(tmp_path / 'snapshot.db')
    store.publish([journey], now)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)
    Clock.current = now
    monkeypatch.setattr(api, 'datetime', Clock)
    client = TestClient(create_app(store, axis_catalog, corridors=[dict(id='c', name='c', station_ids=[], coverage_version='v')], corridor_zones={'c': 'UTC'}))
    bbox = dict(west=-1, south=-1, east=2, north=1)
    for minutes, expected in ((30, 'axis0-forward'), (90, None), (150, 'axis1-forward')):
        Clock.current = now + timedelta(minutes=minutes)
        detail = client.get('/api/v1/public/active-detail/j').json()
        viewport = client.get('/api/v1/public/viewport', params={**bbox, 'at': Clock.current.isoformat()}).json()
        if expected is None:
            assert detail['position']['coordinates'] is None
            assert viewport['markers'] == []
        else:
            assert detail['journey']['corridor_binding']['geometry_id'] == expected
            assert len(viewport['markers']) == 1
            response = client.get(f'/api/v1/public/geometries/{expected}', params={'version': 'v'})
            assert response.status_code == 200 and response.json()['id'] == expected
            assert response.json()['coordinates'] == segments[minutes // 150]['coordinates']
    # One identity belongs to two distinct published corridor scopes. The last
    # serialized legacy corridor must not determine global fragment selection.
    import copy
    cross = config.CorridorCatalog([])
    cross.catalogs = {}
    for i, original_axis in enumerate(axis_catalog.catalogs):
        axis = copy.copy(original_axis)
        axis.policy = {**original_axis.policy, 'corridor_id': f'c{i}'}
        cross.catalogs[f'c{i}'] = axis
    for order in ((0, 1), (1, 0)):
        scoped_store = PublicStore(tmp_path / f'cross{order[0]}.db')
        for sequence, i in enumerate(order):
            scoped_journey = journey.model_copy(update={'corridor_id': f'c{i}'})
            scoped_store.scoped(f'c{i}', str(now.date())).publish([scoped_journey], now + timedelta(microseconds=sequence))
        scoped_client = TestClient(create_app(scoped_store, cross, corridors=[
            dict(id=f'c{i}', name=f'c{i}', station_ids=[], coverage_version='v') for i in range(2)],
            corridor_zones={'c0': 'UTC', 'c1': 'UTC'}))
        for minutes, expected in ((30, 'axis0-forward'), (90, None), (150, 'axis1-forward')):
            Clock.current = now + timedelta(minutes=minutes)
            detail = scoped_client.get('/api/v1/public/active-detail/j').json()
            viewport = scoped_client.get('/api/v1/public/viewport', params={**bbox, 'at': Clock.current.isoformat()}).json()
            assert detail['journey']['id'] == 'j'
            if expected is None:
                assert detail['position']['coordinates'] is None and viewport['markers'] == []
            else:
                assert detail['journey']['corridor_binding']['geometry_id'] == expected
                assert len(viewport['markers']) == 1 and viewport['markers'][0]['journey_id'] == 'j'
        only_first = cross.fragments_for_journey(journey, corridor_ids=['c0'])
        assert len(only_first) == 1 and only_first[0][1].id == 'axis0-forward'
    (tmp_path / 'g0.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='OSM evidence changed'):
        config.load_corridors(tmp_path / 'manifest.json')


def test_fixture_command_runs_all_manifest_jobs(tmp_path):
    import os
    import subprocess
    import sys
    env = {**os.environ, 'PYTHONPATH': 'src'}
    output = subprocess.check_output([sys.executable, 'tools/stage6_pipeline.py', 'run-fixture',
                                      'configs/stage6-fixtures.json', str(tmp_path / 'fixture.db')], env=env)
    result = json.loads(output)
    assert {row['corridor_id'] for row in result} == {'synthetic-spb', 'synthetic-kaluga'}
    assert all(row['source'] == 'fixture' and row['position']['coordinates'] is not None for row in result)
    import sqlite3
    with sqlite3.connect(tmp_path / 'fixture.db') as db:
        before = db.execute('select count(*) from snapshots').fetchone()[0]
        schema = db.execute("select sql from sqlite_master where type='table' order by name").fetchall()
    again = subprocess.check_output([sys.executable, 'tools/stage6_pipeline.py', 'run-fixture',
                                     'configs/stage6-fixtures.json', str(tmp_path / 'fixture.db')], env=env)
    assert json.loads(again) == result
    with sqlite3.connect(tmp_path / 'fixture.db') as db:
        assert db.execute('select count(*) from snapshots').fetchone()[0] == before
        assert db.execute("select sql from sqlite_master where type='table' order by name").fetchall() == schema


def test_fixture_failure_does_not_publish_earlier_job(tmp_path):
    import sqlite3
    from tools.stage6_pipeline import run_fixture
    manifest = json.loads(open('configs/stage6-fixtures.json', encoding='utf-8').read())
    payloads = {job['id']: {day: json.loads(open('configs/' + name, encoding='utf-8').read())
                            for day, name in job['payload_files'].items()} for job in manifest['jobs']}
    del payloads[manifest['jobs'][-1]['id']]
    db_path = tmp_path / 'fixture.db'
    with pytest.raises(KeyError):
        run_fixture('configs/stage6-fixtures.json', db_path, payloads)
    with sqlite3.connect(db_path) as db:
        assert db.execute('select count(*) from snapshot_scopes').fetchone()[0] == 0
        assert db.execute('select count(*) from snapshots').fetchone()[0] == 0


def test_fixture_external_codes_resolve_to_canonical_ids(tmp_path):
    from tools.stage6_pipeline import run_fixture
    from rail_tracker.public_store import PublicStore
    data = json.loads(open('configs/stage6-fixtures.json', encoding='utf-8').read())
    payloads = {job['id']: {day: json.loads(open('configs/' + name, encoding='utf-8').read())
                            for day, name in job['payload_files'].items()} for job in data['jobs']}
    for station in data['stations']:
        station['id'] = 'canonical-' + station['id']
    for path in data['paths']:
        for stop in path['stops']:
            stop['station_id'] = 'canonical-' + stop['station_id']
    for job in data['jobs']:
        job['discovery_nodes'] = ['canonical-' + station for station in job['discovery_nodes']]
    data['checksum'] = digest({k: v for k, v in data.items() if k != 'checksum'})
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(data), encoding='utf-8')
    database = tmp_path / 'fixture.db'
    result = run_fixture(manifest, database, payloads)
    assert all(item['position']['coordinates'] is not None for item in result)
    assert all(stop.station_id.startswith('canonical-') for journey in PublicStore(database).read()['journeys'] for stop in journey.stops)


def test_manifest_registers_corridors_in_api(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from rail_tracker.public_api import create_app
    from rail_tracker.public_store import PublicStore
    monkeypatch.setenv('RAIL_PUBLIC_CONFIG', 'configs/stage6-fixtures.json')
    manifest = json.loads(open('configs/stage6-fixtures.json', encoding='utf-8').read())
    payloads = {job['id']: {day: json.loads(open('configs/' + name, encoding='utf-8').read())
                            for day, name in job['payload_files'].items()} for job in manifest['jobs']}
    from tools.stage6_pipeline import run_fixture
    run_fixture('configs/stage6-fixtures.json', tmp_path / 'db', payloads)
    client = TestClient(create_app(store=PublicStore(tmp_path / 'db')))
    response = client.get('/api/v1/public/corridors')
    assert response.status_code == 200
    assert {row['id'] for row in response.json()['corridors']} == {'synthetic-spb', 'synthetic-kaluga'}
    fixture_catalog = load_catalog('configs/stage6-fixtures.json')
    segment = next(iter(fixture_catalog['segments'].values()))
    assert segment['source'] == 'fixture'
    assert client.get('/api/v1/public/geometries/' + segment['id'], params={'version': segment['version']}).status_code == 404


def test_fixture_ingest_bind_and_estimate(tmp_path):
    from datetime import date, datetime, timedelta, timezone
    from rail_tracker.public_normalize import normalize_thread
    from rail_tracker.public_store import PublicStore
    from rail_tracker.public_segments import bind_stops, estimate_composite
    catalog = load_catalog('configs/stage6-fixtures.json')
    store = PublicStore(tmp_path / 'fixture.sqlite')
    start = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    for corridor in catalog['corridors']:
        definition = catalog['paths'][tuple(corridor['paths'][0])]
        calls = definition['definition']['stops']
        rows = []
        for i, stop in enumerate(calls):
            at = start + timedelta(hours=i)
            rows.append({'station': {'code': stop['station_id']},
                         'arrival': at.isoformat(), 'departure': at.isoformat()})
        raw = {'number': corridor['id'], 'transport_type': 'train', 'uid': corridor['id'],
               'start_date': '2026-01-01', 'stops': rows}
        parsed = normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='UTC', corridor_id=corridor['id'])
        batch = store.identity_batch()
        identifier = batch.resolve(parsed.journey, parsed.uid_alias)
        journey = parsed.journey.model_copy(update={'id': identifier})
        store.scoped(corridor['id'], '2026-01-01').publish([journey], datetime.now(timezone.utc),
            aliases={identifier: [parsed.uid_alias]}, identity_batch=batch)
        saved = store.scoped(corridor['id'], '2026-01-01').read()['journeys'][0]
        timed = [{**binding, 'arrival_utc': stop.arrival_utc, 'departure_utc': stop.departure_utc}
                 for binding, stop in zip(calls, saved.stops)]
        bound = bind_stops(definition, timed)
        position = estimate_composite(definition, bound, start + timedelta(minutes=30))
        assert position['coordinates'] is not None
