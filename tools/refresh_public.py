"""Plan or run a local, single-writer schedule refresh."""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from rail_tracker.public_config import load_corridors, load_geometry
from rail_tracker.public_scheduler import due_dates, groups_for_date


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timezone', default='Europe/Moscow')
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--loop', action='store_true')
    parser.add_argument('--interval-seconds', type=int, default=300)
    parser.add_argument('--ledger', type=Path)
    parser.add_argument('--store', type=Path)
    parser.add_argument('--state', type=Path)
    parser.add_argument('--geometry-catalog', type=Path)
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/corridors.json')
    parser.add_argument('--corridor', default='moscow-klin')
    args = parser.parse_args()
    if args.status:
        import sqlite3
        from rail_tracker.quota import RollingQuotaLedger
        if not args.ledger or not args.ledger.is_file() or not args.state or not args.state.is_file():
            parser.error('status requires existing ledger and state')
        quota = RollingQuotaLedger(args.ledger).snapshot()
        with sqlite3.connect(args.state.resolve().as_uri() + '?mode=ro', uri=True) as db:
            rows = db.execute('SELECT corridor, day, attempted, succeeded FROM slices ORDER BY corridor, day').fetchall()
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='slice_progress'").fetchone()
            progress = db.execute('SELECT corridor, day, stage, reason, next_attempt FROM slice_progress ORDER BY corridor, day').fetchall() if exists else []
        print(json.dumps({'quota': quota, 'slices': [dict(corridor=r[0], day=r[1], attempted=r[2], succeeded=bool(r[3])) for r in rows], 'progress': [dict(corridor=r[0], day=r[1], stage=r[2], reason=r[3], next_attempt=r[4]) for r in progress]}))
        return 0
    if args.interval_seconds < 60:
        parser.error('interval must be at least 60 seconds')
    corridors = load_corridors(args.config)
    if not args.execute:
        now = datetime.now(ZoneInfo('UTC'))
        groups = [{'corridor': c['id'], 'day': day.isoformat(), 'groups': groups_for_date(c, day)} for c in corridors for day in due_dates(c, now, set())]
        print(json.dumps({'slices': groups,
                          'note': 'Actual requests depend on cache, pages, threads and retries.'}))
        return 0
    if not all((args.ledger, args.store, args.state)):
        parser.error('execution requires ledger, store and state')
    if not args.ledger.is_file():
        parser.error('pre-initialized verified quota ledger required')
    lock_path = Path(str(args.state) + '.lock')
    if len({p.resolve() for p in (args.ledger, args.store, args.state, lock_path)}) != 4:
        parser.error('ledger, store and state must be separate files')
    if args.ledger.resolve() == (ROOT / 'data/stage2/quota.sqlite').resolve():
        parser.error('separate production ledger required')
    key = os.environ.get('YANDEX_API_KEY')
    if not key:
        parser.error('YANDEX_API_KEY is required')
    from rail_tracker.public_collector import ProductionLedger
    from rail_tracker.public_geometry import load_catalog
    from rail_tracker.public_bindings import load_reference_catalog
    from rail_tracker.public_scheduler import run_once
    from rail_tracker.public_store import PublicStore
    from rail_tracker.quota import RollingQuotaLedger
    from rail_tracker.schedule_probe import ProbeClient
    client = ProbeClient(key, ProductionLedger(RollingQuotaLedger(args.ledger)), live=True)
    store = PublicStore(args.store)
    def catalog_for(c):
        return load_catalog(args.geometry_catalog) if args.geometry_catalog else load_geometry(c)
    while True:
        try:
            result = run_once(args.state, client, store, corridors, catalog_for)
            print(json.dumps(result), flush=True)
        except Exception:
            print('Refresh failed; existing snapshot retained.', file=sys.stderr, flush=True)
            if not args.loop:
                return 1
        if not args.loop:
            return 1 if any(item['status'] == 'failed' for item in result) else 0
        time.sleep(args.interval_seconds)


if __name__ == '__main__':
    sys.exit(main())
