from datetime import datetime, timezone, timedelta
import pytest
from fastapi.testclient import TestClient
from rail_tracker import config, database
from rail_tracker.api import app, clients
from rail_tracker.collector import demo
from rail_tracker.models import ImportBatch, Observation
from rail_tracker.positioning import point, position


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "API_TOKEN", "")
    clients.clear()
    database.initialize()


def test_interpolation_and_dwell():
    batch = demo()
    trip = batch.trips[0].model_dump(mode="json")
    route = batch.routes[0].model_dump(mode="json")
    start = datetime.fromisoformat(trip["stops"][0]["departure"])
    p = position(trip, route, [], start + timedelta(hours=1))
    assert p["chainage"] == pytest.approx(0.5)
    assert p["kind"] == "synthetic" and p["stale"]
    assert point([[0, 0], [1, 0], [3, 0]], 0.5) == pytest.approx([1.5, 0])


def test_anchor_caps_extrapolation():
    b = demo()
    t = b.trips[0].model_dump(mode="json")
    r = b.routes[0].model_dump(mode="json")
    start = datetime.fromisoformat(t["stops"][0]["departure"])
    event = {
        "trip_id": t["id"],
        "time": start.isoformat(),
        "stop_index": 0,
        "kind": "departure",
    }
    p = position(t, r, [event], start + timedelta(hours=10))
    assert p["chainage"] == 1 and p["capped_at_unconfirmed_station"] and p["stale"]


def test_naive_time_rejected():
    with pytest.raises(ValueError):
        Observation(
            source_id="x",
            event_id="e",
            trip_id="t",
            stop_index=0,
            kind="arrival",
            time="2026-01-01T12:00:00",
        )


def test_import_idempotent_and_transactional(db):
    b = demo()
    database.import_batch(b)
    t = b.trips[0]
    o = Observation(
        source_id="x",
        event_id="1",
        trip_id=t.id,
        stop_index=0,
        kind="departure",
        time=t.stops[0].departure,
    )
    event = ImportBatch(observations=[o])
    database.import_batch(event)
    database.import_batch(event)
    assert len(database.get_all("observations")) == 1
    conflict = o.model_copy(update={"stop_index": 1})
    with pytest.raises(ValueError):
        database.import_batch(ImportBatch(observations=[conflict]))
    assert len(database.get_all("observations")) == 1


def test_api_auth_and_empty(db, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "secret")
    with TestClient(app) as client:
        assert client.get("/api/v1/trips").status_code == 401
        h = {"Authorization": "Bearer secret"}
        assert client.get("/api/v1/trips", headers=h).json() == []
        assert client.get("/health/ready", headers=h).status_code == 200
        assert client.get("/api/v1/trips/missing", headers=h).status_code == 404


def test_arrival_waits_for_confirmed_departure():
    b = demo()
    t = b.trips[0].model_dump(mode="json")
    r = b.routes[0].model_dump(mode="json")
    start = datetime.fromisoformat(t["stops"][0]["arrival"])
    event = {
        "trip_id": t["id"],
        "time": start.isoformat(),
        "stop_index": 0,
        "kind": "arrival",
    }
    p = position(t, r, [event], start + timedelta(hours=1))
    assert p["chainage"] == 0 and p["kind"] == "synthetic"


def test_route_identity_conflict_rejected(db):
    batch = demo()
    database.import_batch(batch)
    changed = batch.routes[0].model_copy(update={"name": "changed"})
    with pytest.raises(ValueError):
        database.import_batch(ImportBatch(routes=[changed]))
    assert database.get_one("routes", changed.id)["name"] != "changed"


def test_invalid_geometry_and_extra_fields():
    from rail_tracker.models import Route

    with pytest.raises(ValueError):
        Route(id="x", name="x", coordinates=[(1, 1), (1, 1)])
    with pytest.raises(ValueError):
        Route(id="x", name="x", coordinates=[(float("nan"), 1), (1, 2)])
    with pytest.raises(ValueError):
        Observation(
            source_id="x",
            event_id="1",
            trip_id="x",
            stop_index=0,
            kind="arrival",
            time="2026-01-01T00:00:00Z",
            cancelled=True,
        )


def test_yandex_http_error_hides_api_key(monkeypatch):
    import httpx
    from rail_tracker.yandex import station_schedule

    secret = "secret-key-value"
    request = httpx.Request(
        "GET", "https://api.rasp.yandex.net/v3.0/schedule/", params={"apikey": secret}
    )
    response = httpx.Response(403, request=request)

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def stream(self, *args, **kwargs):
            return self

        def raise_for_status(self):
            response.raise_for_status()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    with pytest.raises(RuntimeError) as exc:
        station_schedule(secret, "s9600213", "2026-01-01")
    assert secret not in str(exc.value)
    assert exc.value.__suppress_context__


def test_batch_rolls_back_if_second_event_invalid(db):
    b = demo()
    database.import_batch(b)
    t = b.trips[0]
    valid = Observation(
        source_id="x",
        event_id="1",
        trip_id=t.id,
        stop_index=0,
        kind="arrival",
        time=t.stops[0].arrival,
    )
    invalid = valid.model_copy(update={"event_id": "2", "stop_index": 99})
    with pytest.raises(ValueError):
        database.import_batch(ImportBatch(observations=[valid, invalid]))
    assert database.get_all("observations") == []


def test_unknown_schema_rejected_without_creating_tables(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "future.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE schema_version(version INTEGER)")
        connection.execute("INSERT INTO schema_version VALUES (999)")
    monkeypatch.setattr(config, "DB_PATH", path)
    with pytest.raises(RuntimeError):
        database.initialize()
    with sqlite3.connect(path) as connection:
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name='routes'"
            ).fetchone()
            is None
        )


def test_local_sources(db, tmp_path):
    from rail_tracker.sources import SyntheticSource, JsonFileSource

    batch = SyntheticSource().collect()
    path = tmp_path / "batch.json"
    path.write_text(batch.model_dump_json(), encoding="utf-8")
    assert JsonFileSource(path).collect() == batch
    path.write_bytes(b"x" * 10_000_001)
    with pytest.raises(ValueError, match="10 MB"):
        JsonFileSource(path).collect()
