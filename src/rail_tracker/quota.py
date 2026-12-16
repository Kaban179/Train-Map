"""Conservative durable reservations for a verified provider quota window."""
import sqlite3
import time
import math
from datetime import datetime, timezone


class QuotaError(RuntimeError):
    pass


def _reserve_job(db, job, window, at):
    if job is None:
        return
    key, limit = job
    if not isinstance(key, str) or not key or type(limit) is not int or limit < 0:
        raise QuotaError('invalid job budget')
    db.execute('CREATE TABLE IF NOT EXISTS job_attempt (job_key TEXT NOT NULL, window TEXT NOT NULL, at TEXT NOT NULL)')
    used = db.execute('SELECT count(*) FROM job_attempt WHERE job_key=? AND window=?', (key, window)).fetchone()[0]
    if used >= limit:
        raise QuotaError('job budget exhausted')
    db.execute('INSERT INTO job_attempt VALUES (?, ?, ?)', (key, window, at))


class QuotaLedger:
    def __init__(self, path):
        self.path = str(path)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS quota (id INTEGER PRIMARY KEY CHECK(id=1), starts TEXT NOT NULL, ends TEXT NOT NULL, used INTEGER NOT NULL, blocked_until TEXT, batch_used INTEGER NOT NULL DEFAULT 0, batch_limit INTEGER NOT NULL DEFAULT 50)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(quota)")}
            if "approved_ceiling" not in columns:
                db.execute("ALTER TABLE quota ADD COLUMN approved_ceiling INTEGER NOT NULL DEFAULT 400")
            if "reserve_reason" not in columns:
                db.execute("ALTER TABLE quota ADD COLUMN reserve_reason TEXT")
            if "batch_limit" not in columns:
                db.execute("ALTER TABLE quota ADD COLUMN batch_limit INTEGER NOT NULL DEFAULT 50")

    @staticmethod
    def _check_migrated(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quota_migrated'").fetchone():
            raise QuotaError("legacy ledger migrated")

    def initialize(self, starts, ends, known_used):
        start, end = _time(starts), _time(ends)
        if start >= end or not isinstance(known_used, int) or isinstance(known_used, bool) or not 0 <= known_used <= 500:
            raise QuotaError("invalid verified quota window or usage")
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_migrated(db)
            if db.execute("SELECT 1 FROM quota").fetchone():
                raise QuotaError("ledger already initialized; reconciliation required")
            db.execute("INSERT INTO quota(id,starts,ends,used) VALUES(1,?,?,?)", (start.isoformat(), end.isoformat(), known_used))

    def reserve(self, now=None, *, max_ceiling=None, job=None):
        now = _time(now or datetime.now(timezone.utc))
        if max_ceiling is not None and (type(max_ceiling) is not int or not 0 <= max_ceiling <= 500):
            raise QuotaError('invalid ceiling')
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_migrated(db)
            row = db.execute("SELECT starts, ends, used, blocked_until, batch_used, batch_limit, approved_ceiling FROM quota WHERE id=1").fetchone()
            if not row:
                raise QuotaError("unknown quota window or usage")
            start, end, used, blocked, batch, batch_limit, ceiling = row
            if (any(type(x) is not int for x in (used, batch, batch_limit, ceiling))
                    or not 0 <= used <= 500 or not 0 <= batch <= used
                    or not 1 <= batch_limit <= 500 or batch > batch_limit
                    or ceiling not in (400, 500)):
                raise QuotaError('invalid quota state; reconciliation required')
            if max_ceiling is not None:
                ceiling = min(ceiling, max_ceiling)
            if not _time(start) <= now < _time(end):
                raise QuotaError("quota window unknown or expired")
            if blocked is not None and now < _time(blocked):
                raise QuotaError("provider requested backoff")
            if used >= ceiling or batch >= batch_limit:
                raise QuotaError("budget or batch exhausted")
            _reserve_job(db, job, start, now.isoformat())
            db.execute("UPDATE quota SET used=used+1, batch_used=batch_used+1 WHERE id=1")
            return used + 1

    def approve_next_batch(self, expected_used, amount, now=None):
        """Approve a bounded batch only against the current verified usage."""
        now = _time(now or datetime.now(timezone.utc))
        if any(not isinstance(v, int) or isinstance(v, bool) for v in (expected_used, amount)) or amount <= 0:
            raise QuotaError("invalid approval")
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_migrated(db)
            row = db.execute("SELECT starts, ends, used, blocked_until, batch_used, batch_limit, approved_ceiling FROM quota WHERE id=1").fetchone()
            if not row:
                raise QuotaError("unknown quota")
            start, end, used, blocked, batch, limit, ceiling = row
            if not _time(start) <= now < _time(end) or (blocked is not None and now < _time(blocked)):
                raise QuotaError("window or backoff blocks approval")
            if used != expected_used or batch != limit or amount > ceiling - used:
                raise QuotaError("usage changed, batch incomplete, or insufficient remaining budget")
            db.execute("UPDATE quota SET batch_used=0, batch_limit=? WHERE id=1", (amount,))

    def approve_reserve(self, expected_used, limit, reason, now=None):
        """Record explicit one-window reserve authorization without resetting usage."""
        now = _time(now or datetime.now(timezone.utc))
        if (type(expected_used) is not int or limit != 500 or type(limit) is not int
                or reason != "user-2026-11-27"):
            raise QuotaError("invalid reserve approval")
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_migrated(db)
            row = db.execute("SELECT starts, ends, used, blocked_until, approved_ceiling FROM quota WHERE id=1").fetchone()
            if not row:
                raise QuotaError("unknown quota")
            start, end, used, blocked, ceiling = row
            if (not _time(start) <= now < _time(end) or used != expected_used
                    or ceiling != 400 or (blocked is not None and now < _time(blocked))):
                raise QuotaError("window, usage or provider state changed")
            db.execute("UPDATE quota SET approved_ceiling=?, reserve_reason=? WHERE id=1", (limit, reason))

    def snapshot(self):
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT used, batch_used, batch_limit, blocked_until, approved_ceiling FROM quota WHERE id=1").fetchone()
        if not row:
            raise QuotaError("unknown quota window or usage")
        used, batch, limit, blocked, ceiling = row
        return {"used": used, "remaining": max(0, ceiling-used), "approved_ceiling": ceiling, "batch_remaining": max(0, limit-batch), "blocked": bool(blocked)}

    def block_until(self, until):
        until = _time(until).isoformat()
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_migrated(db)
            row = db.execute("SELECT blocked_until FROM quota WHERE id=1").fetchone()
            if not row:
                raise QuotaError("unknown quota")
            if not row[0] or _time(row[0]) < _time(until):
                db.execute("UPDATE quota SET blocked_until=? WHERE id=1", (until,))


def _time(value):
    try:
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError
        return value.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        raise QuotaError("timezone-aware quota timestamp required") from None

DEFAULT_REQUEST_LIMIT = 400


class RollingQuotaLedger:
    """A separately initialized, fail-closed 24-hour attempt ledger."""

    def __init__(self, path):
        self.path = str(path)

    def initialize_from_legacy(self, legacy_path, now=None):
        """Import verified legacy state and atomically fence the source ledger."""
        from pathlib import Path
        from datetime import timedelta
        now = _time(now or datetime.now(timezone.utc))
        source = Path(legacy_path).resolve()
        if source == Path(self.path).resolve() or not source.is_file():
            raise QuotaError('invalid legacy ledger')
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("ATTACH DATABASE ? AS legacy", (str(source),))
            if any(db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0].lower() != "delete" for schema in ("main", "legacy")):
                raise QuotaError("migration requires DELETE journal mode on both databases")
            db.execute("BEGIN IMMEDIATE")
            try:
                if db.execute("SELECT 1 FROM legacy.sqlite_master WHERE name='quota_migrated'").fetchone():
                    raise QuotaError('legacy ledger already migrated')
                row = db.execute('SELECT starts, ends, used, blocked_until FROM legacy.quota WHERE id=1').fetchone()
                if not row:
                    raise QuotaError('unknown legacy usage')
                start, end, used, blocked = row
                if not _time(start) <= now < _time(end) or type(used) is not int or not 0 <= used <= 500:
                    raise QuotaError('legacy state not verified')
                blocked = _time(blocked).isoformat() if blocked is not None else None
                if db.execute("SELECT 1 FROM main.sqlite_master WHERE name='rolling_meta'").fetchone():
                    raise QuotaError('ledger already initialized')
                db.execute('CREATE TABLE rolling_meta (id INTEGER PRIMARY KEY CHECK(id=1), last_time TEXT NOT NULL, blocked_until TEXT, logical_time TEXT NOT NULL, monotonic REAL NOT NULL)')
                db.execute('CREATE TABLE rolling_attempt (at TEXT NOT NULL)')
                db.execute('INSERT INTO rolling_meta VALUES (1, ?, ?, ?, ?)', (now.isoformat(), blocked, now.isoformat(), time.monotonic()))
                db.executemany('INSERT INTO rolling_attempt VALUES (?)', [(now.isoformat(),)] * used)
                db.execute('CREATE TABLE legacy.quota_migrated (id INTEGER PRIMARY KEY CHECK(id=1))')
                db.execute('INSERT INTO legacy.quota_migrated VALUES (1)')
            except sqlite3.Error as exc:
                raise QuotaError('invalid legacy or destination ledger') from exc

    def _state(self, db, now):
        from datetime import timedelta
        try:
            row = db.execute('SELECT last_time, blocked_until, logical_time, monotonic FROM rolling_meta WHERE id=1').fetchone()
            if not row or now < _time(row[0]):
                raise QuotaError('unknown state or clock rollback')
            last, blocked, logical, mono = row
            logical = _time(logical)
            if logical > _time(last) or type(mono) not in (int, float) or not math.isfinite(mono):
                raise QuotaError('invalid clock state')
            current_mono = time.monotonic()
            delta = min((now - _time(last)).total_seconds(), max(0, current_mono - mono))
            logical += timedelta(seconds=delta)
            raw_times = [r[0] for r in db.execute('SELECT at FROM rolling_attempt ORDER BY at')]
            times = [_time(raw) for raw in raw_times]
            if any(raw != value.isoformat() for raw, value in zip(raw_times, times)):
                raise QuotaError('noncanonical quota timestamp')
            if any(t > logical for t in times):
                raise QuotaError('future quota attempt')
            if blocked is not None:
                _time(blocked)
            db.execute('UPDATE rolling_meta SET last_time=?, logical_time=?, monotonic=? WHERE id=1', (now.isoformat(), logical.isoformat(), current_mono))
            db.execute('DELETE FROM rolling_attempt WHERE at<=?', ((logical - timedelta(hours=24)).isoformat(),))
            return blocked, [t for t in times if t > logical - timedelta(hours=24)], logical
        except (sqlite3.Error, TypeError, OverflowError) as exc:
            raise QuotaError('uninitialized or invalid rolling ledger') from exc

    def reserve(self, now=None, *, max_ceiling=DEFAULT_REQUEST_LIMIT, provider_limits_only=False, job=None):
        now = _time(now or datetime.now(timezone.utc))
        if type(max_ceiling) is not int or max_ceiling < 0:
            raise QuotaError('invalid ceiling')
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute('BEGIN IMMEDIATE')
            blocked, times, logical = self._state(db, now)
            if blocked is not None and logical < _time(blocked):
                raise QuotaError('provider requested backoff')
            if not provider_limits_only and len(times) >= max_ceiling:
                raise QuotaError('budget exhausted')
            if job is not None:
                from datetime import timedelta
                db.execute('CREATE TABLE IF NOT EXISTS job_attempt (job_key TEXT NOT NULL, window TEXT NOT NULL, at TEXT NOT NULL)')
                db.execute('DELETE FROM job_attempt WHERE window=? AND at<=?', ('rolling', (logical - timedelta(hours=24)).isoformat()))
                _reserve_job(db, job, 'rolling', logical.isoformat())
            db.execute('INSERT INTO rolling_attempt VALUES (?)', (logical.isoformat(),))
            return len(times) + 1

    def block_until(self, until):
        until = _time(until)
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                row = db.execute('SELECT blocked_until FROM rolling_meta WHERE id=1').fetchone()
                if not row:
                    raise QuotaError('unknown state')
                if row[0] is None or _time(row[0]) < until:
                    db.execute('UPDATE rolling_meta SET blocked_until=? WHERE id=1', (until.isoformat(),))
            except sqlite3.Error as exc:
                raise QuotaError('uninitialized ledger') from exc

    def snapshot(self, now=None, *, provider_limits_only=False, max_ceiling=DEFAULT_REQUEST_LIMIT):
        from datetime import timedelta
        if type(max_ceiling) is not int or max_ceiling <= 0:
            raise QuotaError('invalid ceiling')
        now = _time(now or datetime.now(timezone.utc))
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute('BEGIN IMMEDIATE')
            blocked, times, logical = self._state(db, now)
            delays = [timedelta(0)]
            if blocked is not None:
                delays.append(_time(blocked) - logical)
            if not provider_limits_only and len(times) >= max_ceiling:
                delays.append(times[len(times)-max_ceiling] + timedelta(hours=24) - logical)
            delay = min(max(delays), datetime.max.replace(tzinfo=timezone.utc) - now)
            next_time = now + delay
            return {'used': len(times), 'remaining': None if provider_limits_only else max(0, max_ceiling-len(times)),
                    'blocked': next_time > now, 'next_available_at': next_time.isoformat() if next_time > now else None}
