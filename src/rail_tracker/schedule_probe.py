"""Isolated source probe; quota reservations are consumed before each attempt."""
import json
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

from rail_tracker.quota import QuotaError

BASE = "https://api.rasp.yandex-net.ru/v3.0/"
ENDPOINTS = {"schedule", "thread", "stations_list", "nearest_stations"}
MAX_RESPONSE = 2_000_000


class ProbeError(RuntimeError):
    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class ProbeClient:
    def __init__(self, key, ledger, transport=None, *, live=False):
        if not key:
            raise ProbeError("missing API key")
        self._key = key
        self.ledger = ledger
        self.transport = transport
        self.live = live
        self.attempted = {"D": 0, "T": 0, "S": 0}

    def request(self, endpoint, params):
        transport = self.transport
        if not self.live and not isinstance(transport, httpx.MockTransport):
            raise ProbeError("live measurement requires explicit opt-in")
        if endpoint not in ENDPOINTS or any(str(k).lower() in {"apikey", "api_key", "key", "authorization"} for k in params):
            raise ProbeError("invalid endpoint or parameter")
        self.ledger.reserve()
        self.attempted[{"schedule": "D", "thread": "T", "stations_list": "S", "nearest_stations": "S"}[endpoint]] += 1
        try:
            with httpx.Client(verify=True, follow_redirects=False, trust_env=False, timeout=httpx.Timeout(10, connect=5), transport=transport) as client:
                with client.stream("GET", BASE + endpoint + "/", params=params, headers={"Authorization": self._key}) as response:
                    if response.status_code == 429:
                        until = _retry_after(response.headers.get("Retry-After"))
                        self.ledger.block_until(until)
                        raise ProbeError("rate limited; durable backoff recorded", status_code=429)
                    if response.status_code != 200:
                        if response.status_code in (401, 403):
                            self.ledger.block_until(datetime.max.replace(tzinfo=timezone.utc))
                        raise ProbeError("source refused request; manual review required", status_code=response.status_code)
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE:
                            raise ProbeError("response too large")
                    try:
                        data = json.loads(body)
                    except (ValueError, UnicodeError):
                        self.ledger.block_until(datetime.max.replace(tzinfo=timezone.utc))
                        raise ProbeError("invalid source response; manual review required") from None
                    if not isinstance(data, dict):
                        raise ProbeError("invalid source response")
                    return data
        except (httpx.HTTPError, ValueError):
            raise ProbeError("source request failed; manual review required") from None


def run_mock_measurement(client, stations, dates):
    """Run a bounded mock scenario; malformed pagination fails closed."""
    if not isinstance(client.transport, httpx.MockTransport):
        raise ProbeError("mock transport required")
    variants = set()
    patterns = set()
    for station in stations:
        for day in dates:
            for kind in ("train", "suburban"):
                for event in ("arrival", "departure"):
                    offset, expected_total = 0, None
                    while True:
                        result = client.request("schedule", {"station": station, "date": day, "transport_types": kind, "event": event, "limit": 100, "offset": offset, "format": "json"})
                        page, rows = result.get("pagination"), result.get("schedule")
                        if not isinstance(page, dict) or not isinstance(rows, list):
                            raise ProbeError("invalid pagination")
                        total, actual_offset, limit = page.get("total"), page.get("offset"), page.get("limit")
                        if any(type(x) is not int for x in (total, actual_offset, limit)) or total < 0 or actual_offset != offset or limit != 100 or len(rows) > limit or offset + len(rows) > total or (expected_total is not None and expected_total != total):
                            raise ProbeError("inconsistent pagination")
                        expected_total = total
                        for row in rows:
                            if not isinstance(row, dict) or not isinstance(row.get("thread"), dict) or not isinstance(row["thread"].get("uid"), str):
                                raise ProbeError("invalid schedule row")
                            variants.add((row["thread"]["uid"], day))
                        offset += len(rows)
                        if offset == total:
                            break
                        if not rows:
                            raise ProbeError("pagination made no progress")
    for uid, day in sorted(variants):
        result = client.request("thread", {"uid": uid, "date": day, "format": "json"})
        stops = result.get("stops")
        if not isinstance(stops, list):
            raise ProbeError("invalid stops")
        codes = []
        for stop in stops:
            if not isinstance(stop, dict) or not isinstance(stop.get("station"), dict) or not isinstance(stop["station"].get("code"), str):
                raise ProbeError("invalid stop")
            codes.append(stop["station"]["code"])
        patterns.add(tuple(codes))
    return {"measured_from_mock": True, "pagination_complete": True, "attempted": dict(client.attempted), "distinct_uid_dates": len(variants), "distinct_stop_patterns": len(patterns), "Q_cold": None, "Q_regular": None, "coverage_confirmed": False}


def _retry_after(value):
    now = datetime.now(timezone.utc)
    try:
        if value is None:
            raise ValueError
        if value.isdecimal():
            return now + timedelta(seconds=max(1, int(value)))
        result = parsedate_to_datetime(value)
        if result.tzinfo is None or result <= now:
            raise ValueError
        return result
    except (ValueError, TypeError, OverflowError):
        # Unknown delay requires manual reconciliation, never a short automatic retry.
        return datetime.max.replace(tzinfo=timezone.utc)
