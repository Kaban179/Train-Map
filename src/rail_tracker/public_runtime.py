"""Single-writer local refresh coordination; never resets provider quota."""
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from rail_tracker.public_collector import collect
from rail_tracker.public_groups import plan_groups


def refresh_once(state_path, client, store, *, corridor_id, timezone_name,
                 geometry_catalog, now=None, force=False, interval_seconds=300):
    if type(interval_seconds) is not int or interval_seconds < 60:
        raise ValueError('refresh interval must be at least 60 seconds')
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('aware time required')
    now = now.astimezone(timezone.utc)
    day = now.astimezone(ZoneInfo(timezone_name)).date()
    groups = plan_groups(day)
    # The lock is held across the complete collection, including publication.
    with sqlite3.connect(str(state_path), timeout=0) as db:
        db.execute('CREATE TABLE IF NOT EXISTS refresh (id INTEGER PRIMARY KEY, day TEXT, attempted TEXT, succeeded INTEGER)')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT day, attempted, succeeded FROM refresh WHERE id=1').fetchone()
        if row and not force:
            last = datetime.fromisoformat(row[1])
            if now < last or (row[0] == day.isoformat() and now - last < timedelta(seconds=interval_seconds if row[2] else 3600)):
                return {'status': 'not_due', 'day': day.isoformat()}
        # Validate that a ledger exists. Every uncached request reserves its own
        # quota; cached-only work remains possible even when the budget is spent.
        client.ledger.ledger.snapshot()
        # Persist attempts even if collection fails or the process exits normally.
        # No cache or public snapshot is used as a quota ledger.
        try:
            revision = collect(client, store, groups, corridor_id=corridor_id,
                               timezone_name=timezone_name, geometry_catalog=geometry_catalog, now=now)
        except Exception:
            db.execute('INSERT OR REPLACE INTO refresh VALUES (1, ?, ?, 0)', (day.isoformat(), now.isoformat()))
            db.commit()
            raise
        db.execute('INSERT OR REPLACE INTO refresh VALUES (1, ?, ?, 1)', (day.isoformat(), now.isoformat()))
        db.commit()
        return {'status': 'published', 'revision': revision, 'day': day.isoformat()}
