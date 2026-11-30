from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from rail_tracker.quota import QuotaError, QuotaLedger


def test_restart_concurrency_and_first_batch(tmp_path):
    path = tmp_path / "quota.sqlite"
    now = datetime.now(timezone.utc)
    ledger = QuotaLedger(path)
    with pytest.raises(QuotaError):
        ledger.reserve(now)
    ledger.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 360)

    def reserve(_):
        try:
            QuotaLedger(path).reserve(now)
            return True
        except QuotaError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(80))) == 40
    with pytest.raises(QuotaError):
        QuotaLedger(path).reserve(now)


def test_retry_after_and_expiry(tmp_path):
    ledger = QuotaLedger(tmp_path / "quota.sqlite")
    now = datetime.now(timezone.utc)
    ledger.initialize(now - timedelta(minutes=1), now + timedelta(hours=1), 0)
    ledger.block_until(now + timedelta(minutes=2))
    with pytest.raises(QuotaError):
        QuotaLedger(ledger.path).reserve(now)
    assert ledger.reserve(now + timedelta(minutes=3)) == 1
    with pytest.raises(QuotaError):
        ledger.reserve(now + timedelta(hours=2))


def test_first_batch_and_explicit_next_batch(tmp_path):
    path = tmp_path / "q.sqlite"
    now = datetime.now(timezone.utc)
    book = QuotaLedger(path)
    book.initialize(now - timedelta(minutes=1), now + timedelta(hours=1), 0)
    for _ in range(50):
        book.reserve(now)
    restarted = QuotaLedger(path)
    with pytest.raises(QuotaError):
        restarted.reserve(now)
    with pytest.raises(QuotaError):
        restarted.approve_next_batch(49, 10, now)
    restarted.approve_next_batch(50, 10, now)
    assert restarted.reserve(now) == 51
    with pytest.raises(QuotaError):
        restarted.initialize(now - timedelta(minutes=1), now + timedelta(hours=1), 0)


def test_explicit_reserve_ceiling_is_durable_and_bounded(tmp_path):
    path = tmp_path / 'q.sqlite'
    now = datetime.now(timezone.utc)
    book = QuotaLedger(path)
    book.initialize(now - timedelta(minutes=1), now + timedelta(hours=1), 390)
    for _ in range(10):
        book.reserve(now)
    with pytest.raises(QuotaError):
        book.reserve(now)
    with pytest.raises(QuotaError):
        book.approve_reserve(399, 500, 'user-2026-11-27', now)
    with pytest.raises(QuotaError):
        book.approve_reserve(400, 500, 'other', now)
    book.approve_reserve(400, 500, 'user-2026-11-27', now)
    restarted = QuotaLedger(path)
    assert restarted.snapshot()['approved_ceiling'] == 500
    assert restarted.snapshot()['used'] == 400
    # Initial batch is still incomplete and cannot be bypassed by approval.
    with pytest.raises(QuotaError):
        restarted.approve_next_batch(400, 100, now)
    for _ in range(40):
        restarted.reserve(now)
    restarted.approve_next_batch(440, 60, now)
    def reserve(_):
        try:
            QuotaLedger(path).reserve(now)
            return True
        except QuotaError:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(80))) == 60
    assert QuotaLedger(path).snapshot()['used'] == 500
    with pytest.raises(QuotaError):
        restarted.reserve(now)
    with pytest.raises(QuotaError):
        restarted.approve_reserve(500, 500, 'user-2026-11-27', now)


def test_rolling_migration_and_expiry(tmp_path, monkeypatch):
    import rail_tracker.quota as quota_module
    ticks = [0.0]
    monkeypatch.setattr(quota_module.time, "monotonic", lambda: ticks[0])
    from datetime import datetime, timedelta, timezone
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    old = QuotaLedger(tmp_path / 'old.db')
    old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 240)
    ledger = RollingQuotaLedger(tmp_path / 'new.db')
    ledger.initialize_from_legacy(tmp_path / 'old.db', now)
    assert ledger.snapshot(now)['used'] == 240
    assert ledger.reserve(now) == 241
    ticks[0] += 86400
    assert ledger.reserve(now + timedelta(hours=24)) == 1
    with pytest.raises(QuotaError):
        ledger.reserve(now)
    assert old.snapshot()['used'] == 240


def test_rolling_concurrent_limit(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    old = QuotaLedger(tmp_path / 'old.db')
    old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    ledger = RollingQuotaLedger(tmp_path / 'new.db')
    ledger.initialize_from_legacy(tmp_path / 'old.db', now)
    now += timedelta(hours=24)
    def attempt(_):
        try:
            ledger.reserve(now, max_ceiling=20)
            return True
        except QuotaError:
            return False
    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(attempt, range(50))) == 20
    assert ledger.snapshot(now)['used'] == 20


def test_rolling_legacy_boundaries_and_integrity(tmp_path, monkeypatch):
    import rail_tracker.quota as quota_module
    ticks = [0.0]
    monkeypatch.setattr(quota_module.time, "monotonic", lambda: ticks[0])
    import hashlib
    import sqlite3
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime.now(timezone.utc)
    for used in (240, 400, 500):
        source = tmp_path / f'{used}.db'
        old = QuotaLedger(source)
        old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), used)
        ticks[0] = 0
        before = hashlib.sha256(source.read_bytes()).digest()
        rolling = RollingQuotaLedger(tmp_path / f'rolling{used}.db')
        rolling.initialize_from_legacy(source, now)
        assert hashlib.sha256(source.read_bytes()).digest() != before
        with pytest.raises(QuotaError):
            rolling.initialize_from_legacy(source, now)
        assert rolling.snapshot(now)['remaining'] == max(0, 400-used)
        if used >= 400:
            ticks[0] = 86399
            with pytest.raises(QuotaError):
                rolling.reserve(now + timedelta(hours=24, microseconds=-1))
            ticks[0] = 86400
            assert rolling.reserve(now + timedelta(hours=24)) == 1
    expired = tmp_path / 'expired.db'
    QuotaLedger(expired).initialize(now - timedelta(days=2), now - timedelta(days=1), 240)
    with pytest.raises(QuotaError):
        RollingQuotaLedger(tmp_path / 'fail.db').initialize_from_legacy(expired, now)
    corrupt = tmp_path / 'corrupt.db'
    with sqlite3.connect(corrupt) as db:
        db.execute('CREATE TABLE rolling_meta(id INTEGER, last_time TEXT, blocked_until TEXT)')
    with pytest.raises(QuotaError):
        RollingQuotaLedger(corrupt).reserve(now)


def test_rolling_multiprocess(tmp_path):
    import subprocess, sys, os
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime.now(timezone.utc)
    source, dest = tmp_path / 'old.db', tmp_path / 'new.db'
    QuotaLedger(source).initialize(now - timedelta(hours=1), now + timedelta(hours=1), 390)
    RollingQuotaLedger(dest).initialize_from_legacy(source, now)
    code = "from rail_tracker.quota import RollingQuotaLedger,QuotaError; import sys\ntry:\n RollingQuotaLedger(sys.argv[1]).reserve(); print('ok')\nexcept QuotaError: print('denied')"
    processes = [subprocess.Popen([sys.executable, '-c', code, str(dest)], stdout=subprocess.PIPE, env=os.environ.copy()) for _ in range(20)]
    results = [p.communicate(timeout=30)[0].strip() for p in processes]
    assert results.count(b'ok') == 10
    assert RollingQuotaLedger(dest).snapshot()['used'] == 400


@pytest.mark.parametrize('status', [401, 403, 429])
def test_probe_client_records_attempt_and_block(tmp_path, status):
    import httpx
    from rail_tracker.quota import RollingQuotaLedger
    from rail_tracker.schedule_probe import ProbeClient, ProbeError
    now = datetime.now(timezone.utc)
    source, dest = tmp_path / 'old.db', tmp_path / 'new.db'
    QuotaLedger(source).initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    ledger = RollingQuotaLedger(dest)
    ledger.initialize_from_legacy(source, now)
    client = ProbeClient('test', ledger, httpx.MockTransport(lambda request: httpx.Response(status, headers={'Retry-After': '3600'})))
    with pytest.raises(ProbeError):
        client.request('schedule', {})
    state = RollingQuotaLedger(dest).snapshot()
    assert state['used'] == 1 and state['blocked']
    with pytest.raises(QuotaError):
        client.request('schedule', {})
    if status in (401, 403):
        assert state['next_available_at'].startswith('9999-')


def test_probe_retries_each_reserve(tmp_path):
    import httpx
    from rail_tracker.quota import RollingQuotaLedger
    from rail_tracker.schedule_probe import ProbeClient, ProbeError
    now = datetime.now(timezone.utc)
    source, dest = tmp_path / 'old.db', tmp_path / 'new.db'
    QuotaLedger(source).initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    ledger = RollingQuotaLedger(dest)
    ledger.initialize_from_legacy(source, now)
    client = ProbeClient('test', ledger, httpx.MockTransport(lambda request: httpx.Response(500)))
    for _ in range(3):
        with pytest.raises(ProbeError):
            client.request('schedule', {})
    assert ledger.snapshot()['used'] == 3


def test_migration_fence_forward_jump_and_corruption(tmp_path, monkeypatch):
    import sqlite3
    import rail_tracker.quota as qm
    ticks = [0.0]
    monkeypatch.setattr(qm.time, 'monotonic', lambda: ticks[0])
    now = datetime.now(timezone.utc)
    source, dest = tmp_path / 'old.db', tmp_path / 'new.db'
    old = QuotaLedger(source)
    old.initialize(now-timedelta(hours=1), now+timedelta(hours=1), 400)
    book = qm.RollingQuotaLedger(dest)
    book.initialize_from_legacy(source, now)
    with pytest.raises(QuotaError):
        old.reserve(now)
    with pytest.raises(QuotaError):
        qm.RollingQuotaLedger(tmp_path / 'second.db').initialize_from_legacy(source, now)
    with pytest.raises(QuotaError):
        book.reserve(now+timedelta(days=1))
    with sqlite3.connect(dest) as db:
        db.execute("INSERT INTO rolling_attempt VALUES ('')")
    with pytest.raises(QuotaError):
        book.snapshot(now)


def test_reboot_monotonic_and_corrupt_clock(tmp_path, monkeypatch):
    import sqlite3
    import rail_tracker.quota as qm
    ticks = [100000.0]
    monkeypatch.setattr(qm.time, 'monotonic', lambda: ticks[0])
    now = datetime.now(timezone.utc)
    source, dest = tmp_path / 'source.db', tmp_path / 'dest.db'
    QuotaLedger(source).initialize(now-timedelta(hours=1), now+timedelta(hours=1), 400)
    book = qm.RollingQuotaLedger(dest)
    book.initialize_from_legacy(source, now)
    ticks[0] = 1.0
    assert book.snapshot(now + timedelta(days=1))['used'] == 400
    ticks[0] += 86400
    assert book.snapshot(now + timedelta(days=2))['used'] == 0
    with sqlite3.connect(dest) as db:
        db.execute("UPDATE rolling_meta SET monotonic=?", (float('inf'),))
    with pytest.raises(QuotaError):
        book.snapshot(now + timedelta(days=2))


def test_migration_races_old_reservation_and_second_destination(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime.now(timezone.utc)
    source = tmp_path / 'old.db'
    QuotaLedger(source).initialize(now-timedelta(hours=1), now+timedelta(hours=1), 240)
    def migrate(n):
        try:
            RollingQuotaLedger(tmp_path / f'new{n}.db').initialize_from_legacy(source, now)
            return n
        except QuotaError:
            return None
    def reserve():
        try:
            QuotaLedger(source).reserve(now)
            return True
        except QuotaError:
            return False
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(migrate, 1), pool.submit(migrate, 2), pool.submit(reserve)]
        first, second, reserved = [f.result() for f in futures]
    winners = [n for n in (first, second) if n is not None]
    assert len(winners) == 1
    assert RollingQuotaLedger(tmp_path / f'new{winners[0]}.db').snapshot(now)['used'] == 240 + reserved
    with pytest.raises(QuotaError):
        QuotaLedger(source).reserve(now)

def test_rolling_rejects_noncanonical_attempt_before_expiry(tmp_path):
    from datetime import datetime, timedelta, timezone
    import sqlite3
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    old = QuotaLedger(tmp_path / 'old.db')
    old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    ledger = RollingQuotaLedger(tmp_path / 'new.db')
    ledger.initialize_from_legacy(tmp_path / 'old.db', now)
    with sqlite3.connect(ledger.path) as db:
        db.execute("INSERT INTO rolling_attempt VALUES (?)", ('2026-11-29T00:00:00-12:00',))
    with pytest.raises(QuotaError):
        ledger.reserve(now)


def test_empty_backoff_is_invalid_in_legacy_and_rolling(tmp_path):
    from datetime import datetime, timedelta, timezone
    import sqlite3
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    old = QuotaLedger(tmp_path / 'old.db')
    old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 0)
    with sqlite3.connect(old.path) as db:
        db.execute("UPDATE quota SET blocked_until = ''")
    ledger = RollingQuotaLedger(tmp_path / 'new.db')
    with pytest.raises(QuotaError):
        ledger.initialize_from_legacy(tmp_path / 'old.db', now)
    with sqlite3.connect(old.path) as db:
        db.execute("UPDATE quota SET blocked_until = NULL")
    ledger.initialize_from_legacy(tmp_path / 'old.db', now)
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE rolling_meta SET blocked_until = ''")
    with pytest.raises(QuotaError):
        ledger.reserve(now)


def test_provider_limits_only_records_and_preserves_backoff(tmp_path):
    from rail_tracker.quota import RollingQuotaLedger
    now = datetime.now(timezone.utc)
    old = QuotaLedger(tmp_path / 'old.db')
    old.initialize(now - timedelta(hours=1), now + timedelta(hours=1), 400)
    ledger = RollingQuotaLedger(tmp_path / 'rolling.db')
    ledger.initialize_from_legacy(old.path, now)
    with pytest.raises(QuotaError):
        ledger.reserve(now)
    assert ledger.reserve(now, max_ceiling=402) == 401
    assert ledger.snapshot(now, max_ceiling=402)['remaining'] == 1
    assert ledger.snapshot(now, max_ceiling=200)['remaining'] == 0
    assert ledger.reserve(now, provider_limits_only=True) == 402
    restarted = RollingQuotaLedger(ledger.path)
    assert restarted.snapshot(now, provider_limits_only=True)['remaining'] is None
    assert restarted.snapshot(now)['remaining'] == 0
    restarted.block_until(now + timedelta(minutes=5))
    with pytest.raises(QuotaError):
        restarted.reserve(now, provider_limits_only=True)
    assert restarted.snapshot(now, provider_limits_only=True)['blocked']
