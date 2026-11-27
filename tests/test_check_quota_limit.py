import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx
from rail_tracker.quota import QuotaLedger

spec = importlib.util.spec_from_file_location("quota_diagnostic", Path(__file__).resolve().parents[1] / "tools/check_quota_limit.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

def book_at(tmp_path, used):
    book = QuotaLedger(tmp_path / "q.sqlite")
    now = datetime.now(timezone.utc)
    book.initialize(now - timedelta(minutes=1), now + timedelta(hours=1), used)
    with __import__('sqlite3').connect(book.path) as db:
        db.execute("UPDATE quota SET approved_ceiling=500, batch_limit=50")
    return book

def test_stops_at_500_and_hides_secret(tmp_path):
    book = book_at(tmp_path, 498)
    def factory():
        return httpx.MockTransport(lambda req: httpx.Response(200, json={}, headers={"Date": "safe", "X-RateLimit-Test": "secret-value", "Set-Cookie": "secret-value"}))
    result = module.run(book, "secret-value", "env", None, factory)
    assert result["quota"]["used"] == 500 and len(result["responses"]) == 2
    assert "secret-value" not in str(result) and result["responses"][0]["headers"] == {"date": "safe"}

def test_429_stops_and_persists(tmp_path):
    book = book_at(tmp_path, 474)
    result = module.run(book, "secret-value", "env", None, lambda: httpx.MockTransport(lambda req: httpx.Response(429)))
    assert result["quota"]["used"] == 475 and result["quota"]["blocked"]
    assert len(result["responses"]) == 1 and result["stop"] == "source_blocked"
