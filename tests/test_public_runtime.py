from datetime import date, datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace

import pytest

from rail_tracker.public_groups import plan_groups
from rail_tracker.public_runtime import refresh_once
from rail_tracker.quota import QuotaLedger
from rail_tracker.public_collector import ProductionLedger


def test_plan_dates_and_scope():
    groups = plan_groups(date(2026, 12, 31))
    assert len(groups) == len({tuple(sorted(g.items())) for g in groups}) == 78
    assert sum(g['date'] == '2026-12-31' and g['event'] == 'departure' for g in groups) == 54
    assert sum(g['date'] == '2026-12-31' and g['event'] == 'arrival' for g in groups) == 12
    assert {g['date'] for g in groups} == {'2026-12-30', '2026-12-31', '2027-01-01'}


def test_restart_and_local_midnight(tmp_path, monkeypatch):
    ledger = QuotaLedger(tmp_path / 'quota')
    now = datetime(2026, 12, 31, 20, 59, tzinfo=timezone.utc)
    ledger.initialize(now - timedelta(days=1), now + timedelta(days=1), 0)
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET batch_limit=400')
    client = SimpleNamespace(ledger=ProductionLedger(ledger))
    calls = []
    monkeypatch.setattr('rail_tracker.public_runtime.collect', lambda *a, **kw: calls.append(a[2]) or 'revision')
    args = dict(corridor_id='x', timezone_name='Europe/Moscow', geometry_catalog=object())
    assert refresh_once(tmp_path / 'state', client, None, now=now, **args)['status'] == 'published'
    assert refresh_once(tmp_path / 'state', client, None, now=now + timedelta(seconds=1), **args)['status'] == 'not_due'
    assert refresh_once(tmp_path / 'state', client, None, now=now + timedelta(minutes=2), **args)['status'] == 'published'
    assert len(calls) == 2


def test_cached_collection_allowed_with_exhausted_budget(tmp_path, monkeypatch):
    ledger = QuotaLedger(tmp_path / 'quota')
    now = datetime.now(timezone.utc)
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 400)
    client = SimpleNamespace(ledger=ProductionLedger(ledger))
    monkeypatch.setattr('rail_tracker.public_runtime.collect', lambda *a, **kw: 'cached')
    result = refresh_once(tmp_path / 'state', client, None, corridor_id='x', timezone_name='Europe/Moscow', geometry_catalog=None, now=now)
    assert result['status'] == 'published'
    assert ledger.snapshot()['used'] == 400


def test_failure_throttles_after_restart(tmp_path, monkeypatch):
    ledger = QuotaLedger(tmp_path / 'quota')
    now = datetime.now(timezone.utc)
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=2), 0)
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET batch_limit=400')
    client = SimpleNamespace(ledger=ProductionLedger(ledger))
    def fail(*args, **kwargs):
        raise RuntimeError('source failed')
    monkeypatch.setattr('rail_tracker.public_runtime.collect', fail)
    args = dict(corridor_id='x', timezone_name='Europe/Moscow', geometry_catalog=None)
    with pytest.raises(RuntimeError):
        refresh_once(tmp_path / 'state', client, None, now=now, **args)
    assert refresh_once(tmp_path / 'state', client, None, now=now + timedelta(minutes=5), **args)['status'] == 'not_due'


def test_parallel_refresh_is_rejected(tmp_path, monkeypatch):
    ledger = QuotaLedger(tmp_path / 'quota')
    now = datetime.now(timezone.utc)
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE quota SET batch_limit=400')
    client = SimpleNamespace(ledger=ProductionLedger(ledger))
    state = tmp_path / 'state'
    args = dict(corridor_id='x', timezone_name='Europe/Moscow', geometry_catalog=None, now=now)
    def collect_while_locked(*unused, **kwargs):
        with pytest.raises(sqlite3.OperationalError):
            refresh_once(state, client, None, **args)
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_runtime.collect', collect_while_locked)
    assert refresh_once(state, client, None, **args)['status'] == 'published'


def test_interval_is_separate_from_cache_age(tmp_path, monkeypatch):
    ledger = QuotaLedger(tmp_path / 'quota')
    now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    client = SimpleNamespace(ledger=ProductionLedger(ledger))
    calls = []
    monkeypatch.setattr('rail_tracker.public_runtime.collect', lambda *a, **kw: calls.append(kw['now']) or 'revision')
    args = dict(corridor_id='x', timezone_name='UTC', geometry_catalog=None)
    state = tmp_path / 'state'
    assert refresh_once(state, client, None, now=now, **args)['status'] == 'published'
    assert refresh_once(state, client, None, now=now + timedelta(seconds=299), **args)['status'] == 'not_due'
    assert refresh_once(state, client, None, now=now + timedelta(seconds=300), **args)['status'] == 'published'
    assert len(calls) == 2
