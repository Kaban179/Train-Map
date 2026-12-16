from datetime import datetime, timedelta, timezone

import httpx

from rail_tracker.public_collector import ProductionLedger
from rail_tracker.public_scheduler import run_once
from rail_tracker.public_store import PublicStore
from rail_tracker.quota import QuotaLedger
from rail_tracker.quota import QuotaError
import pytest
from rail_tracker.schedule_probe import ProbeClient


def test_fair_page_checkpoints_survive_restart_and_publish_atomically(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    corridors = [dict(id=key, timezone='UTC', preload_hour=23, thread_limit=0) for key in ('a', 'b')]
    def groups(corridor, day):
        return [dict(station=corridor['id'] + suffix, date=day.isoformat(), category='train', event='departure') for suffix in ('1', '2')]
    monkeypatch.setattr('rail_tracker.public_scheduler.groups_for_date', groups)
    calls = []
    def handler(request):
        calls.append(request.url.params['station'])
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(days=1), 0)
    guard = ProductionLedger(ledger, request_limit=2)
    client = ProbeClient('secret', guard, transport=httpx.MockTransport(handler))
    path = tmp_path / 'public'
    state = tmp_path / 'state'
    store = PublicStore(path)
    run_once(state, client, store, corridors, lambda _: None, now=now)
    assert calls == ['a1', 'b1']
    assert store.scoped('a', now.date()).read() is None
    assert store.scoped('b', now.date()).read() is None
    assert ledger.snapshot()['used'] == 2
    guard.request_limit = 4
    run_once(state, client, PublicStore(path), corridors, lambda _: None, now=now, clear_quota_wait=True)
    assert calls == ['a1', 'b1', 'a2', 'b2']
    assert ledger.snapshot()['used'] == 4
    assert PublicStore(path).scoped('a', now.date()).read() is not None
    assert PublicStore(path).scoped('b', now.date()).read() is not None


def test_shared_source_page_fetched_once_for_two_slices(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    corridors = [dict(id=key, timezone='UTC', preload_hour=23, thread_limit=0) for key in ('a', 'b')]
    monkeypatch.setattr('rail_tracker.public_scheduler.groups_for_date', lambda corridor, day: [
        dict(station='shared', date=day.isoformat(), category='train', event='departure')])
    calls = []
    def handler(request):
        calls.append(request.url.params['station'])
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(days=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger, request_limit=1), transport=httpx.MockTransport(handler))
    store = PublicStore(tmp_path / 'public')
    run_once(tmp_path / 'state', client, store, corridors, lambda _: None, now=now)
    assert calls == ['shared']
    assert ledger.snapshot()['used'] == 1
    assert all(store.scoped(corridor['id'], now.date()).read() is not None for corridor in corridors)


def test_one_remaining_request_rotates_after_restart(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    corridors = [dict(id=key, timezone='UTC', preload_hour=23, thread_limit=0) for key in ('a', 'b')]
    monkeypatch.setattr('rail_tracker.public_scheduler.groups_for_date', lambda corridor, day: [
        dict(station=corridor['id'] + suffix, date=day.isoformat(), category='train', event='departure') for suffix in ('1', '2')])
    calls = []
    def handler(request):
        calls.append(request.url.params['station'])
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(days=1), 0)
    guard = ProductionLedger(ledger, request_limit=1)
    client = ProbeClient('secret', guard, transport=httpx.MockTransport(handler))
    for limit in range(1, 5):
        guard.request_limit = limit
        run_once(tmp_path / 'state', client, PublicStore(tmp_path / 'public'), corridors, lambda _: None, now=now, clear_quota_wait=True)
    assert calls == ['a1', 'b1', 'a2', 'b2']
    assert ledger.snapshot()['used'] == 4
def test_job_budget_is_durable_and_atomic_with_global_ledger(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path / 'quota'
    ledger = QuotaLedger(path)
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    ledger.reserve(job=('job:day:version', 1))
    with pytest.raises(QuotaError, match='job budget'):
        QuotaLedger(path).reserve(job=('job:day:version', 1))
    assert ledger.snapshot()['used'] == 1
    ledger.reserve(job=('other:day:version', 1))
    assert ledger.snapshot()['used'] == 2
    with pytest.raises(QuotaError):
        ledger.reserve(max_ceiling=2, job=('third:day:version', 1))
    ledger.reserve(max_ceiling=3, job=('third:day:version', 1))
    assert ledger.snapshot()['used'] == 3


def test_manifest_jobs_share_requests_and_publish_one_complete_slice(tmp_path):
    now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    day = now.date().isoformat()
    jobs = [dict(id='one', source='yandex', dates=[day], discovery_nodes=['shared', 'first'], budget=2),
            dict(id='two', source='yandex', dates=[day], discovery_nodes=['shared', 'second'], budget=1)]
    corridor = dict(id='a', timezone='UTC', preload_hour=23, thread_limit=0, categories=['train'],
                    stations=['shared', 'first', 'second'], terminals=[], anchors=[], jobs=jobs, coverage_version='v1')
    calls = []
    def handler(request):
        calls.append(request.url.params['station'])
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(days=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    store = PublicStore(tmp_path / 'public')
    run_once(tmp_path / 'state', client, store, [corridor], lambda _: None, now=now)
    assert sorted(calls) == ['first', 'second', 'shared']
    assert ledger.snapshot()['used'] == 3
    assert store.scoped('a', day).read() is not None
    run_once(tmp_path / 'state', client, PublicStore(tmp_path / 'public'), [corridor], lambda _: None, now=now)
    assert len(calls) == 3


def test_manifest_budget_exhaustion_survives_restart_and_keeps_slice_unpublished(tmp_path):
    now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
    day = now.date().isoformat()
    job = dict(id='one', source='yandex', dates=[day], discovery_nodes=['first', 'second'], budget=1)
    corridor = dict(id='a', timezone='UTC', preload_hour=23, thread_limit=0, categories=['train'],
                    stations=['first', 'second'], terminals=[], anchors=[], jobs=[job], coverage_version='v1')
    calls = []
    def handler(request):
        calls.append(request.url.params['station'])
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(hours=1), now + timedelta(days=1), 0)
    client = ProbeClient('secret', ProductionLedger(ledger), transport=httpx.MockTransport(handler))
    state, path = tmp_path / 'state', tmp_path / 'public'
    run_once(state, client, PublicStore(path), [corridor], lambda _: None, now=now)
    run_once(state, client, PublicStore(path), [corridor], lambda _: None, now=now, clear_quota_wait=True)
    assert len(calls) == 1 and ledger.snapshot()['used'] == 1
    assert PublicStore(path).scoped('a', day).read() is None


def test_preload_budget_exhaustion_preserves_snapshot_after_midnight(tmp_path):
    now = datetime.now(timezone.utc).replace(hour=23, minute=0, second=0, microsecond=0)
    job = dict(id='one', source='yandex', date_mode='rolling', discovery_nodes=['first', 'second'], budget=2)
    corridor = dict(id='a', timezone='UTC', preload_hour=18, thread_limit=0, categories=['train'],
                    stations=['first', 'second'], terminals=[], anchors=[], jobs=[job], coverage_version='v1')
    calls = []
    def handler(request):
        calls.append((request.url.params['station'], request.url.params['date']))
        return httpx.Response(200, json={'pagination': {'total': 0, 'offset': 0, 'limit': 100}, 'schedule': []})
    ledger = QuotaLedger(tmp_path / 'quota')
    ledger.initialize(now - timedelta(days=1), now + timedelta(days=2), 0)
    transport = httpx.MockTransport(handler)
    state, path = tmp_path / 'state', tmp_path / 'public'
    client = ProbeClient('test', ProductionLedger(ledger), transport=transport)
    run_once(state, client, PublicStore(path), [corridor], lambda _: None, now=now)
    day = now.date() + timedelta(days=1)
    before = PublicStore(path).scoped('a', day).read()
    assert before is not None
    count = len(calls)
    client = ProbeClient('test', ProductionLedger(QuotaLedger(ledger.path)), transport=transport)
    result = run_once(state, client, PublicStore(path), [corridor], lambda _: None, now=now.replace(hour=0) + timedelta(days=1))
    assert any(item['day'] == str(day) and item['reason'] == 'quota' for item in result)
    assert len(calls) == count
    after = PublicStore(path).scoped('a', day).read()
    assert after['revision'] == before['revision'] and after['received_at'] == before['received_at']


def test_rolling_job_reservations_are_atomic_across_writers(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime.now(timezone.utc)
    legacy = QuotaLedger(tmp_path / 'legacy')
    legacy.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    path = tmp_path / 'rolling'
    RollingQuotaLedger(path).initialize_from_legacy(tmp_path / 'legacy', now=now)
    def reserve(_):
        try:
            RollingQuotaLedger(path).reserve(job=('one', 1))
            return True
        except QuotaError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, range(2)))
    assert sorted(results) == [False, True]
    assert RollingQuotaLedger(path).snapshot()['used'] == 1


def test_manifest_scheduler_plans_all_declared_dates():
    from datetime import date
    from rail_tracker.public_scheduler import due_dates
    corridor = dict(timezone='UTC', jobs=[dict(source='yandex', dates=['2026-01-01', '2026-01-07'])])
    assert due_dates(corridor, datetime(2026, 1, 4, tzinfo=timezone.utc), set()) == [date(2026, 1, 1), date(2026, 1, 7)]
