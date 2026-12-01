import hashlib
import json
from datetime import date, datetime, timezone

import pytest
from rail_tracker.public_normalize import normalize_thread
from rail_tracker.public_store import PublicStore, plan_geometry_rebind

RAW = {'uid': 'u', 'number': '1', 'transport_type': 'suburban', 'start_date': '2026-12-01', 'stops': [
    {'station': {'code': 'a'}, 'arrival': None, 'departure': '2026-12-01T10:00:00+00:00'},
    {'station': {'code': 'b'}, 'arrival': '2026-12-01T10:10:00+00:00', 'departure': None},
    {'station': {'code': 'c'}, 'arrival': '2026-12-01T10:20:00+00:00', 'departure': None}]}

class Catalog:
    def __init__(self, partial): self.partial = partial
    def bind_journey(self, j):
        data = j.model_dump(mode='json')
        if self.partial:
            data['corridor_binding'] = dict(geometry_id='g', geometry_version='1', start_sequence=0, end_sequence=1, chainages_m=[0, 100])
        else:
            data.update(geometry_id='g', geometry_version='1')
            for i, stop in enumerate(data['stops']): stop['chainage_m'] = i * 100
        return type(j).model_validate(data)

def prepare(tmp_path, raw=RAW, alias='u'):
    path = tmp_path / 'store.sqlite'
    store = PublicStore(path)
    j = normalize_thread(RAW, service_date=date(2026, 12, 1), origin_timezone='UTC', corridor_id='c').journey
    store.scoped('c', '2026-12-01').publish([j], datetime(2026, 12, 1, tzinfo=timezone.utc), aliases={j.id: [alias]})
    if raw is not None:
        params = {'uid': 'u', 'date': '2026-12-01', 'format': 'json'}
        key = hashlib.sha256(json.dumps(['thread', params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        store.cache_put(key, datetime(2026, 12, 1, tzinfo=timezone.utc), raw)
    return path, store, j

@pytest.mark.parametrize('partial', [False, True])
def test_safe_geometry_only_and_readonly(tmp_path, partial):
    path, store, j = prepare(tmp_path)
    before = path.read_bytes()
    snapshot = store.scoped('c', '2026-12-01').read()
    plan = plan_geometry_rebind(path, {'c': Catalog(partial)})
    assert path.read_bytes() == before
    assert store.scoped('c', '2026-12-01').read() == snapshot
    assert len(plan['changes']) == 1
    result = json.loads(plan['changes'][0]['payload'])
    changed = result['journeys'][0]
    assert (changed.get('corridor_binding') is not None) == partial
    assert changed['id'] == j.id and changed['schedule_revision'] == j.schedule_revision
    assert result['aliases'] == snapshot['aliases'] and result['cancelled'] == snapshot['cancelled']

@pytest.mark.parametrize('raw,alias', [(None, 'u'), (dict(RAW, cancelled=True), 'u'), (RAW, 'other')])
def test_missing_or_unsafe_proof_no_promotion(tmp_path, raw, alias):
    path, _, _ = prepare(tmp_path, raw, alias)
    plan = plan_geometry_rebind(path, {'c': Catalog(False)})
    assert not plan['changes']
    assert plan['reasons']['no_proof'] == 1

def test_apply_preserves_metadata_and_is_idempotent(tmp_path):
    import sqlite3
    from rail_tracker.public_store import apply_geometry_rebind
    path, store, j = prepare(tmp_path)
    scope = store.scoped('c', '2026-12-01')
    scope.record_failure(datetime(2026, 12, 1, 1, tzinfo=timezone.utc))
    with sqlite3.connect(path) as db:
        metadata = {table: db.execute('SELECT * FROM ' + table).fetchall() for table in ('source_state', 'public_scope_state', 'response_cache')}
    before = scope.read()
    plan = plan_geometry_rebind(path, {'c': Catalog(True)})
    assert apply_geometry_rebind(path, plan) == 1
    after = scope.read()
    assert after['received_at'] == before['received_at']
    assert after['journey_received_at'] == before['journey_received_at']
    assert after['aliases'] == before['aliases'] and after['cancelled'] == before['cancelled'] and after['observations'] == before['observations']
    assert after['journeys'][0].corridor_binding is not None
    with sqlite3.connect(path) as db:
        assert metadata == {table: db.execute('SELECT * FROM ' + table).fetchall() for table in metadata}
    assert apply_geometry_rebind(path, plan_geometry_rebind(path, {'c': Catalog(True)})) == 0
    with pytest.raises(ValueError, match='pointer changed'):
        apply_geometry_rebind(path, plan)


def test_invalid_last_change_is_atomic(tmp_path):
    import copy
    from rail_tracker.public_store import apply_geometry_rebind
    path, store, j = prepare(tmp_path)
    store.scoped('c', '2026-12-02').publish([j], datetime(2026, 12, 1, tzinfo=timezone.utc), aliases={j.id: ['u']})
    plan = plan_geometry_rebind(path, {'c': Catalog(False)})
    assert len(plan['changes']) == 2
    before = [store.scoped('c', day).read()['revision'] for day in ('2026-12-01', '2026-12-02')]
    broken = copy.deepcopy(plan)
    broken['changes'][-1]['revision'] = 'bad'
    with pytest.raises(ValueError, match='revision'):
        apply_geometry_rebind(path, broken)
    assert [store.scoped('c', day).read()['revision'] for day in ('2026-12-01', '2026-12-02')] == before


def test_backup_validates_paths_and_contents(tmp_path):
    import sqlite3
    from rail_tracker.public_store import consistent_backup
    path, _, _ = prepare(tmp_path)
    backup = tmp_path / 'backup.sqlite'
    with pytest.raises(ValueError): consistent_backup(path, path)
    consistent_backup(path, backup)
    with sqlite3.connect(backup) as db:
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert db.execute('SELECT count(*) FROM snapshot_scopes').fetchone() == (1,)
    with pytest.raises(FileExistsError): consistent_backup(path, backup)

def test_cli_dry_run_and_execute_requires_backup(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    path, store, _ = prepare(tmp_path)
    root = Path(__file__).resolve().parents[1]
    script = root / 'tools' / 'rebind_public_geometry.py'
    config = root / 'configs' / 'corridors.json'
    env = {key: value for key, value in os.environ.items() if key.upper() not in ('PYTHONPATH', 'PYTHONHOME')}
    args = [sys.executable, str(script), '--store', str(path), '--config', str(config)]
    before = path.read_bytes()
    dry = subprocess.run(args, cwd=root, env=env, capture_output=True, text=True)
    assert dry.returncode == 0, dry.stderr
    assert json.loads(dry.stdout)['mode'] == 'dry-run'
    assert path.read_bytes() == before
    denied = subprocess.run(args + ['--execute'], cwd=root, env=env, capture_output=True, text=True)
    assert denied.returncode != 0 and '--execute requires --backup' in denied.stderr
    assert path.read_bytes() == before

@pytest.mark.parametrize('aliases', [['u', 'v'], ['v', 'u']])
@pytest.mark.parametrize('missing', [False, True])
def test_all_accepted_aliases_must_be_safe(tmp_path, aliases, missing):
    path, store, j = prepare(tmp_path)
    store.scoped('c', '2026-12-01').publish([j], datetime(2026, 12, 1, tzinfo=timezone.utc), aliases={j.id: aliases})
    if not missing:
        raw = dict(RAW, uid='v', is_diverted=True)
        params = {'uid': 'v', 'date': '2026-12-01', 'format': 'json'}
        key = hashlib.sha256(json.dumps(['thread', params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        store.cache_put(key, datetime(2026, 12, 1, tzinfo=timezone.utc), raw)
    assert plan_geometry_rebind(path, {'c': Catalog(False)})['changes'] == []

@pytest.mark.parametrize('second', ['unsafe', 'safe', 'missing'])
def test_overnight_query_dates_require_safe_raw_for_each(tmp_path, second):
    path, store, j = prepare(tmp_path)
    received = datetime(2026, 12, 1, tzinfo=timezone.utc)
    observations = [dict(id=str(n), corridor_id='c', source='yandex', train_number='1', category='suburban',
                         station_id='a', arrival_utc=None, departure_utc=datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
                         query_date=day, query_event='departure', received_at=received,
                         linked_journey_id=j.id, missing_reason=None)
                    for n, day in enumerate(('2026-12-01', '2026-12-02'))]
    store.scoped('c', '2026-12-01').publish([j], received, aliases={j.id: ['u']}, observations=observations)
    if second != 'missing':
        params = {'uid': 'u', 'date': '2026-12-02', 'format': 'json'}
        key = hashlib.sha256(json.dumps(['thread', params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        raw = dict(RAW, is_diverted=True) if second == 'unsafe' else RAW
        store.cache_put(key, received, raw)
    plan = plan_geometry_rebind(path, {'c': Catalog(False)})
    assert len(plan['changes']) == (1 if second == 'safe' else 0)

@pytest.mark.parametrize('unsafe', [True, False])
def test_unlinked_observation_date_still_checks_cached_raw(tmp_path, unsafe):
    path, store, j = prepare(tmp_path)
    received = datetime(2026, 12, 1, tzinfo=timezone.utc)
    obs = dict(id='unlinked', corridor_id='c', source='yandex', train_number='1', category='suburban',
               station_id='a', arrival_utc=None, departure_utc=datetime(2026, 12, 2, 10, tzinfo=timezone.utc),
               query_date='2026-12-02', query_event='departure', received_at=received,
               linked_journey_id=None, missing_reason='unresolved_match')
    store.scoped('c', '2026-12-01').publish([j], received, aliases={j.id: ['u']}, observations=[obs])
    params = {'uid': 'u', 'date': '2026-12-02', 'format': 'json'}
    key = hashlib.sha256(json.dumps(['thread', params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    store.cache_put(key, received, dict(RAW, is_diverted=True) if unsafe else RAW)
    assert len(plan_geometry_rebind(path, {'c': Catalog(False)})['changes']) == (0 if unsafe else 1)
