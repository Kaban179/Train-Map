"""Offline geometry migration. Stop writers and drain API requests before execute."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from rail_tracker.public_config import load_corridors, load_geometry
from rail_tracker.public_store import plan_geometry_rebind, apply_geometry_rebind, consistent_backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--backup')
    args = parser.parse_args()
    if args.execute and not args.backup:
        parser.error('--execute requires --backup')
    catalogs = {c['id']: load_geometry(c) for c in load_corridors(args.config)}
    plan = plan_geometry_rebind(args.store, catalogs)
    result = {'mode': 'execute' if args.execute else 'dry-run', 'planned_snapshots': len(plan['changes']), 'reasons': plan['reasons']}
    if args.execute:
        consistent_backup(args.store, args.backup)
        result['applied_snapshots'] = apply_geometry_rebind(args.store, plan)
    print(json.dumps(result, ensure_ascii=False))

if __name__ == '__main__':
    main()
