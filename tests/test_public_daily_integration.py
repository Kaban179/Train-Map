from datetime import datetime, timedelta, timezone

import httpx

from rail_tracker.public_collector import ProductionLedger
from rail_tracker.public_scheduler import run_once
from rail_tracker.public_store import PublicStore
from rail_tracker.quota import QuotaLedger, RollingQuotaLedger
from rail_tracker.schedule_probe import ProbeClient


def setup(tmp_path, used=0):
    now = datetime.now(timezone.utc)
    legacy = QuotaLedger(tmp_path / 'legacy.sqlite')
    legacy.initialize(now - timedelta(days=1), now + timedelta(days=2), used)
    ledger = RollingQuotaLedger(tmp_path / 'rolling.sqlite')
    ledger.initialize_from_legacy(legacy.path, now)
    store = PublicStore(tmp_path / 'public.sqlite')
    calls = []
    def handler(request):
        calls.append(str(request.url.path))
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    client = ProbeClient('test', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    corridor = dict(id='c', timezone='UTC', preload_hour=0, stations=['a'], terminals=[], anchors=['a'], categories=['suburban'], thread_limit=100)
    return now, ledger, store, client, corridor, calls


def test_preloaded_day_is_refreshed_at_midnight(tmp_path):
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    today = now.replace(hour=12, minute=0, second=0, microsecond=0)
    result = run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=today)
    assert [r['stage'] for r in result] == ['stations', 'stations', 'threads', 'threads']
    assert all(r['status'] == 'published' for r in result)
    count = len(calls)
    result = run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=today.replace(hour=0) + timedelta(days=1))
    assert any(r['day'] == (today.date() + timedelta(days=1)).isoformat() and r['stage'] == 'stations' for r in result)
    assert len(calls) > count
    count = len(calls)
    run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=today.replace(hour=0) + timedelta(days=1, minutes=5))
    assert len(calls) == count


def test_two_corridors_share_cache_without_erasing_scopes(tmp_path):
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    other = dict(corridor, id='d')
    result = run_once(tmp_path / 'state', client, store, [corridor, other], lambda c: None, now=now)
    assert all(r['status'] == 'published' for r in result)
    day = now.date().isoformat()
    assert store.scoped('c', day).read() is not None
    assert store.scoped('d', day).read() is not None
    assert len(calls) == 4


def test_failed_request_restart_reuses_successful_pages(tmp_path):
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    now = now.replace(hour=12, minute=0, second=0, microsecond=0)
    original = client.transport
    def fail_second(request):
        if len(calls) == 1:
            calls.append('failed')
            raise httpx.ConnectError('offline', request=request)
        return original.handler(request)
    client.transport = httpx.MockTransport(fail_second)
    result = run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=now)
    assert result[0]['status'] == 'failed'
    client.transport = original
    result = run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=now + timedelta(hours=2))
    assert all(r['status'] == 'published' for r in result)
    assert len(calls) == 5


def test_exhausted_budget_never_sends_request(tmp_path):
    now, ledger, store, client, corridor, calls = setup(tmp_path, used=400)
    result = run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=now)
    assert result[0]['status'] == 'failed'
    assert calls == []


def test_budget_expires_after_wall_and_monotonic_day(tmp_path, monkeypatch):
    import rail_tracker.quota as quota
    now, ledger, store, client, corridor, calls = setup(tmp_path, used=400)
    clock = [now + timedelta(days=1, seconds=1)]
    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0] if tz else clock[0].replace(tzinfo=None)
    with __import__('sqlite3').connect(ledger.path) as db:
        mono = db.execute('SELECT monotonic FROM rolling_meta').fetchone()[0]
    monkeypatch.setattr(quota, 'datetime', FakeDatetime)
    from types import SimpleNamespace
    monkeypatch.setattr(quota, 'time', SimpleNamespace(monotonic=lambda: mono + 86401))
    result = run_once(tmp_path / 'state', client, store, [corridor], lambda c: None, now=clock[0])
    assert all(r['status'] == 'published' for r in result)
    assert calls



def overnight_handler(day, calls):
    following = (day + timedelta(days=1)).isoformat()
    day = day.isoformat()
    def handler(request):
        calls.append((request.url.path, dict(request.url.params)))
        if 'schedule' in request.url.path:
            rows = []
            if request.url.params['date'] == day:
                rows = [{'departure': f'{day} 23:50:00', 'arrival': None,
                         'thread': {'uid': 'u', 'number': '1', 'transport_type': 'suburban'}}]
            return httpx.Response(200, json={'pagination': {'total': len(rows), 'offset': 0, 'limit': 100}, 'schedule': rows})
        return httpx.Response(200, json={'uid': 'u', 'number': '1', 'transport_type': 'suburban', 'start_date': day, 'stops': [
            {'station': {'code': 'a'}, 'arrival': None, 'departure': f'{day} 23:50:00'},
            {'station': {'code': 'b'}, 'arrival': f'{following} 00:10:00', 'departure': None}]})
    return handler


def test_overnight_journey_remains_after_midnight(tmp_path):
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    noon = now.replace(hour=23, minute=0, second=0, microsecond=0)
    client.transport = httpx.MockTransport(overnight_handler(noon.date(), calls))
    state = tmp_path / 'state'
    results = run_once(state, client, store, [corridor], lambda c: None, now=noon)
    assert all(r['status'] == 'published' for r in results)
    first = store.read()['journeys']
    assert len(first) == 1
    assert first[0].stops[-1].arrival_utc.date() == noon.date() + timedelta(days=1)
    midnight = noon.replace(hour=0) + timedelta(days=1, minutes=1)
    results = run_once(state, client, store, [corridor], lambda c: None, now=midnight)
    assert all(r['status'] == 'published' for r in results)
    assert first[0].id in {j.id for j in store.read()['journeys']}


def test_old_thread_cache_does_not_age_fresh_schedule(tmp_path):
    from rail_tracker.public_collector import collect
    from rail_tracker.public_core import estimate_schedule
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    day = now.date()
    client.transport = httpx.MockTransport(overnight_handler(day, calls))
    group = [dict(station='a', date=day.isoformat(), category='suburban', event='departure')]
    scoped = store.scoped('c', day.isoformat())
    collect(client, scoped, group, corridor_id='c', timezone_name='UTC', now=now)
    calls.clear()
    fresh = now + timedelta(hours=30)
    collect(client, scoped, group, corridor_id='c', timezone_name='UTC', now=fresh)
    assert sum('thread' in path for path, _ in calls) == 0
    assert sum('schedule' in path for path, _ in calls) == 1
    snapshot = store.read()
    journey = snapshot['journeys'][0]
    received = snapshot['journey_received_at'][journey.id]
    assert received == fresh
    position = estimate_schedule(journey, None, fresh, received, stale=(fresh - received > timedelta(hours=24)))
    assert not position.stale and position.missing_reason != 'stale'


def test_legacy_multiple_query_days_keep_original_age_after_gap(tmp_path):
    from rail_tracker.public_collector import collect
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    day = now.date()
    client.transport = httpx.MockTransport(overnight_handler(day, calls))
    group = [dict(station='a', date=day.isoformat(), category='suburban', event='departure')]
    collect(client, store, group, corridor_id='c', timezone_name='UTC', now=now)
    legacy = store.read()
    original = legacy['observations'][0]
    second = original.model_copy(update={'id': 'second', 'query_date': day + timedelta(days=1)})
    store.publish(legacy['journeys'], now, observations=[original, second])
    store.import_legacy('c', day + timedelta(days=3), 'UTC')
    for query_day in (day, day + timedelta(days=1)):
        scope = store.scoped('c', query_day.isoformat()).read()
        assert scope['received_at'] == now
        assert {o.query_date for o in scope['observations']} == {query_day}
        assert len(scope['journeys']) == 1
    assert all(s['checked_at'] == now for s in store.read()['scopes'])


def test_rate_limit_is_durable_and_status_is_safe(tmp_path):
    import sqlite3
    now, ledger, store, client, corridor, calls = setup(tmp_path)
    def limited(request):
        calls.append('limited')
        return httpx.Response(429, headers={'Retry-After': '3600'})
    client.transport = httpx.MockTransport(limited)
    state = tmp_path / 'state'
    result = run_once(state, client, store, [corridor], lambda c: None, now=now)
    assert result[0]['reason'] == 'rate_limited'
    with sqlite3.connect(state) as db:
        stage, reason, retry = db.execute('SELECT stage, reason, next_attempt FROM slice_progress LIMIT 1').fetchone()
    assert (stage, reason) == ('stations', 'rate_limited')
    assert datetime.fromisoformat(retry) > now
    count = len(calls)
    run_once(state, client, store, [corridor], lambda c: None, now=now + timedelta(minutes=5))
    assert len(calls) == count


def test_cli_status_reports_durable_safe_progress(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    now, ledger, store, client, corridor, calls = setup(tmp_path, used=400)
    state = tmp_path / 'state'
    run_once(state, client, store, [corridor], lambda c: None, now=now)
    script = Path(__file__).resolve().parents[1] / 'tools' / 'refresh_public.py'
    result = subprocess.run([sys.executable, str(script), '--status', '--ledger', ledger.path, '--state', str(state)], capture_output=True, text=True, check=True)
    status = json.loads(result.stdout)
    assert status['progress'][0]['stage'] == 'stations'
    assert status['progress'][0]['reason'] == 'quota'
    assert status['progress'][0]['next_attempt']
    assert 'test' not in result.stdout


def test_429_at_cap_recomputes_wait_without_bypassing_provider(tmp_path, monkeypatch):
    import sqlite3
    now, ledger, store, client, corridor, calls = setup(tmp_path, used=399)
    corridor['preload_hour'] = 23
    client.transport = httpx.MockTransport(lambda request: calls.append('429') or httpx.Response(429, headers={'Retry-After': '600'}))
    def fetch(client, scoped, groups, **kwargs):
        client.request('schedule', {})
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', fetch)
    state = tmp_path / 'state'
    result = run_once(state, client, store, [corridor], lambda c: None, now=now)
    assert result[0]['reason'] == 'rate_limited'
    with sqlite3.connect(state) as db:
        old_deadline = datetime.fromisoformat(db.execute('SELECT next_attempt FROM slice_progress').fetchone()[0])
    client.ledger = ProductionLedger(ledger, request_limit=600)
    deadline = datetime.fromisoformat(client.ledger.snapshot()['next_available_at'])
    assert deadline < old_deadline
    before = len(calls)
    run_once(state, client, store, [corridor], lambda c: None, now=now + timedelta(seconds=1), clear_quota_wait=True)
    assert len(calls) == before
    with sqlite3.connect(state) as db:
        assert abs((datetime.fromisoformat(db.execute('SELECT next_attempt FROM slice_progress').fetchone()[0]) - deadline).total_seconds()) < 2


def test_midnight_reselects_changed_or_new_threads(tmp_path):
    for first_uid in ('A', None):
        case = tmp_path / (first_uid or 'empty')
        case.mkdir()
        now, ledger, store, client, corridor, calls = setup(case)
        start = now.replace(hour=12, minute=0, second=0, microsecond=0)
        phase = [first_uid]
        requested = []
        def handler(request):
            params = request.url.params
            if 'schedule' in request.url.path:
                day = params['date']
                rows = [] if phase[0] is None else [{'departure': day + (' 12:00:00' if phase[0] == 'A' else ' 00:00:00'), 'thread': {'uid': phase[0], 'number': phase[0], 'transport_type': 'suburban'}}]
                return httpx.Response(200, json={'pagination': {'total': len(rows), 'offset': 0, 'limit': 100}, 'schedule': rows})
            uid, day = params['uid'], params['date']
            requested.append((uid, day))
            return httpx.Response(200, json={'uid': uid, 'number': uid, 'transport_type': 'suburban', 'start_date': day, 'stops': [
                {'station': {'code': 'a'}, 'arrival': None, 'departure': day + (' 12:00:00' if phase[0] == 'A' else ' 00:00:00')},
                {'station': {'code': 'b'}, 'arrival': day + (' 12:30:00' if phase[0] == 'A' else ' 00:30:00'), 'departure': None}]})
        client.transport = httpx.MockTransport(handler)
        state = case / 'state'
        before = run_once(state, client, store, [corridor], lambda c: None, now=start)
        assert all(r['status'] == 'published' for r in before)
        phase[0] = 'B'
        midnight = start.replace(hour=0) + timedelta(days=1)
        result = run_once(state, client, store, [corridor], lambda c: None, now=midnight)
        assert all(r['status'] == 'published' for r in result)
        day = midnight.date().isoformat()
        assert ('B', day) in requested
        snapshot = store.scoped('c', day).read()
        assert snapshot is not None and any(j.train_number == 'B' for j in snapshot['journeys'])
        count = len(requested)
        run_once(state, client, store, [corridor], lambda c: None, now=midnight + timedelta(minutes=5))
        assert len(requested) == count

def test_scheduler_revisits_complete_window_without_refetching_stations(tmp_path):
    import sqlite3
    now, ledger, store, client, corridor, _ = setup(tmp_path)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day = midnight.date().isoformat()
    corridor = dict(corridor, preload_hour=23, categories=['train', 'suburban'], thread_limit=2)
    calls = []
    def handler(request):
        params = request.url.params
        if 'schedule' in request.url.path:
            calls.append(('schedule', params['date'], params['transport_types']))
            rows = []
            if params['date'] == day:
                category = params['transport_types']
                times = (0, 7, 9) if category == 'suburban' else (7,)
                rows = [{'departure': (midnight + timedelta(hours=hour, minutes=20 if hour == 9 else 0)).isoformat(),
                         'thread': {'uid': f'{category}{hour}', 'number': f'{category}{hour}', 'transport_type': category}}
                        for hour in times]
            return httpx.Response(200, json={'pagination': {'total': len(rows), 'offset': 0, 'limit': 100}, 'schedule': rows})
        uid = params['uid']
        calls.append(('thread', uid, params['date']))
        category = 'suburban' if uid.startswith('suburban') else 'train'
        event = midnight + timedelta(hours=int(uid[-1]), minutes=20 if uid.endswith('9') else 0)
        return httpx.Response(200, json={'uid': uid, 'number': uid, 'transport_type': category, 'start_date': day,
            'stops': [{'station': {'code': 'a'}, 'arrival': None, 'departure': event.isoformat()},
                      {'station': {'code': 'b'}, 'arrival': (event + timedelta(minutes=20)).isoformat(), 'departure': None}]})
    client.transport = httpx.MockTransport(handler)
    state = tmp_path / 'state'
    first = run_once(state, client, store, [corridor], lambda c: None, now=midnight)
    assert all(r['status'] == 'published' for r in first)
    scoped = store.scoped('c', day)
    initial = scoped.read()
    assert len(initial['journeys']) == 1
    initial_id = initial['journeys'][0].id
    initial_receipt = initial['journey_received_at'][initial_id]
    assert [c[1] for c in calls if c[0] == 'thread'] == ['suburban0']
    with sqlite3.connect(state) as db:
        assert db.execute('SELECT stage FROM slice_progress WHERE corridor=? AND day=?', ('c', day)).fetchone() == ('complete',)
    before_empty = len(calls)
    run_once(state, client, store, [corridor], lambda c: None, now=midnight + timedelta(minutes=5))
    assert len(calls) == before_empty
    schedule_count = sum(c[0] == 'schedule' for c in calls)
    morning = midnight + timedelta(hours=7)
    result = run_once(state, client, store, [corridor], lambda c: None, now=morning)
    assert any(r['stage'] == 'threads' and r['status'] == 'published' for r in result)
    assert sum(c[0] == 'schedule' for c in calls) == schedule_count
    assert {c[1] for c in calls if c[0] == 'thread'} == {'suburban0', 'suburban7', 'train7'}
    assert all(c[2] == day for c in calls if c[0] == 'thread')
    with sqlite3.connect(state) as db:
        stage, reason, next_attempt = db.execute('SELECT stage, reason, next_attempt FROM slice_progress WHERE corridor=? AND day=?', ('c', day)).fetchone()
    assert stage == 'complete' and reason is None
    assert datetime.fromisoformat(next_attempt) == morning + timedelta(minutes=5)
    current = scoped.read()
    assert initial_id in {j.id for j in current['journeys']}
    assert current['journey_received_at'][initial_id] == initial_receipt
    count = len(calls)
    run_once(state, client, store, [corridor], lambda c: None, now=morning + timedelta(minutes=5))
    assert len(calls) == count
    client = ProbeClient('test', ProductionLedger(RollingQuotaLedger(ledger.path)), transport=httpx.MockTransport(handler))
    run_once(state, client, store, [corridor], lambda c: None, now=morning + timedelta(minutes=10))
    assert len(calls) == count

    run_once(state, client, store, [corridor], lambda c: None, now=morning + timedelta(minutes=25))
    assert 'suburban9' in {c[1] for c in calls if c[0] == 'thread'}

def test_scheduler_cycle_limit_retries_in_five_minutes(tmp_path):
    import sqlite3
    now, _, store, client, corridor, _ = setup(tmp_path)
    now = now.replace(hour=12, minute=0, second=0, microsecond=0)
    day = now.date().isoformat()
    corridor = dict(corridor, preload_hour=23, thread_limit=2)
    requested = []
    def handler(request):
        params = request.url.params
        if 'schedule' in request.url.path:
            rows = [] if params['date'] != day else [dict(departure=now.isoformat(), thread=dict(uid=uid, number=uid, transport_type='suburban')) for uid in ('u1', 'u2', 'u3')]
            return httpx.Response(200, json={'pagination': {'total': len(rows), 'offset': 0, 'limit': 100}, 'schedule': rows})
        uid = params['uid']
        requested.append(uid)
        return httpx.Response(200, json={'uid': uid, 'number': uid, 'transport_type': 'suburban', 'start_date': day,
            'stops': [{'station': {'code': 'a'}, 'arrival': None, 'departure': now.isoformat()},
                      {'station': {'code': 'b'}, 'arrival': (now + timedelta(minutes=10)).isoformat(), 'departure': None}]})
    client.transport = httpx.MockTransport(handler)
    state = tmp_path / 'state'
    run_once(state, client, store, [corridor], lambda c: None, now=now)
    assert len(requested) == 2
    scoped = store.scoped('c', day)
    first = {j.id for j in scoped.read()['journeys']}
    assert len(first) == 2
    with sqlite3.connect(state) as db:
        row = db.execute('SELECT stage, reason, next_attempt FROM slice_progress WHERE corridor=? AND day=?', ('c', day)).fetchone()
    assert row == ('threads', 'cycle_limit', (now + timedelta(minutes=5)).isoformat())
    run_once(state, client, store, [corridor], lambda c: None, now=now + timedelta(minutes=4))
    assert len(requested) == 2
    run_once(state, client, store, [corridor], lambda c: None, now=now + timedelta(minutes=5))
    assert len(requested) == 3 and len(set(requested)) == 3
    assert first < {j.id for j in scoped.read()['journeys']}
