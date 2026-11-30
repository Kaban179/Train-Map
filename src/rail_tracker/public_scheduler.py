"""Date planning for the single writer; all times are timezone aware."""
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .public_collector import collect


def due_dates(corridor, now, completed):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('aware time required')
    local = now.astimezone(ZoneInfo(corridor['timezone']))
    today = local.date()
    result = []
    for day in (today, today + timedelta(days=1)):
        if day != today and local.hour < corridor['preload_hour']:
            continue
        if day.isoformat() not in completed:
            result.append(day)
    return result


def groups_for_date(corridor, day):
    result = []
    for delta in (0, -1, 1):
        date = (day + timedelta(days=delta)).isoformat()
        scopes = (('departure', corridor['stations']), ('arrival', corridor['terminals'])) if delta == 0 else (('departure', corridor['anchors']),)
        for category in corridor['categories']:
            for event, stations in scopes:
                result.extend(dict(station=station, date=date, category=category, event=event) for station in stations)
    return result


def run_once(state_path, client, store, corridors, catalog_factory, *, now=None):
    """Run due slices serially under a durable single-writer lock."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('aware time required')
    now = now.astimezone(timezone.utc)
    results = []
    with sqlite3.connect(str(state_path), timeout=0) as db:
        db.execute('CREATE TABLE IF NOT EXISTS slices (corridor TEXT NOT NULL, day TEXT NOT NULL, attempted TEXT NOT NULL, succeeded INTEGER NOT NULL, PRIMARY KEY(corridor, day))')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        tasks = []
        for corridor in corridors:
            local_day = now.astimezone(ZoneInfo(corridor['timezone'])).date()
            store.import_legacy(corridor['id'], local_day, corridor['timezone'])
            store.prune(corridor['id'], local_day - timedelta(days=1), now)
            db.execute('DELETE FROM slices WHERE corridor=? AND day<?', (corridor['id'], (local_day - timedelta(days=1)).isoformat()))
            rows = db.execute('SELECT day, attempted, succeeded FROM slices WHERE corridor=?', (corridor['id'],)).fetchall()
            completed = {day for day, at, ok in rows if ok and timedelta(0) <= now - datetime.fromisoformat(at) < timedelta(hours=24)}
            for day in due_dates(corridor, now, completed):
                day_str = day.isoformat()
                previous = next(((at, ok) for d, at, ok in rows if d == day_str), None)
                if previous and not previous[1] and timedelta(0) <= now - datetime.fromisoformat(previous[0]) < timedelta(hours=1):
                    continue
                tasks.append((day != local_day, corridor['id'], corridor, day))
        failed = set()
        for preload, corridor_id, corridor, day in sorted(tasks, key=lambda task: (task[0], task[1])):
            if corridor_id in failed:
                continue
            day_str = day.isoformat()
            try:
                revision = collect(client, store.scoped(corridor_id, day_str), groups_for_date(corridor, day), corridor_id=corridor_id, timezone_name=corridor['timezone'], geometry_catalog=catalog_factory(corridor), now=now, thread_limit=corridor['thread_limit'], allow_partial_threads=True)
            except Exception:
                db.execute('INSERT OR REPLACE INTO slices VALUES (?, ?, ?, 0)', (corridor_id, day_str, now.isoformat()))
                results.append({'corridor': corridor_id, 'day': day_str, 'status': 'failed'})
                failed.add(corridor_id)
                continue
            db.execute('INSERT OR REPLACE INTO slices VALUES (?, ?, ?, 1)', (corridor_id, day_str, now.isoformat()))
            results.append({'corridor': corridor_id, 'day': day_str, 'status': 'published', 'revision': revision})
        db.commit()
    return results
