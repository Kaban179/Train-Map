"""Read-only API; upstream collection never runs in HTTP requests."""
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import secrets
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import AwareDatetime
from . import config, database
from .positioning import position

logger = logging.getLogger("rail_tracker.http")
clients: dict[str, deque[float]] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize schema without seeding or contacting upstream."""
    database.initialize()
    yield


app = FastAPI(title="Rail Tracker technical API", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Bound traffic and authenticate without trusting forwarded headers."""
    now = monotonic()
    key = request.client.host if request.client else "unknown"
    if len(clients) >= 10_000 and key not in clients:
        for old_key in list(clients):
            if not clients[old_key] or clients[old_key][-1] < now - 60:
                del clients[old_key]
        if len(clients) >= 10_000:
            return JSONResponse({"detail": "rate limit capacity"}, 429)
    window = clients.setdefault(key, deque())
    while window and window[0] < now - 60:
        window.popleft()
    if len(window) >= 120:
        return JSONResponse({"detail": "rate limit"}, 429, headers={"Retry-After": "60"})
    window.append(now)
    if len(request.url.query) > 2048:
        return JSONResponse({"detail": "query too large"}, 413)
    if request.method not in {"GET", "HEAD"}:
        return JSONResponse({"detail": "read-only API"}, 405)
    if config.API_TOKEN and not secrets.compare_digest(
        request.headers.get("authorization", "").encode("utf-8"),
        ("Bearer " + config.API_TOKEN).encode("utf-8"),
    ):
        return JSONResponse({"detail": "unauthorized"}, 401)
    request_id = uuid4().hex
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    logger.info("request id=%s status=%d duration_ms=%.1f",
                request_id, response.status_code, (monotonic() - now) * 1000)
    return response


def require(table: str, identity: str) -> dict:
    if len(identity) > 200:
        raise HTTPException(422, "identifier too long")
    value = database.get_one(table, identity)
    if value is None:
        raise HTTPException(404, "not found")
    return value


def page(table: str, limit: int, offset: int) -> list[dict]:
    """SQL identifiers are restricted to an internal allowlist."""
    if table not in {"routes", "trips"}:
        raise ValueError("invalid table")
    with database.connect() as db:
        return [json.loads(row[0]) for row in db.execute(
            f"SELECT data FROM {table} ORDER BY id LIMIT ? OFFSET ?", (limit, offset)
        )]


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with database.connect() as db:
            if db.execute("SELECT version FROM schema_version").fetchone()[0] != 1:
                raise ValueError("schema")
    except Exception:
        raise HTTPException(503, "database unavailable") from None
    return {"status": "ok"}


@app.get("/api/v1/sources")
def sources():
    """Aggregate provenance without loading the entire event history."""
    with database.connect() as db:
        rows = db.execute("""SELECT source_id, MAX(event_time), MAX(received_at) FROM (
            SELECT json_extract(data,'$.source_id') source_id, NULL event_time, NULL received_at FROM trips
            UNION ALL SELECT source_id, json_extract(data,'$.time'), received_at FROM observations
            ) GROUP BY source_id LIMIT 1000""").fetchall()
    return [{"id": row[0], "last_observation_at": row[1], "last_received_at": row[2],
             "synthetic": row[0] == "synthetic"} for row in rows]


@app.get("/api/v1/routes")
def routes(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=100_000)):
    return page("routes", limit, offset)


@app.get("/api/v1/routes/{route_id}")
def route(route_id: str):
    value = require("routes", route_id)
    return {"type": "Feature", "geometry": {"type": "LineString", "coordinates": value["coordinates"]},
            "properties": {k: v for k, v in value.items() if k != "coordinates"}}


@app.get("/api/v1/trips")
def trips(limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0, le=100_000)):
    return page("trips", limit, offset)


@app.get("/api/v1/trips/{trip_id}")
def trip(trip_id: str):
    return require("trips", trip_id)


@app.get("/api/v1/trips/{trip_id}/position")
def trip_position(trip_id: str, at: AwareDatetime | None = None):
    value = require("trips", trip_id)
    return position(value, require("routes", value["route_id"]),
                    database.observations_for_trip(trip_id), at)


@app.get("/api/v1/positions")
def positions(at: AwareDatetime | None = None, limit: int = Query(100, ge=1, le=100),
              offset: int = Query(0, ge=0, le=100_000)):
    """Bounded active-window snapshot; archive lookup uses the trip endpoint."""
    now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with database.connect() as db:
        selected = db.execute("""SELECT data FROM trips
            WHERE julianday(json_extract(data,'$.stops[0].departure')) <= julianday(?)
            AND julianday(json_extract(data,'$.stops[#-1].arrival')) >= julianday(?)
            ORDER BY id LIMIT ? OFFSET ?""",
            ((now + timedelta(hours=6)).isoformat(), (now - timedelta(hours=6)).isoformat(), limit, offset)).fetchall()
    features, route_cache = [], {}
    for row in selected:
        value = json.loads(row[0])
        route_id = value["route_id"]
        if route_id not in route_cache:
            route_cache[route_id] = require("routes", route_id)
        result = position(value, route_cache[route_id], database.observations_for_trip(value["id"]), now)
        coordinates = result.pop("coordinates")
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": coordinates},
                         "properties": result})
    return {"type": "FeatureCollection", "features": features, "calculated_at": now.isoformat(),
            "limit": limit, "offset": offset}


@app.get("/", response_class=HTMLResponse)
def index():
    return (Path(__file__).parent / "static/index.html").read_text(encoding="utf-8")
