"""Plan and run bounded personal-use schedule probes."""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, default=ROOT / "data/stage2/quota.sqlite")
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--known-used", type=int)
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "data/stage2/cache")
    parser.add_argument("--window-start")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    if args.live:
        return live(args, manifest)
    stations = manifest["stations"]
    dates = manifest["dates"]
    if not stations or not dates or any(not isinstance(s, str) or not s.strip() for s in stations):
        raise ValueError("manifest requires nonempty station codes and dates")
    dates = [date.fromisoformat(d).isoformat() for d in dates]
    if len(set(stations)) != len(stations) or len(set(dates)) != len(dates):
        raise ValueError("duplicate station or date")
    result = {
        "mode": "offline_plan",
        "policy_blocked": False,
        "coverage_confirmed": False,
        "stations": stations,
        "dates": dates,
        "schedule_combinations": len(stations) * len(dates) * 4,
        "parameters": {"transport_types": ["train", "suburban"], "events": ["arrival", "departure"], "limit": 100},
        "pagination_complete": None,
        "D": None, "T": None, "S": None, "Q_cold": None, "Q_regular": None,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


def live(args, manifest, transport=None):
    from rail_tracker.quota import QuotaLedger
    from rail_tracker.schedule_probe import ProbeClient

    if args.ledger.resolve() != (ROOT / "data/stage2/quota.sqlite").resolve():
        raise ValueError("invalid ledger path")
    if not args.cache_dir.resolve().is_relative_to((ROOT / "data/stage2/cache").resolve()):
        raise ValueError("invalid cache path")
    requests = manifest["requests"]
    if not isinstance(requests, list) or not 1 <= len(requests) <= 50:
        raise ValueError("invalid batch")
    for item in requests:
        if not isinstance(item, dict) or set(item) != {"endpoint", "params"} or item["endpoint"] not in {"schedule", "thread", "nearest_stations"} or not isinstance(item["params"], dict):
            raise ValueError("invalid request")
    key = os.environ.get("YANDEX_API_KEY")
    if not key and (ROOT / ".env").exists():
        for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "YANDEX_API_KEY":
                key = value.strip().strip("\"'")
                break
    if not key:
        raise ValueError("missing key")
    forbidden = {"apikey", "api_key", "key", "authorization", "token", "access_token"}
    for item in requests:
        for name, value in item["params"].items():
            if not isinstance(name, str) or name.lower() in forbidden or not isinstance(value, (str, int, float)) or isinstance(value, bool) or key in str(value):
                raise ValueError("invalid parameter")
    args.ledger.parent.mkdir(parents=True, exist_ok=True)
    book = QuotaLedger(args.ledger)
    if args.initialize:
        if args.known_used != 0:
            raise ValueError("initialization requires known usage zero")
        start = datetime.now(timezone.utc)
        book.initialize(start, start + timedelta(hours=24), 0)
    elif args.known_used is not None:
        raise ValueError("known usage requires initialization")
    client = ProbeClient(key, book, transport=transport, live=True)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    import tempfile
    import uuid
    summary = {"attempted": client.attempted, "completed": 0, "total": len(requests), "pages": [], "complete": False, "coverage_confirmed": False}
    try:
        for item in requests:
            result = client.request(item["endpoint"], item["params"])
            # Refuse to persist any response containing the credential.
            encoded = json.dumps(result, ensure_ascii=False)
            if key in encoded:
                raise ValueError("unsafe response")
            name = uuid.uuid4().hex + ".json"
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.cache_dir, delete=False) as temp:
                    temp_name = temp.name
                    temp.write(encoded)
                os.replace(temp_name, args.cache_dir / name)
            finally:
                if temp_name and os.path.exists(temp_name):
                    os.unlink(temp_name)
            page = result.get("pagination")
            rows = result.get("schedule")
            metadata = {"cache": name, "endpoint": item["endpoint"], "total": None, "offset": None, "limit": None, "rows": None, "completed": None}
            if isinstance(page, dict) and isinstance(rows, list):
                total, offset, limit = (page.get(k) for k in ("total", "offset", "limit"))
                if all(type(x) is int and x >= 0 for x in (total, offset, limit)) and limit > 0 and len(rows) <= limit and offset + len(rows) <= total:
                    metadata.update(total=total, offset=offset, limit=limit, rows=len(rows), completed=offset + len(rows) == total)
            summary["pages"].append(metadata)
            summary["completed"] += 1
        summary["complete"] = True
    finally:
        summary["quota"] = book.snapshot()
        summary["partial_pages"] = any(p["completed"] is False or (p["endpoint"] == "schedule" and p["completed"] is None) for p in summary["pages"])
        print(json.dumps(summary, ensure_ascii=False))



if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Probe stopped; check manifest, quota, or source status") from None
