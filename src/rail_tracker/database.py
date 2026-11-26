import json, sqlite3
from contextlib import contextmanager
from collections.abc import Iterator
from . import config
from .models import ImportBatch


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Open a transaction and always release its connection."""
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(config.DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def initialize() -> None:
    with connect() as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if exists:
            version = db.execute("SELECT version FROM schema_version").fetchall()
            if len(version) != 1 or version[0][0] != 1:
                raise RuntimeError("unsupported database schema")
        db.executescript(
            """CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL);
        INSERT INTO schema_version SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM schema_version);
        CREATE TABLE IF NOT EXISTS routes(id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS trips(id TEXT PRIMARY KEY, route_id TEXT NOT NULL REFERENCES routes(id), data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS observations(source_id TEXT NOT NULL,event_id TEXT NOT NULL,trip_id TEXT NOT NULL REFERENCES trips(id), data TEXT NOT NULL, received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(source_id,event_id));
        CREATE INDEX IF NOT EXISTS idx_observations_trip ON observations(trip_id);"""
        )

        columns = {row[1] for row in db.execute("PRAGMA table_info(observations)")}
        if "received_at" not in columns:
            db.execute("ALTER TABLE observations ADD COLUMN received_at TEXT")
        version = db.execute("SELECT version FROM schema_version").fetchall()
        if len(version) != 1 or version[0][0] != 1:
            raise RuntimeError("unsupported database schema")


def import_batch(batch: ImportBatch) -> None:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        for table, records in (("routes", batch.routes), ("trips", batch.trips)):
            for record in records:
                existing = db.execute(
                    f"SELECT data FROM {table} WHERE id=?", (record.id,)
                ).fetchone()
                payload = record.model_dump_json()
                if existing and json.loads(existing[0]) != json.loads(payload):
                    raise ValueError(f"conflicting {table} identity: {record.id}")
                if table == "routes":
                    db.execute(
                        "INSERT OR IGNORE INTO routes VALUES (?,?)",
                        (record.id, payload),
                    )
                else:
                    db.execute(
                        "INSERT OR IGNORE INTO trips VALUES (?,?,?)",
                        (record.id, record.route_id, payload),
                    )
        for o in batch.observations:
            row = db.execute(
                "SELECT data FROM trips WHERE id=?", (o.trip_id,)
            ).fetchone()
            if row is None or o.stop_index >= len(json.loads(row[0])["stops"]):
                raise ValueError("observation references unknown trip or stop")
            existing = db.execute(
                "SELECT data FROM observations WHERE source_id=? AND event_id=?",
                (o.source_id, o.event_id),
            ).fetchone()
            if existing and json.loads(existing[0]) != json.loads(o.model_dump_json()):
                raise ValueError("conflicting event identity")
            db.execute(
                "INSERT OR IGNORE INTO observations (source_id,event_id,trip_id,data,received_at) VALUES (?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
                (o.source_id, o.event_id, o.trip_id, o.model_dump_json()),
            )


def get_all(table: str) -> list[dict]:
    if table not in {"routes", "trips", "observations"}:
        raise ValueError("invalid table")
    with connect() as db:
        return [json.loads(row[0]) for row in db.execute(f"SELECT data FROM {table}")]


def get_one(table: str, id: str) -> dict | None:
    if table not in {"routes", "trips"}:
        raise ValueError("invalid table")
    with connect() as db:
        row = db.execute(f"SELECT data FROM {table} WHERE id=?", (id,)).fetchone()
        return json.loads(row[0]) if row else None


def source_received_times() -> dict[str, str | None]:
    """Return last local receipt time per source, independent of event time."""
    with connect() as db:
        return {
            row[0]: row[1]
            for row in db.execute(
                "SELECT source_id, MAX(received_at) FROM observations GROUP BY source_id"
            )
        }


def observations_for_trip(trip_id: str) -> list[dict]:
    """Load the observations associated with one trip."""
    with connect() as db:
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT data FROM observations WHERE trip_id=?", (trip_id,)
            )
        ]


def list_trips(limit: int = 100, offset: int = 0) -> list[dict]:
    """Return a bounded, stable page of trips."""
    with connect() as db:
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT data FROM trips ORDER BY id LIMIT ? OFFSET ?", (limit, offset)
            )
        ]
