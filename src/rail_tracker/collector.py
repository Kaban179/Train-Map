import argparse, json
from pathlib import Path
from datetime import datetime, timezone, timedelta
from . import database
from .sources import Source, JsonFileSource, SyntheticSource, demo


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    seed = sub.add_parser("seed")
    seed.add_argument("--demo", action="store_true", required=True)
    imp = sub.add_parser("import-json")
    imp.add_argument("file")
    yan = sub.add_parser("yandex-schedule")
    yan.add_argument("station")
    yan.add_argument("date", help="YYYY-MM-DD")
    args = parser.parse_args()
    if args.command == "yandex-schedule":
        from .config import YANDEX_KEY
        from .yandex import station_schedule

        print(
            json.dumps(
                station_schedule(YANDEX_KEY, args.station, args.date),
                ensure_ascii=False,
            )
        )
        return
    database.initialize()
    source: Source = (
        SyntheticSource() if args.command == "seed" else JsonFileSource(args.file)
    )
    batch = source.collect()
    database.import_batch(batch)
    print(
        "Imported",
        len(batch.routes),
        "routes,",
        len(batch.trips),
        "trips,",
        len(batch.observations),
        "events",
    )


if __name__ == "__main__":
    main()
