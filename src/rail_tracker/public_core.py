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
    from .public_segments import compose, bind_stops, estimate_composite
    coords = [list(c) for c in geometry.coordinates]
    total = sum(distance(a, b) for a, b in zip(coords, coords[1:]))
    if total <= 0 or geometry.length_m <= 0:
        return missing('insufficient_geometry')
    key = (geometry.id, geometry.version)
    segment = {'nodes': [str(i) for i in range(len(coords))], 'coordinates': coords}
    path = compose({key: segment}, [{'id': key[0], 'version': key[1]}])
    calls = [{'sequence': i, 'station_id': stop.station_id, 'occurrence': 0,
              'offset_m': stop.chainage_m / geometry.length_m * total,
              'arrival_utc': stop.arrival_utc, 'departure_utc': stop.departure_utc}
             for i, stop in enumerate(stops)]
    try:
        position = estimate_composite(path, bind_stops(path, calls), at)
    except ValueError:
        return missing('insufficient_geometry')
    if position['coordinates'] is None:
        return missing(position['reason'])
    return PublicPositionSnapshot(**common, coordinates=position['coordinates'], missing_reason=None, method='schedule_estimate')
