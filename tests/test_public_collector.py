from datetime import datetime, timedelta, timezone

import httpx
import pytest

from rail_tracker.public_collector import ProductionLedger, collect
from rail_tracker.public_store import PublicStore
from rail_tracker.quota import QuotaError, QuotaLedger
from rail_tracker.schedule_probe import ProbeClient, ProbeError

NOW = datetime.now(timezone.utc)
GROUPS = [{'station': 'a', 'date': '2026-11-27', 'category': 'suburban', 'event': 'departure'}]


def response(request):
    if 'schedule' in request.url.path:
        return httpx.Response(200, json={'pagination': {'total': 1, 'offset': 0, 'limit': 100}, 'schedule': [{'departure': '2026-11-27 23:50:00', 'arrival': None, 'thread': {'uid': 'u', 'number': '1', 'transport_type': 'suburban'}}]})
    return httpx.Response(200, json={'uid': 'u', 'number': '1', 'transport_type': 'suburban', 'start_date': '2026-11-27', 'stops': [
        {'station': {'code': 'a'}, 'arrival': None, 'departure': '2026-11-27 23:50:00'},
        {'station': {'code': 'b'}, 'arrival': '2026-11-28 00:10:00', 'departure': None}]})


def setup(tmp_path, handler=response, used=0):
    ledger = QuotaLedger(tmp_path / 'quota.sqlite')
    ledger.initialize(NOW - timedelta(hours=1), NOW + timedelta(hours=1), used)
    client = ProbeClient('secret-key', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    return ledger, client, PublicStore(tmp_path / 'public.sqlite')


def run(client, store):
    return collect(client, store, GROUPS, corridor_id='c', timezone_name='Europe/Moscow')


def test_collect_atomic_and_429_restart(tmp_path):
    ledger, client, store = setup(tmp_path)
    revision = run(client, store)
    assert store.read()['coverage'] == 'partial'
    assert len(store.read()['journeys']) == 1
    # Force a refresh without changing the accepted snapshot.
    with store.connect() as db:
        db.execute('DELETE FROM response_cache')
    client.transport = httpx.MockTransport(lambda request: httpx.Response(429, headers={'Retry-After': '600'}))
    with pytest.raises(ProbeError):
        run(client, store)
    assert store.read()['revision'] == revision
    restarted = ProbeClient('secret-key', ProductionLedger(QuotaLedger(tmp_path / 'quota.sqlite')), transport=httpx.MockTransport(response))
    with pytest.raises(QuotaError):
        run(restarted, store)
    assert ledger.snapshot()['used'] == 3


def test_legacy_reserve_never_expands_production_cap(tmp_path):
    ledger, client, store = setup(tmp_path, used=400)
    ledger.approve_reserve(400, 500, 'user-2026-11-27')
    with pytest.raises(QuotaError):
        run(client, store)
    assert ledger.snapshot()['used'] == 400
    assert store.read() is None


def test_cache_reuse_preserves_source_freshness(tmp_path):
    ledger, client, store = setup(tmp_path)
    run(client, store)
    first = store.read()
    client.transport = httpx.MockTransport(lambda request: (_ for _ in ()).throw(AssertionError('unexpected network')))
    run(client, store)
    assert ledger.snapshot()['used'] == 2
    assert store.read()['received_at'] == first['received_at']


def test_network_failure_does_not_publish(tmp_path):
    def unavailable(request):
        raise httpx.ConnectError('offline', request=request)
    ledger, client, store = setup(tmp_path, unavailable)
    with pytest.raises(ProbeError):
        run(client, store)
    assert store.read() is None
    assert store.status()['failure_reason'] == 'source_unavailable'
    assert ledger.snapshot()['used'] == 1


def test_bad_ledger_fails_closed(tmp_path):
    ledger, client, store = setup(tmp_path)
    import sqlite3
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET used=-1')
    with pytest.raises(QuotaError):
        run(client, store)
    assert store.read() is None


def test_collection_never_logs_source_url_or_key(tmp_path, caplog):
    ledger, client, store = setup(tmp_path)
    with caplog.at_level('INFO'):
        run(client, store)
    assert 'secret-key' not in caplog.text
    assert 'api.rasp' not in caplog.text


def test_invalid_response_is_not_cached(tmp_path):
    ledger, client, store = setup(tmp_path, lambda request: httpx.Response(200, json={'wrong': 1}))
    with pytest.raises(ProbeError):
        run(client, store)
    client.transport = httpx.MockTransport(response)
    run(client, store)
    assert store.read() is not None


def test_validated_page_survives_exhausted_batch_and_resumes(tmp_path):
    ledger, client, store = setup(tmp_path)
    revision = store.publish([], NOW)
    import sqlite3
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET batch_limit=1')
    with pytest.raises(QuotaError):
        run(client, store)
    assert store.read()['revision'] == revision
    assert ledger.snapshot()['used'] == 1
    ledger.approve_next_batch(1, 1)
    run(client, store)
    assert ledger.snapshot()['used'] == 2
    assert len(store.read()['journeys']) == 1


def test_cached_only_collection_at_quota_ceiling(tmp_path):
    ledger, client, store = setup(tmp_path)
    run(client, store)
    import sqlite3
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET used=400')
    client.transport = httpx.MockTransport(lambda request: pytest.fail('unexpected network'))
    run(client, store)
    assert ledger.snapshot()['used'] == 400


def test_budget_keeps_unresolved_observations(tmp_path):
    import hashlib
    import json
    calls = []
    def handler(request):
        calls.append(request.url.path)
        if 'schedule' in request.url.path:
            return httpx.Response(200, json={'pagination': {'total': 2, 'offset': 0, 'limit': 100}, 'schedule': [{'departure': '2026-11-27 23:50:00', 'thread': {'uid': u, 'number': u, 'transport_type': 'suburban'}} for u in ('u', 'v')]})
        uid = request.url.params['uid']
        body = response(request).json()
        body.update(uid=uid, number=uid)
        return httpx.Response(200, json=body)
    ledger, client, store = setup(tmp_path, handler, used=398)
    revision = store.publish([], NOW)
    run(client, store)
    assert ledger.snapshot()['used'] == 400
    assert len(calls) == 2 and 'thread' in calls[-1]
    snapshot = store.read()
    assert snapshot['revision'] != revision
    assert len(snapshot['journeys']) == 1
    assert len(snapshot['observations']) == 2
    assert sum(o.linked_journey_id is None for o in snapshot['observations']) == 1


def test_wrong_thread_event_remains_unlinked(tmp_path):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            body = result.json()
            body['schedule'][0]['departure'] = '2026-11-27 23:51:00'
            return httpx.Response(200, json=body)
        return result
    _, client, store = setup(tmp_path, handler)
    run(client, store)
    assert store.read()['journeys'] == []
    assert store.read()['observations'][0].missing_reason == 'unresolved_match'


def test_duplicate_station_sequence_cannot_link(tmp_path):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            return result
        body = result.json()
        body['stops'].insert(1, body['stops'][0].copy())
        return httpx.Response(200, json=body)
    _, client, store = setup(tmp_path, handler)
    run(client, store)
    assert store.read()['journeys'] == []
    assert store.read()['observations'][0].linked_journey_id is None


def test_invalid_thread_preserves_schedule_observation(tmp_path):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            return result
        body = result.json()
        body['stops'][1]['arrival'] = '2026-11-27 23:00:00'
        return httpx.Response(200, json=body)
    _, client, store = setup(tmp_path, handler)
    run(client, store)
    assert store.read()['journeys'] == []
    assert store.read()['rejected_threads_count'] == 1
    assert store.read()['observations'][0].missing_reason == 'unresolved_match'


def test_selection_is_capped_at_100(tmp_path):
    calls = []
    def handler(request):
        if 'schedule' in request.url.path:
            offset = int(request.url.params['offset'])
            rows = [{'departure': '2026-11-27 23:50:00', 'thread': {'uid': str(i), 'number': str(i), 'transport_type': 'suburban'}} for i in range(offset, min(offset + 100, 101))]
            return httpx.Response(200, json={'pagination': {'total': 101, 'offset': offset, 'limit': 100}, 'schedule': rows})
        uid = request.url.params['uid']
        calls.append(uid)
        body = response(request).json()
        body.update(uid=uid, number=uid)
        return httpx.Response(200, json=body)
    ledger, client, store = setup(tmp_path, handler)
    import sqlite3
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET batch_limit=400')
    run(client, store)
    assert len(calls) == 100
    run(client, store)
    assert len(calls) == 100
    assert len(store.read()['observations']) == 101
    assert sum(o.linked_journey_id is None for o in store.read()['observations']) == 1


@pytest.mark.parametrize('unsafe_first', [False, True])
def test_equivalent_thread_with_unsafe_raw_vetoes_geometry(tmp_path, unsafe_first):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            return result
        body = result.json()
        if (request.url.params['date'] == '2026-11-27') == unsafe_first:
            body['truncated'] = True
        return httpx.Response(200, json=body)
    _, client, store = setup(tmp_path, handler)
    groups = GROUPS + [{**GROUPS[0], 'date': '2026-11-28'}]
    class Catalog:
        def bind_journey(self, journey):
            pytest.fail('unsafe equivalent response must veto binding')
    collect(client, store, groups, corridor_id='c', timezone_name='Europe/Moscow', geometry_catalog=Catalog())
    assert len(store.read()['journeys']) == 1
    assert all(o.linked_journey_id for o in store.read()['observations'])


def test_competing_multiple_sequence_vetoes_otherwise_unique_link(tmp_path):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            return result
        body = result.json()
        if request.url.params['date'] == '2026-11-28':
            body['stops'].insert(1, body['stops'][0].copy())
        return httpx.Response(200, json=body)
    _, client, store = setup(tmp_path, handler)
    groups = GROUPS + [{**GROUPS[0], 'date': '2026-11-28'}]
    collect(client, store, groups, corridor_id='c', timezone_name='Europe/Moscow')
    snapshot = store.read()
    assert len(snapshot['journeys']) == 1
    assert all(o.linked_journey_id is None for o in snapshot['observations'])


def test_conflicted_identity_cannot_be_linked(tmp_path):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            return result
        body = result.json()
        if request.url.params['date'] == '2026-11-28':
            body['stops'][1]['arrival'] = '2026-11-28 00:11:00'
        return httpx.Response(200, json=body)
    _, client, store = setup(tmp_path, handler)
    collect(client, store, GROUPS + [{**GROUPS[0], 'date': '2026-11-28'}], corridor_id='c', timezone_name='Europe/Moscow')
    snapshot = store.read()
    assert snapshot['journeys'] == []
    assert all(o.linked_journey_id is None for o in snapshot['observations'])


@pytest.mark.parametrize('changed_first', [False, True])
def test_nonmatching_conflicting_response_blocks_identity(tmp_path, changed_first):
    def handler(request):
        result = response(request)
        if 'schedule' in request.url.path:
            return result
        body = result.json()
        if (request.url.params['date'] == '2026-11-27') == changed_first:
            body['stops'][0]['departure'] = '2026-11-27 23:51:00'
        return httpx.Response(200, json=body)
    _, client, store = setup(tmp_path, handler)
    collect(client, store, GROUPS + [{**GROUPS[0], 'date': '2026-11-28'}], corridor_id='c', timezone_name='Europe/Moscow')
    snapshot = store.read()
    assert snapshot['journeys'] == []
    assert all(o.linked_journey_id is None for o in snapshot['observations'])


def test_thread_404_is_negative_cached_and_observation_published(tmp_path):
    def handler(request):
        if 'thread' in request.url.path:
            return httpx.Response(404)
        return response(request)
    ledger, client, store = setup(tmp_path, handler)
    run(client, store)
    assert ledger.snapshot()['used'] == 2
    assert store.read()['observations'][0].missing_reason == 'unresolved_match'
    assert store.read()['rejected_threads_count'] == 1
    assert store.status()['failure_reason'] is None
    run(client, store)
    assert ledger.snapshot()['used'] == 2
    assert store.read()['rejected_threads_count'] == 1


@pytest.mark.parametrize('status,endpoint', [(404, 'schedule'), (403, 'thread'), (500, 'thread'), (429, 'thread')])
def test_other_source_errors_remain_fatal(tmp_path, status, endpoint):
    def handler(request):
        return httpx.Response(status) if endpoint in request.url.path else response(request)
    _, client, store = setup(tmp_path, handler)
    with pytest.raises(ProbeError):
        run(client, store)
    assert store.read() is None


def test_station_publication_then_partial_threads_resume(tmp_path):
    calls = []
    def handler(request):
        calls.append(request.url.path)
        if 'thread' in request.url.path:
            return httpx.Response(429, headers={'Retry-After': '600'})
        return response(request)
    ledger, client, store = setup(tmp_path, handler)
    diagnostics = {}
    collect(client, store, GROUPS, corridor_id='c', timezone_name='Europe/Moscow', thread_limit=100, station_only=True, diagnostics=diagnostics)
    assert len(store.read()['observations']) == 1
    assert diagnostics['pending_threads'] == 1
    collect(client, store, GROUPS, corridor_id='c', timezone_name='Europe/Moscow', allow_partial_threads=True, diagnostics=diagnostics)
    assert diagnostics == {'pending_threads': 1, 'stop_reason': 'rate_limited'}
    assert len(store.read()['observations']) == 1
    assert sum('schedule' in path for path in calls) == 1


def test_expired_thread_preserved_without_quota(tmp_path):
    ledger, client, store = setup(tmp_path)
    run(client, store)
    prior = store.read()
    import sqlite3
    with store.connect() as db:
        db.execute("DELETE FROM response_cache WHERE payload LIKE '%stops%'")
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET used=400')
    diagnostics = {}
    collect(client, store, GROUPS, corridor_id='c', timezone_name='Europe/Moscow', allow_partial_threads=True, diagnostics=diagnostics)
    assert store.read()['journeys'] == prior['journeys']
    assert store.read()['observations'][0].linked_journey_id == prior['observations'][0].linked_journey_id
    assert diagnostics['pending_threads'] == 1


def test_zero_limit_disables_pending(tmp_path):
    _, client, store = setup(tmp_path)
    diagnostics = {}
    collect(client, store, GROUPS, corridor_id='c', timezone_name='Europe/Moscow', thread_limit=0, station_only=True, diagnostics=diagnostics)
    assert diagnostics['pending_threads'] == 0


@pytest.mark.parametrize('thread_limit', [0, 100])
def test_reordered_observations_preserve_strong_identity_without_quota(tmp_path, thread_limit):
    import json
    import sqlite3
    ledger, client, store = setup(tmp_path)
    db_store = store
    store = store.scoped('c', '2026-11-27')
    run(client, store)
    before = store.read()
    with db_store.connect() as db:
        rows = db.execute('SELECT cache_key, payload FROM response_cache').fetchall()
        for key, payload in rows:
            value = json.loads(payload)
            if isinstance(value, dict) and 'schedule' in value:
                original = value['schedule'][0]
                other = {'departure': '2026-11-27 22:00:00', 'arrival': None,
                         'thread': {'uid': 'other', 'number': '2', 'transport_type': 'suburban'}}
                value['schedule'] = [other, original]
                value['pagination']['total'] = 2
                db.execute('UPDATE response_cache SET payload=? WHERE cache_key=?', (json.dumps(value), key))
            elif isinstance(value, dict) and 'stops' in value:
                db.execute('DELETE FROM response_cache WHERE cache_key=?', (key,))
            elif isinstance(value, list):
                db.execute('DELETE FROM response_cache WHERE cache_key=?', (key,))
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET used=400')
    collect(client, store, GROUPS, corridor_id='c', timezone_name='Europe/Moscow', thread_limit=thread_limit, allow_partial_threads=True)
    after = store.read()
    assert after['journeys'] == before['journeys']
    assert next(o for o in after['observations'] if o.train_number == '1').linked_journey_id == before['journeys'][0].id
    assert after['journey_received_at'] == before['journey_received_at']


def test_thread_fetch_above_400_and_lowered_limit(tmp_path):
    from rail_tracker.quota import RollingQuotaLedger
    old = QuotaLedger(tmp_path / 'old.sqlite')
    old.initialize(NOW - timedelta(hours=1), NOW + timedelta(hours=1), 400)
    ledger = RollingQuotaLedger(tmp_path / 'rolling.sqlite')
    ledger.initialize_from_legacy(old.path, NOW)
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return response(request)
    client = ProbeClient('test', ProductionLedger(ledger, request_limit=600), transport=httpx.MockTransport(handler))
    store = PublicStore(tmp_path / 'public.sqlite')
    run(client, store)
    assert len(calls) == 2 and 'thread' in calls[-1]
    assert ledger.snapshot(max_ceiling=600)['used'] == 402
    client.ledger = ProductionLedger(ledger, request_limit=200)
    with store.connect() as db:
        db.execute('DELETE FROM response_cache')
    with pytest.raises(QuotaError):
        run(client, store)

def test_unchanged_cached_cycle_does_not_publish(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    day = now.date().isoformat()
    def handler(request):
        if 'schedule' in request.url.path:
            return httpx.Response(200, json={'pagination': {'total': 1, 'offset': 0, 'limit': 100}, 'schedule': [{'departure': now.isoformat(), 'thread': {'uid': 'u', 'number': '1', 'transport_type': 'suburban'}}]})
        return httpx.Response(200, json={'uid': 'u', 'number': '1', 'transport_type': 'suburban', 'start_date': day, 'stops': [{'station': {'code': 'a'}, 'arrival': None, 'departure': now.isoformat()}, {'station': {'code': 'b'}, 'arrival': (now + timedelta(minutes=20)).isoformat(), 'departure': None}]})
    _, client, store = setup(tmp_path, handler)
    store = store.scoped('c', day)
    group = [dict(station='a', date=day, category='suburban', event='departure')]
    first = collect(client, store, group, corridor_id='c', timezone_name='UTC', now=now)
    monkeypatch.setattr(store, 'publish', lambda *a, **k: pytest.fail('unchanged snapshot published'))
    assert collect(client, store, group, corridor_id='c', timezone_name='UTC', now=now + timedelta(minutes=5)) == first


def test_zero_limit_does_not_scan_thread_cache(tmp_path, monkeypatch):
    _, client, store = setup(tmp_path)
    original = store.cache_get
    def guarded(key, *args):
        import hashlib, json
        params = {'uid': 'u', 'date': '2026-11-27', 'format': 'json'}
        for endpoint in ('thread', 'thread-not-found-v1'):
            assert key != hashlib.sha256(json.dumps([endpoint, params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return original(key, *args)
    monkeypatch.setattr(store, 'cache_get', guarded)
    collect(client, store, GROUPS, corridor_id='c', timezone_name='UTC', now=NOW, thread_limit=0)

def test_rolling_window_fair_budget_and_restart(tmp_path):
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    day = now.date().isoformat()
    requested = []
    def handler(request):
        params = request.url.params
        if 'schedule' in request.url.path:
            category = params['transport_types']
            rows = [{'departure': (now + timedelta(hours=hour)).isoformat(), 'thread': {'uid': uid, 'number': uid, 'transport_type': category}} for uid, hour in ((category + '0', 0), (category + '8', 8))]
            return httpx.Response(200, json={'pagination': {'total': len(rows), 'offset': 0, 'limit': 100}, 'schedule': rows})
        uid = params['uid']
        requested.append(uid)
        category = 'suburban' if uid.startswith('suburban') else 'train'
        event = now + timedelta(hours=int(uid[-1]))
        return httpx.Response(200, json={'uid': uid, 'number': uid, 'transport_type': category, 'start_date': day, 'stops': [{'station': {'code': 'a'}, 'arrival': None, 'departure': event.isoformat()}, {'station': {'code': 'b'}, 'arrival': (event + timedelta(minutes=20)).isoformat(), 'departure': None}]})
    ledger, client, store = setup(tmp_path, handler)
    scoped = store.scoped('c', day)
    groups = [dict(station='a', date=day, category=c, event='departure') for c in ('train', 'suburban')]
    def cycle(at):
        return collect(client, scoped, groups, corridor_id='c', timezone_name='UTC', now=at, thread_limit=2, active_window=7200)
    cycle(now)
    assert set(requested) == {'train0', 'suburban0'}
    initial = {j.id for j in scoped.read()['journeys']}
    cycle(now + timedelta(hours=7))
    assert set(requested) == {'train0', 'suburban0', 'train8', 'suburban8'}
    assert initial < {j.id for j in scoped.read()['journeys']}
    client = ProbeClient('secret-key', ProductionLedger(QuotaLedger(ledger.path)), transport=httpx.MockTransport(handler))
    cycle(now + timedelta(hours=7, minutes=5))
    assert len(requested) == 4
