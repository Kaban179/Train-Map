import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rail_tracker.quota import QuotaLedger, RollingQuotaLedger

SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'refresh_public.py'

def test_status_policy_and_cli_validation(tmp_path):
    now = datetime.now(timezone.utc)
    old = QuotaLedger(tmp_path / 'old')
    old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 400)
    ledger = RollingQuotaLedger(tmp_path / 'ledger')
    ledger.initialize_from_legacy(old.path, now)
    ledger.block_until(now + timedelta(minutes=5))
    state = tmp_path / 'state'
    with sqlite3.connect(state) as db:
        db.execute('CREATE TABLE slices (corridor TEXT, day TEXT, attempted TEXT, succeeded INTEGER)')
    base = [sys.executable, str(SCRIPT), '--status', '--ledger', str(ledger.path), '--state', str(state)]
    def invoke(*args):
        return subprocess.run(base + list(args), capture_output=True, text=True)
    default = json.loads(invoke().stdout)['quota']
    expanded = json.loads(invoke('--request-limit=600').stdout)['quota']
    unlimited = json.loads(invoke('--provider-limits-only').stdout)['quota']
    assert default['remaining'] == 0 and expanded['remaining'] == 200 and unlimited['remaining'] is None
    assert default['blocked'] and expanded['blocked'] and unlimited['blocked']
    assert invoke('--request-limit=0').returncode != 0
    assert invoke('--request-limit=600', '--provider-limits-only').returncode != 0


def test_sleep_stops_at_midnight_even_when_cycle_crosses_it():
    import importlib.util
    spec = importlib.util.spec_from_file_location('refresh_public', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    corridor = [{'timezone': 'Europe/Moscow'}]
    start = datetime(2026, 12, 1, 20, 59, tzinfo=timezone.utc)
    assert module.sleep_seconds(corridor, start, 300) == 60
    assert module.sleep_seconds(corridor, start, 300, finished=start + timedelta(minutes=2)) == 0


def test_loop_flags_only_first_cycle_and_default_restart(tmp_path, monkeypatch):
    import importlib.util
    import pytest
    import rail_tracker.public_scheduler as scheduler
    spec = importlib.util.spec_from_file_location('refresh_public_loop', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ledger = tmp_path / 'ledger'
    ledger.touch()
    seen = []
    class StopLoop(BaseException):
        pass
    def run(state, client, store, corridors, catalog, **kwargs):
        seen.append((client.ledger.request_limit, client.ledger.provider_limits_only, kwargs))
        if len(seen) == 2:
            raise StopLoop()
        return []
    monkeypatch.setattr(scheduler, 'run_once', run)
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    monkeypatch.setenv('YANDEX_API_KEY', 'test')
    args = ['refresh_public.py', '--execute', '--loop', '--refresh-now', '--request-limit=600', '--ledger', str(ledger), '--store', str(tmp_path / 'store'), '--state', str(tmp_path / 'state')]
    monkeypatch.setattr(sys, 'argv', args)
    with pytest.raises(StopLoop):
        module.main()
    assert seen == [(600, False, {'refresh_now': True, 'clear_quota_wait': True}), (600, False, {'refresh_now': False, 'clear_quota_wait': False})]
    seen.clear()
    monkeypatch.setattr(sys, 'argv', [a for a in args if a != '--request-limit=600'])
    with pytest.raises(StopLoop):
        module.main()
    assert seen[0][0] == 400 and seen[0][2]['clear_quota_wait']
