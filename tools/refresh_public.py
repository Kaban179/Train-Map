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
from rail_tracker.public_groups import plan_groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timezone', default='Europe/Moscow')
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--loop', action='store_true')
    parser.add_argument('--interval-seconds', type=int, default=300)
    parser.add_argument('--ledger', type=Path)
    parser.add_argument('--store', type=Path)
    parser.add_argument('--state', type=Path)
    parser.add_argument('--geometry-catalog', type=Path)
    parser.add_argument('--corridor', default='moscow-klin')
    args = parser.parse_args()
    if args.interval_seconds < 60:
        parser.error('interval must be at least 60 seconds')
    groups = plan_groups(datetime.now(ZoneInfo(args.timezone)).date())
    if not args.execute:
        print(json.dumps({'groups': groups, 'schedule_groups': len(groups),
                          'note': 'Actual requests depend on cache, pages, threads and retries.'}))
        return 0
    if not all((args.ledger, args.store, args.state)):
        parser.error('execution requires ledger, store and state')
    if not args.ledger.is_file():
        parser.error('pre-initialized verified quota ledger required')
    if len({p.resolve() for p in (args.ledger, args.store, args.state)}) != 3:
        parser.error('ledger, store and state must be separate files')
    if args.ledger.resolve() == (ROOT / 'data/stage2/quota.sqlite').resolve():
        parser.error('separate production ledger required')
    key = os.environ.get('YANDEX_API_KEY')
    if not key:
        parser.error('YANDEX_API_KEY is required')
    from rail_tracker.public_collector import ProductionLedger
    from rail_tracker.public_geometry import load_catalog
    from rail_tracker.public_bindings import load_reference_catalog
    from rail_tracker.public_runtime import refresh_once
    from rail_tracker.public_store import PublicStore
    from rail_tracker.quota import QuotaLedger
    from rail_tracker.schedule_probe import ProbeClient
    client = ProbeClient(key, ProductionLedger(QuotaLedger(args.ledger)), live=True)
    store = PublicStore(args.store)
    catalog = load_catalog(args.geometry_catalog) if args.geometry_catalog else load_reference_catalog()
    while True:
        try:
            result = refresh_once(args.state, client, store, corridor_id=args.corridor,
                                  timezone_name=args.timezone, geometry_catalog=catalog, interval_seconds=args.interval_seconds)
            print(json.dumps(result), flush=True)
        except Exception:
            print('Refresh failed; existing snapshot retained.', file=sys.stderr, flush=True)
            if not args.loop:
                return 1
        if not args.loop:
            return 0 if result['status'] in ('published', 'not_due') else 1
        time.sleep(min(60, args.interval_seconds))


if __name__ == '__main__':
    sys.exit(main())
