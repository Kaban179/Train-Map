"""Collect a declared Yandex schedule batch into the isolated public store."""
import argparse
import json
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from rail_tracker.public_collector import ProductionLedger, collect
from rail_tracker.public_store import PublicStore
from rail_tracker.public_geometry import load_catalog
from rail_tracker.quota import QuotaLedger
from rail_tracker.schedule_probe import ProbeClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--groups', required=True, type=Path)
    parser.add_argument('--ledger', required=True, type=Path)
    parser.add_argument('--store', required=True, type=Path)
    parser.add_argument('--corridor', required=True)
    parser.add_argument('--timezone', required=True)
    parser.add_argument('--geometry-catalog', type=Path)
    args = parser.parse_args()
    if args.ledger.resolve() == args.store.resolve() or args.ledger.resolve() == (ROOT / 'data/stage2/quota.sqlite').resolve():
        parser.error('separate production ledger and public store required')
    if not args.ledger.is_file():
        parser.error('pre-initialized verified quota ledger required')
    key = os.environ.get('YANDEX_API_KEY')
    if not key:
        parser.error('YANDEX_API_KEY is required')
    # Suppress third-party request logging; credentials are never included in output.
    logging.getLogger('httpx').disabled = True
    logging.getLogger('httpcore').disabled = True
    try:
        groups = json.loads(args.groups.read_text(encoding='utf-8-sig'))
        client = ProbeClient(key, ProductionLedger(QuotaLedger(args.ledger)), live=True)
        catalog = load_catalog(args.geometry_catalog) if args.geometry_catalog else None
        revision = collect(client, PublicStore(args.store), groups, corridor_id=args.corridor, timezone_name=args.timezone, geometry_catalog=catalog)
    except Exception:
        print('Collection failed; accepted snapshot was not changed.', file=sys.stderr)
        return 1
    print(json.dumps({'revision': revision, 'coverage': 'partial', 'attempts': client.attempted}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
