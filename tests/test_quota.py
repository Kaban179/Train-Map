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
