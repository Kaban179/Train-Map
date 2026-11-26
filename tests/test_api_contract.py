"""Exercise API bounds and the end-to-end local ingestion path."""
from datetime import timedelta

from fastapi.testclient import TestClient
import pytest

from rail_tracker import config, database
from rail_tracker.api import app, clients
from rail_tracker.collector import demo


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "api.db")
    monkeypatch.setattr(config, "API_TOKEN", "")
    clients.clear()
    with TestClient(app) as test_client:
        yield test_client


def test_ingest_to_geojson_and_historical_position(client):
    batch = demo()
    database.import_batch(batch)
    trip = batch.trips[0]
    at = (trip.stops[0].departure + timedelta(hours=1)).isoformat()
    response = client.get("/api/v1/positions", params={"at": at})
    assert response.status_code == 200
    feature = response.json()["features"][0]
    assert feature["geometry"]["type"] == "Point"
    assert feature["properties"]["kind"] == "synthetic"
    assert feature["properties"]["chainage"] == pytest.approx(0.5)
    assert client.get("/api/v1/routes/demo-route").json()["geometry"]["type"] == "LineString"
    assert client.get("/api/v1/sources").json()[0]["last_observation_at"] is None


def test_invalid_query_is_rejected(client):
    for params in ({"limit": 101}, {"limit": 0}, {"offset": -1}, {"at": "2026-11-25T12:00:00"}):
        assert client.get("/api/v1/positions", params=params).status_code == 422
    assert client.post("/api/v1/trips", json={}).status_code == 405
    assert client.get("/api/v1/trips?x=" + "a" * 2050).status_code == 413


def test_failed_auth_counts_towards_rate_limit(client, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "secret")
    for _ in range(120):
        assert client.get("/api/v1/trips").status_code == 401
    limited = client.get("/api/v1/trips")
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "60"


def test_snapshot_excludes_old_archive(client):
    batch = demo()
    database.import_batch(batch)
    future = (batch.trips[0].stops[-1].arrival + timedelta(days=7)).isoformat()
    assert client.get("/api/v1/positions", params={"at": future}).json()["features"] == []
    assert client.get("/api/v1/trips/" + batch.trips[0].id).status_code == 200
