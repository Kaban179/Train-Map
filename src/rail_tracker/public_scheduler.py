"""Date planning for the single writer; all times are timezone aware."""
import sqlite3
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .public_collector import collect, SourceJobYield, ProductionLedger


def job_matches_date(job, day):
    return job['source'] == 'yandex' and (job.get('date_mode') == 'rolling' or day.isoformat() in job.get('dates', []))


def due_dates(corridor, now, completed):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('aware time required')
    local = now.astimezone(ZoneInfo(corridor['timezone']))
    today = local.date()
    if 'jobs' in corridor:
        declared = {date.fromisoformat(value) for job in corridor['jobs'] if job['source'] == 'yandex' for value in job.get('dates', [])}
        if any(job.get('date_mode') == 'rolling' and job['source'] == 'yandex' for job in corridor['jobs']):
            declared.add(today)
            if local.hour >= corridor['preload_hour']:
                declared.add(today + timedelta(days=1))
        return [day for day in sorted(declared) if day.isoformat() not in completed]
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


def retry_time(client, now):
    """Use the durable provider deadline when available, otherwise bound retries."""
    try:
        deadline = (client.ledger.snapshot() if hasattr(client.ledger, 'snapshot') else client.ledger.ledger.snapshot()).get('next_available_at')
        if deadline and datetime.fromisoformat(deadline) > now:
            return deadline
    except (AttributeError, ValueError, TypeError):
        pass
    return (now + timedelta(hours=1)).isoformat()


def run_once(state_path, client, store, corridors, catalog_factory, *, now=None, refresh_now=False, clear_quota_wait=False):
    """Refresh station slices before spending quota on thread enrichment."""
    from .quota import QuotaError
    from .schedule_probe import ProbeError
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('aware time required')
    now = now.astimezone(timezone.utc)
    results = []
    # The separate SQLite database holds the single-writer lock across checkpoints.
    with sqlite3.connect(str(state_path) + '.lock', timeout=0) as lock, sqlite3.connect(str(state_path), timeout=0) as db:
        lock.execute('CREATE TABLE IF NOT EXISTS writer_lock (id INTEGER PRIMARY KEY)')
        lock.commit()
        lock.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS slices (corridor TEXT NOT NULL, day TEXT NOT NULL, attempted TEXT NOT NULL, succeeded INTEGER NOT NULL, PRIMARY KEY(corridor, day))')
        db.execute('CREATE TABLE IF NOT EXISTS slice_progress (corridor TEXT NOT NULL, day TEXT NOT NULL, stage TEXT NOT NULL, reason TEXT, next_attempt TEXT, PRIMARY KEY(corridor, day))')
        db.execute('CREATE TABLE IF NOT EXISTS source_queue_cursor (singleton INTEGER PRIMARY KEY CHECK(singleton=1), corridor TEXT NOT NULL)')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        if clear_quota_wait:
            db.execute("UPDATE slice_progress SET next_attempt=NULL WHERE reason='quota'")
            try:
                ledger = client.ledger
                snapshot = ledger.snapshot() if hasattr(ledger, 'snapshot') else ledger.ledger.snapshot()
                db.execute("UPDATE slice_progress SET next_attempt=? WHERE reason='rate_limited'", (snapshot.get('next_available_at'),))
            except (AttributeError, ValueError, TypeError, QuotaError):
                pass
        enabled = {c['id'] for c in corridors}
        store.prune_disabled(enabled)
        for table in ('slices', 'slice_progress'):
            for (identifier,) in db.execute(f'SELECT DISTINCT corridor FROM {table}').fetchall():
                if identifier not in enabled:
                    db.execute(f'DELETE FROM {table} WHERE corridor=?', (identifier,))
        tasks = []
        for corridor in corridors:
            local_day = now.astimezone(ZoneInfo(corridor['timezone'])).date()
            store.import_legacy(corridor['id'], local_day, corridor['timezone'])
            store.prune(corridor['id'], local_day - timedelta(days=1), now)
            for table in ('slices', 'slice_progress'):
                declared = {day for job in corridor.get('jobs', []) for day in job.get('dates', [])}
                old_days = db.execute(f'SELECT day FROM {table} WHERE corridor=? AND day<?', (corridor['id'], (local_day - timedelta(days=1)).isoformat())).fetchall()
                for (old_day,) in old_days:
                    if old_day not in declared:
                        db.execute(f'DELETE FROM {table} WHERE corridor=? AND day=?', (corridor['id'], old_day))
            rows = db.execute('SELECT day, attempted, succeeded FROM slices WHERE corridor=?', (corridor['id'],)).fetchall()
            completed = {day for day, at, ok in rows if ok and timedelta(0) <= now - datetime.fromisoformat(at) < timedelta(hours=24)}
            for day, at, ok in rows:
                if day == local_day.isoformat() and datetime.fromisoformat(at).astimezone(ZoneInfo(corridor['timezone'])).date() < local_day:
                    completed.discard(day)
            # A cached publication retains the provider receipt, which can expire
            # sooner than the successful scheduler attempt.
            for day_str in list(completed):
                scoped = store.scoped(corridor['id'], day_str)
                if hasattr(scoped, 'read'):
                    published = scoped.read()
                    if published and now - published['received_at'] >= timedelta(hours=24):
                        completed.discard(day_str)
            if refresh_now:
                completed.discard(local_day.isoformat())
            for day in due_dates(corridor, now, completed):
                tasks.append((day != local_day, corridor['id'], corridor, day))
            # Previously completed slices and new station publications may need enrichment.
            for day in (local_day, local_day + timedelta(days=1)):
                if (corridor['thread_limit'] and day.isoformat() in completed
                        and ('jobs' not in corridor or any(job_matches_date(job, day) for job in corridor['jobs']))):
                    tasks.append((2, corridor['id'], corridor, day))
        tasks.sort(key=lambda t: (t[0], t[1]))
        cursor = db.execute('SELECT corridor FROM source_queue_cursor WHERE singleton=1').fetchone()
        if cursor:
            ordered = []
            for priority in sorted({task[0] for task in tasks}):
                group = [task for task in tasks if task[0] == priority]
                ordered.extend([task for task in group if task[1] > cursor[0]] + [task for task in group if task[1] <= cursor[0]])
            tasks = ordered
        db.commit()
        thread_spent = {}
        for priority, corridor_id, corridor, day in tasks:
            day_str = day.isoformat()
            row = db.execute('SELECT stage, next_attempt, reason FROM slice_progress WHERE corridor=? AND day=?', (corridor_id, day_str)).fetchone()
            legacy = db.execute('SELECT attempted, succeeded FROM slices WHERE corridor=? AND day=?', (corridor_id, day_str)).fetchone()
            if not row and priority != 2 and legacy and not legacy[1] and timedelta(0) <= now - datetime.fromisoformat(legacy[0]) < timedelta(hours=1):
                continue
            if row and (row[2] == 'rate_limited' or row[0] == ('threads' if priority == 2 else 'stations')) and row[1] and now < datetime.fromisoformat(row[1]):
                continue
            stage = 'threads' if priority == 2 else 'stations'
            if stage == 'threads' and row and row[0] == 'complete' and row[1] and now < datetime.fromisoformat(row[1]):
                continue
            diagnostics = {}
            original_ledger = getattr(client, 'ledger', None)
            try:
                jobs = corridor.get('jobs')
                groups = groups_for_date(corridor, day)
                source_jobs = None
                if jobs is not None:
                    matching = [job for job in jobs if job_matches_date(job, day)]
                    if not matching:
                        raise ValueError('no source job for date')
                    source_jobs = {}
                    for job in sorted(matching, key=lambda value: value['id']):
                        key = json.dumps([job['id'], day_str, corridor.get('coverage_version')], separators=(',', ':'))
                        for category in corridor['categories']:
                            for station in job['discovery_nodes']:
                                source_jobs.setdefault((station, day_str, category, 'departure'), (key, job['budget']))
                    groups = [dict(station=s, date=d, category=c, event=e) for s, d, c, e in source_jobs]
                    if not isinstance(original_ledger, ProductionLedger):
                        raise ValueError('production quota guard required')
                    client.ledger = ProductionLedger(original_ledger.ledger, provider_limits_only=original_ledger.provider_limits_only,
                                                     request_limit=original_ledger.request_limit)
                local_midnight = datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo(corridor['timezone'])).astimezone(timezone.utc)
                revision = collect(client, store.scoped(corridor_id, day_str), groups, corridor_id=corridor_id, timezone_name=corridor['timezone'], geometry_catalog=catalog_factory(corridor), approved_aliases=corridor.get('identity_confirmations'), new_departure_confirmations=corridor.get('new_departure_confirmations'), source_jobs=source_jobs, now=now, thread_limit=corridor['thread_limit'], station_only=stage == 'stations', active_window=7200, allow_partial_threads=True, diagnostics=diagnostics, schedule_refresh_since=local_midnight if day == now.astimezone(ZoneInfo(corridor['timezone'])).date() and stage == 'stations' else None, source_job_limit=1, fresh_thread_limit=max(0, corridor['thread_limit'] - thread_spent.get((corridor_id, day_str), 0)))
                thread_spent[(corridor_id, day_str)] = thread_spent.get((corridor_id, day_str), 0) + diagnostics.get('thread_requests', 0)
                if diagnostics.get('source_requests'):
                    db.execute('INSERT OR REPLACE INTO source_queue_cursor VALUES (1, ?)', (corridor_id,))
                if stage == 'stations':
                    db.execute('INSERT OR REPLACE INTO slices VALUES (?, ?, ?, 1)', (corridor_id, day_str, now.isoformat()))
                    next_stage, reason, retry = ('threads', None, None) if corridor['thread_limit'] else ('complete', None, None)
                    if corridor['thread_limit']:
                        tasks.append((2, corridor_id, corridor, day))
                elif diagnostics.get('pending_threads', 0):
                    reason = diagnostics.get('stop_reason') or 'cycle_limit'
                    next_stage = 'threads'
                    retry = (now + timedelta(minutes=5)).isoformat() if reason == 'cycle_limit' else retry_time(client, now)
                else:
                    next_stage, reason, retry = 'complete', None, (now + timedelta(minutes=5)).isoformat()
                db.execute('INSERT OR REPLACE INTO slice_progress VALUES (?, ?, ?, ?, ?)', (corridor_id, day_str, next_stage, reason, retry))
                results.append({'corridor': corridor_id, 'day': day_str, 'status': 'published', 'stage': stage, 'revision': revision})
            except SourceJobYield:
                thread_spent[(corridor_id, day_str)] = thread_spent.get((corridor_id, day_str), 0) + diagnostics.get('thread_requests', 0)
                db.execute('INSERT OR REPLACE INTO source_queue_cursor VALUES (1, ?)', (corridor_id,))
                db.execute('INSERT OR REPLACE INTO slice_progress VALUES (?, ?, ?, ?, NULL)', (corridor_id, day_str, stage, 'checkpoint'))
                tasks.append((priority, corridor_id, corridor, day))
            except Exception as exc:
                reason = 'quota' if isinstance(exc, QuotaError) else ('rate_limited' if isinstance(exc, ProbeError) and exc.status_code == 429 else 'network' if isinstance(exc, ProbeError) and 'source request failed' in str(exc) else 'invalid_data')
                retry = retry_time(client, now) if reason in ('quota', 'rate_limited') else (now + (timedelta(minutes=5) if reason == 'network' else timedelta(hours=1))).isoformat()
                db.execute('INSERT OR REPLACE INTO slice_progress VALUES (?, ?, ?, ?, ?)', (corridor_id, day_str, stage, reason, retry))
                if stage == 'stations':
                    db.execute('INSERT OR REPLACE INTO slices VALUES (?, ?, ?, 0)', (corridor_id, day_str, now.isoformat()))
                results.append({'corridor': corridor_id, 'day': day_str, 'status': 'failed', 'stage': stage, 'reason': reason, 'next_attempt': retry})
            finally:
                if client is not None:
                    client.ledger = original_ledger
            db.commit()
        db.commit()
    return results
