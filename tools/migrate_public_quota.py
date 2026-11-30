"""Migrate an active, verified legacy quota ledger and fence the legacy ledger atomically."""
import argparse
from rail_tracker.quota import QuotaError, RollingQuotaLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', help='Existing verified legacy SQLite ledger')
    parser.add_argument('destination', help='New rolling SQLite ledger')
    args = parser.parse_args()
    try:
        ledger = RollingQuotaLedger(args.destination)
        ledger.initialize_from_legacy(args.source)
        print(ledger.snapshot())
    except (QuotaError, OSError) as exc:
        parser.exit(1, f'Migration failed: {exc}\n')


if __name__ == '__main__':
    main()
