"""Conservative durable reservations for a verified provider quota window."""
import sqlite3
from datetime import datetime, timezone


class QuotaError(RuntimeError):
    pass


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

    def initialize(self, starts, ends, known_used):
        start, end = _time(starts), _time(ends)
        if start >= end or not isinstance(known_used, int) or isinstance(known_used, bool) or not 0 <= known_used <= 500:
            raise QuotaError("invalid verified quota window or usage")
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM quota").fetchone():
                raise QuotaError("ledger already initialized; reconciliation required")
            db.execute("INSERT INTO quota(id,starts,ends,used) VALUES(1,?,?,?)", (start.isoformat(), end.isoformat(), known_used))

    def reserve(self, now=None, *, max_ceiling=None):
        now = _time(now or datetime.now(timezone.utc))
        if max_ceiling is not None and (type(max_ceiling) is not int or not 0 <= max_ceiling <= 500):
            raise QuotaError('invalid ceiling')
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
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
            if blocked and now < _time(blocked):
                raise QuotaError("provider requested backoff")
            if used >= ceiling or batch >= batch_limit:
                raise QuotaError("budget or batch exhausted")
            db.execute("UPDATE quota SET used=used+1, batch_used=batch_used+1 WHERE id=1")
            return used + 1

    def approve_next_batch(self, expected_used, amount, now=None):
        """Approve a bounded batch only against the current verified usage."""
        now = _time(now or datetime.now(timezone.utc))
        if any(not isinstance(v, int) or isinstance(v, bool) for v in (expected_used, amount)) or amount <= 0:
            raise QuotaError("invalid approval")
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT starts, ends, used, blocked_until, batch_used, batch_limit, approved_ceiling FROM quota WHERE id=1").fetchone()
            if not row:
                raise QuotaError("unknown quota")
            start, end, used, blocked, batch, limit, ceiling = row
            if not _time(start) <= now < _time(end) or (blocked and now < _time(blocked)):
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
            row = db.execute("SELECT starts, ends, used, blocked_until, approved_ceiling FROM quota WHERE id=1").fetchone()
            if not row:
                raise QuotaError("unknown quota")
            start, end, used, blocked, ceiling = row
            if (not _time(start) <= now < _time(end) or used != expected_used
                    or ceiling != 400 or (blocked and now < _time(blocked))):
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
