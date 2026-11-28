"""Summarize normalization of locally held dated responses without exporting them."""
import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from rail_tracker.public_normalize import normalize_thread


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cache', type=Path)
    parser.add_argument('--timezone', required=True)
    args = parser.parse_args()
    total = accepted = 0
    failures = Counter()
    for path in sorted(args.cache.glob('*.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            failures['invalid_json'] += 1
            continue
        if not isinstance(data, dict) or 'stops' not in data:
            continue
        total += 1
        try:
            normalize_thread(data, service_date=date.fromisoformat(data.get('start_date') or ''), origin_timezone=args.timezone, corridor_id='moscow-klin')
            accepted += 1
        except Exception:
            failures['rejected'] += 1
    print(json.dumps({'dated_thread_responses': total, 'accepted': accepted, 'failures': dict(failures), 'source_data_exported': False}, sort_keys=True))


if __name__ == '__main__':
    main()
