"""Pure schedule-only positioning. No source or database access."""
from datetime import datetime, timezone

from rail_tracker.contracts import Journey, RouteGeometry, PublicPositionSnapshot
from rail_tracker.positioning import distance


def estimate_schedule(journey: Journey, geometry: RouteGeometry | None, at: datetime,
                      received_at: datetime | None, *, cancelled: bool = False,
                      stale: bool = False, include_corridor_binding: bool = False) -> PublicPositionSnapshot:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError('at must be timezone-aware')
    at = at.astimezone(timezone.utc)
    binding = journey.corridor_binding if include_corridor_binding else None
    geometry_id = binding.geometry_id if binding else journey.geometry_id
    geometry_version = binding.geometry_version if binding else journey.geometry_version
    common = dict(journey_id=journey.id, geometry_id=geometry_id,
                  geometry_version=geometry_version, calculated_at=at,
                  schedule_revision=journey.schedule_revision if include_corridor_binding else None,
                  source='yandex', source_observed_at=None,
                  source_received_at=received_at, stale=stale)

    def missing(reason):
        return PublicPositionSnapshot(**common, coordinates=None, missing_reason=reason, method=None)

    if cancelled:
        return missing('cancelled')
    if stale:
        return missing('stale')
    if not geometry or not geometry.verified or (geometry.id, geometry.version) != (geometry_id, geometry_version):
        return missing('insufficient_geometry')
    stops = journey.stops
    if binding:
        stops = [stop.model_copy(update={'chainage_m': measure}) for stop, measure in zip((s for s in stops if binding.start_sequence <= s.sequence <= binding.end_sequence), binding.chainages_m)]
    if len(stops) < 2 or any(s.chainage_m is None or s.chainage_m > geometry.length_m for s in stops):
        return missing('no_schedule')
    chainage = None
    for stop in stops:
        if at == stop.arrival_utc or at == stop.departure_utc:
            chainage = stop.chainage_m
            break
        if stop.arrival_utc is not None and stop.departure_utc is not None and stop.arrival_utc <= at <= stop.departure_utc:
            chainage = stop.chainage_m
            break
    if chainage is None:
        for a, b in zip(stops, stops[1:]):
            if a.departure_utc is not None and b.arrival_utc is not None and a.departure_utc <= at <= b.arrival_utc:
                seconds = (b.arrival_utc - a.departure_utc).total_seconds()
                if seconds <= 0:
                    return missing('no_schedule')
                chainage = a.chainage_m + (b.chainage_m - a.chainage_m) * (at - a.departure_utc).total_seconds() / seconds
                break
    if chainage is None:
        return missing('outside_coverage')
    coords = geometry.coordinates
    lengths = [distance(a, b) for a, b in zip(coords, coords[1:])]
    total = sum(lengths)
    if total <= 0:
        return missing('insufficient_geometry')
    remaining = chainage / geometry.length_m * total
    result = coords[-1]
    for a, b, length in zip(coords, coords[1:], lengths):
        if remaining <= length and length > 0:
            fraction = remaining / length
            result = (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)
            break
        remaining -= length
    return PublicPositionSnapshot(**common, coordinates=result, missing_reason=None, method='schedule_estimate')
