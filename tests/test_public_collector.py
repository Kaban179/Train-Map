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
        return httpx.Response(200, json={'pagination': {'total': 1, 'offset': 0, 'limit': 100}, 'schedule': [{'thread': {'uid': 'u'}}]})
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
