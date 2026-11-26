import math
from datetime import datetime, timezone


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def distance(a: list[float], b: list[float]) -> float:
    """Compute the great-circle length of a segment in metres."""
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371000 * math.asin(min(1, math.sqrt(h)))


def point(coords: list[list[float]], fraction: float) -> list[float]:
    """Interpolate by cumulative spherical segment length."""
    lengths = [distance(a, b) for a, b in zip(coords, coords[1:])]
    total = sum(lengths)
    if not total:
        return coords[0]
    target = max(0, min(1, fraction)) * total
    for (a, b), length in zip(zip(coords, coords[1:]), lengths):
        if target <= length and length:
            f = target / length
            return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f]
        target -= length
    return coords[-1]


def position(
    trip: dict, route: dict, observations: list[dict], now: datetime | None = None
) -> dict:
    """Estimate a position using a schedule and any confirmed station events."""
    now = now or datetime.now(timezone.utc)
    stops = trip["stops"]
    events = sorted(
        (
            o
            for o in observations
            if o["trip_id"] == trip["id"] and parse(o["time"]) <= now
        ),
        key=lambda o: (parse(o["time"]), o["stop_index"], o["kind"] == "departure"),
    )
    anchor = events[-1] if events else None
    delay = (
        (
            parse(anchor["time"]) - parse(stops[anchor["stop_index"]][anchor["kind"]])
        ).total_seconds()
        if anchor
        else 0
    )
    t = now.timestamp() - delay
    fraction = stops[0]["chainage"]
    for a, b in zip(stops, stops[1:]):
        start = parse(a["departure"]).timestamp()
        end = parse(b["arrival"]).timestamp()
        if t < start:
            fraction = a["chainage"]
            break
        if t < end:
            fraction = a["chainage"] + (b["chainage"] - a["chainage"]) * (t - start) / (
                end - start
            )
            break
        fraction = b["chainage"]
    capped = False
    if anchor and anchor["kind"] == "arrival":
        fraction = stops[anchor["stop_index"]]["chainage"]
    if anchor:
        idx = anchor["stop_index"]
        lower = stops[idx]["chainage"]
        upper = stops[min(idx + 1, len(stops) - 1)]["chainage"]
        capped = fraction >= upper and idx < len(stops) - 1
        fraction = max(lower, min(fraction, upper))
    age = (now - parse(anchor["time"])).total_seconds() if anchor else None
    return {
        "trip_id": trip["id"],
        "coordinates": point(route["coordinates"], fraction),
        "chainage": fraction,
        "kind": (
            "synthetic"
            if trip["source_id"] == "synthetic"
            or route.get("geometry_source") == "synthetic"
            or (anchor and anchor.get("source_id") == "synthetic")
            else "schedule_estimate"
        ),
        "method": "station_event_estimate" if anchor else "schedule_interpolation",
        "evidence": (
            (
                "synthetic_anchor"
                if anchor and anchor.get("source_id") == "synthetic"
                else "observed_anchor"
            )
            if anchor
            else "schedule"
        ),
        "uncertain": True,
        "confidence": "low",
        "capped_at_unconfirmed_station": capped,
        "stale": age is None or age > 3600,
        "anchor_time": anchor["time"] if anchor else None,
        "delay_seconds": delay,
        "calculated_at": now.isoformat(),
    }
