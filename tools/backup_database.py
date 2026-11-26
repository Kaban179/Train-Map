"""Create a consistent SQLite backup, including data in the active WAL."""
import argparse
from pathlib import Path
import sqlite3


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    if not args.source.is_file():
        parser.error("source database does not exist")
    if args.source.resolve() == args.destination.resolve() or args.destination.exists():
        parser.error("destination must be a new file distinct from source")
    source = sqlite3.connect(args.source.resolve().as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(args.destination)
    try:
        source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError("backup integrity check failed")
    finally:
        target.close()
        source.close()
    print("Consistent backup created; retain it outside the application volume")


if __name__ == "__main__":
    main()
