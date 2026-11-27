"""Bounded diagnostic against the already approved quota window."""
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from rail_tracker.quota import QuotaLedger, QuotaError
from rail_tracker.schedule_probe import ProbeClient, ProbeError


class Capture(httpx.BaseTransport):
    def __init__(self, inner, records, key):
        self.inner, self.records, self.key = inner, records, key

    def handle_request(self, request):
        response = self.inner.handle_request(request)
        headers = {}
        for name, value in response.headers.items():
            if (name in {"date", "age", "cache-control"} or name.startswith("x-ratelimit-")) and self.key not in value and len(value) <= 256:
                headers[name] = value
        self.records.append({"status": response.status_code, "headers": headers})
        return response

    def close(self):
        self.inner.close()


def run(book, key, source, equal, transport_factory=httpx.HTTPTransport):
    initial = book.snapshot()
    records = []
    stop = "limit"
    for _ in range(min(500 - initial["used"], initial["remaining"], initial["batch_remaining"])):
        before = book.snapshot()
        if before["blocked"] or before["used"] >= 500:
            stop = "blocked_or_limit"
            break
        transport = Capture(transport_factory(), records, key)
        client = ProbeClient(key, book, transport=transport, live=True)
        try:
            client.request("nearest_stations", {"lat": f'{55.98 + before["used"] * 0.000001:.6f}', "lng": "37.17", "distance": 1, "transport_types": "train", "limit": 1, "format": "json"})
        except QuotaError:
            stop = "ledger_stopped"
            break
        except ProbeError:
            if not records or len(records) < client.attempted["S"]:
                stop = "network_or_invalid_response"
                break
            if records[-1]["status"] in (401, 403, 429) or book.snapshot()["blocked"]:
                stop = "source_blocked"
                break
            # No response on this attempt means a network failure.
            if len(records) != book.snapshot()["used"] - initial["used"]:
                stop = "network_failure"
                break
    return {"key_source": source, "env_matches_dotenv": equal, "initial_used": initial["used"], "quota": book.snapshot(), "responses": records, "stop": stop}


def main():
    env_key = os.environ.get("YANDEX_API_KEY")
    dot_key = None
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "YANDEX_API_KEY":
                dot_key = value.strip().strip("\"'")
                break
    key = env_key or dot_key
    if not key:
        raise ValueError("missing key")
    ledger_path = ROOT / "data/stage2/quota.sqlite"
    if not ledger_path.is_file():
        raise ValueError("missing ledger")
    result = run(QuotaLedger(ledger_path), key, "env" if env_key else ".env", env_key == dot_key if env_key and dot_key else None)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    (ROOT / "data/stage2/quota_limit_result.json").write_text(output, encoding="utf-8")
    print(output)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Diagnostic stopped; inspect local quota state") from None
