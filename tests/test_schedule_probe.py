import httpx
import pytest
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone

from rail_tracker.quota import QuotaLedger, QuotaError
from rail_tracker.schedule_probe import ProbeClient, ProbeError, run_mock_measurement


def ledger(tmp_path):
    result = QuotaLedger(tmp_path / "quota.sqlite")
    now = datetime.now(timezone.utc)
    result.initialize(now - timedelta(minutes=1), now + timedelta(hours=1), 0)
    return result


def test_secret_header_and_count(tmp_path):
    def handle(request):
        assert request.headers["authorization"] == "secret"
        assert "secret" not in str(request.url)
        return httpx.Response(200, json={"pagination": {"total": 0}})
    client = ProbeClient("secret", ledger(tmp_path), httpx.MockTransport(handle))
    assert client.request("schedule", {"limit": 100})["pagination"]["total"] == 0
    assert client.attempted == {"D": 1, "T": 0, "S": 0}


def test_rate_limit_persists_and_failure_is_sanitized(tmp_path):
    count = 0
    def handle(request):
        nonlocal count
        count += 1
        return httpx.Response(429)
    book = ledger(tmp_path)
    client = ProbeClient("secret", book, httpx.MockTransport(handle))
    with pytest.raises(ProbeError, match="backoff") as exc:
        client.request("thread", {"uid": "example"})
    assert "secret" not in str(exc.value)
    with pytest.raises(QuotaError):
        client.request("thread", {"uid": "example"})
    assert count == 1


def test_mock_pagination_and_patterns(tmp_path):
    def handle(request):
        if request.url.path.endswith("thread/"):
            return httpx.Response(200, json={"stops": [{"station": {"code": "synthetic"}}]})
        offset = int(request.url.params["offset"])
        rows = [{"thread": {"uid": f"synthetic-{i}"}} for i in range(offset, min(offset + 100, 101))]
        return httpx.Response(200, json={"pagination": {"offset": offset, "limit": 100, "total": 101}, "schedule": rows})
    book = ledger(tmp_path)
    client = ProbeClient("secret", book, httpx.MockTransport(handle))
    # Repeated UIDs are deduplicated, but the first batch prevents unbounded threads.
    with pytest.raises(QuotaError):
        run_mock_measurement(client, ["synthetic"], ["2026-11-27"])
    assert client.attempted["D"] == 8


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_stops_after_restart(tmp_path, status):
    book = ledger(tmp_path)
    client = ProbeClient("secret", book, httpx.MockTransport(lambda r: httpx.Response(status)))
    with pytest.raises(ProbeError):
        client.request("schedule", {})
    with pytest.raises(QuotaError):
        ProbeClient("secret", QuotaLedger(book.path), client.transport).request("schedule", {})


@pytest.mark.parametrize("transport", [None, httpx.HTTPTransport()])
def test_network_transport_rejected_before_reservation(tmp_path, transport):
    book = ledger(tmp_path)
    with pytest.raises(ProbeError):
        ProbeClient("secret", book, transport).request("schedule", {})
    assert book.reserve() == 1


def test_success_and_bad_pagination(tmp_path):
    def make_handler(bad):
        def handle(request):
            if request.url.path.endswith("thread/"):
                return httpx.Response(200, json={"stops": [{"station": {"code": "synthetic"}}]})
            return httpx.Response(200, json={"pagination": {"offset": 0, "limit": 100, "total": 1}, "schedule": [] if bad else [{"thread": {"uid": "synthetic"}}]})
        return handle
    client = ProbeClient("secret", ledger(tmp_path), httpx.MockTransport(make_handler(False)))
    result = run_mock_measurement(client, ["synthetic"], ["2026-11-27"])
    assert result["attempted"] == {"D": 4, "T": 1, "S": 0}
    assert result["distinct_uid_dates"] == result["distinct_stop_patterns"] == 1
    client.transport = httpx.MockTransport(make_handler(True))
    with pytest.raises(ProbeError, match="progress"):
        run_mock_measurement(client, ["synthetic"], ["2026-11-27"])


def test_network_attempts_counted_and_sanitized(tmp_path, caplog):
    def handle(request):
        raise httpx.ConnectError("secret", request=request)
    client = ProbeClient("secret", ledger(tmp_path), httpx.MockTransport(handle))
    for _ in range(2):
        with pytest.raises(ProbeError) as exc:
            client.request("schedule", {})
        assert "secret" not in str(exc.value)
    assert client.attempted["D"] == 2
    assert client.ledger.reserve() == 3
    assert "secret" not in caplog.text


def test_offline_cli():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, str(root / "tools/probe_yandex.py"), "--plan", "--manifest", str(root / "tests/fixtures/yandex_synthetic_plan.json")], capture_output=True, text=True, check=True)
    output = json.loads(result.stdout)
    assert output["schedule_combinations"] == 24
    assert output["Q_cold"] is None and not output["policy_blocked"]


def test_hundred_prototype_reads_do_not_use_upstream(monkeypatch, tmp_path):
    from rail_tracker import api, database, yandex
    book = ledger(tmp_path)
    before = Path(book.path).read_bytes()
    count = 0
    def forbidden(*args, **kwargs):
        nonlocal count
        count += 1
        raise AssertionError("upstream was called")
    monkeypatch.setattr(ProbeClient, "request", forbidden)
    monkeypatch.setattr(yandex, "station_schedule", forbidden)
    monkeypatch.setattr(api.config, "API_TOKEN", "")
    monkeypatch.setattr(api.config, "DB_PATH", tmp_path / "api.sqlite")
    database.initialize()
    api.clients.clear()
    async def read():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            for _ in range(100):
                assert (await client.get("/api/v1/trips")).status_code == 200
    asyncio.run(read())
    assert count == 0
    assert Path(book.path).read_bytes() == before


def _cli_fixture(monkeypatch, tmp_path):
    import importlib.util
    from types import SimpleNamespace
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("probe_cli", root / "tools/probe_yandex.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setenv("YANDEX_API_KEY", "test-secret-value")
    args = SimpleNamespace(ledger=tmp_path / "data/stage2/quota.sqlite", cache_dir=tmp_path / "data/stage2/cache", initialize=True, known_used=0)
    return module, args


def test_cli_cache_pagination_and_reuse(monkeypatch, tmp_path, capsys):
    module, args = _cli_fixture(monkeypatch, tmp_path)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"pagination": {"offset": 0, "limit": 1, "total": 2}, "schedule": [{}]}))
    manifest = {"requests": [{"endpoint": "schedule", "params": {"station": "s1"}}]}
    module.live(args, manifest, transport)
    output = json.loads(capsys.readouterr().out)
    assert output["partial_pages"] and output["quota"]["used"] == 1
    assert len(list(args.cache_dir.glob("*.json"))) == 1
    args.initialize = False
    args.known_used = None
    module.live(args, manifest, transport)
    assert json.loads(capsys.readouterr().out)["quota"]["used"] == 2


def test_cli_rejects_paths_and_secret_params(monkeypatch, tmp_path):
    module, args = _cli_fixture(monkeypatch, tmp_path)
    manifest = {"requests": [{"endpoint": "thread", "params": {"uid": "x"}}]}
    args.ledger = tmp_path / "other.sqlite"
    with pytest.raises(ValueError): module.live(args, manifest)
    args.ledger = tmp_path / "data/stage2/quota.sqlite"
    args.cache_dir = tmp_path / "public"
    with pytest.raises(ValueError): module.live(args, manifest)
    args.cache_dir = tmp_path / "data/stage2/cache"
    manifest["requests"][0]["params"] = {"uid": "test-secret-value"}
    with pytest.raises(ValueError): module.live(args, manifest)
    manifest["requests"][0]["params"] = {"authorization": "x"}
    with pytest.raises(ValueError): module.live(args, manifest)


def test_cli_rejects_secret_response(monkeypatch, tmp_path, capsys):
    module, args = _cli_fixture(monkeypatch, tmp_path)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"echo": "test-secret-value"}))
    with pytest.raises(ValueError):
        module.live(args, {"requests": [{"endpoint": "thread", "params": {"uid": "x"}}]}, transport)
    assert not list(args.cache_dir.iterdir())
    assert "test-secret-value" not in capsys.readouterr().out


def test_cli_batch_limit_before_request(monkeypatch, tmp_path):
    module, args = _cli_fixture(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        module.live(args, {"requests": [{"endpoint": "thread", "params": {}}] * 51})
    assert not args.ledger.exists()

