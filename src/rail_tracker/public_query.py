"""Indexed, snapshot-scoped viewport queries over the public schedule."""
from bisect import bisect_right
from collections import OrderedDict
from datetime import datetime, timezone
from threading import RLock

from .public_core import estimate_schedule

def journey_corridors(snapshot, journey_id):
    return {scope[0] for scope in snapshot.get('journey_scopes', {}).get(journey_id, [])}


def journey_in_corridor(snapshot, journey, corridor_id):
    scopes = journey_corridors(snapshot, journey.id)
    return corridor_id in scopes if journey.id in snapshot.get('journey_scopes', {}) else journey.corridor_id == corridor_id


def estimate_journey(catalog, journey, at, received_at, *, cancelled=False, stale=False, corridor_ids=None):
    """Return the active fragment and its estimate without bridging gaps."""
    fragments = (catalog.fragments_for_journey(journey, corridor_ids=corridor_ids) if corridor_ids else catalog.fragments_for_journey(journey)) if hasattr(catalog, 'fragments_for_journey') else [(journey, catalog.for_journey(journey))]
    estimates = [(bound, estimate_schedule(bound, geometry, at, received_at, cancelled=cancelled, stale=stale, include_corridor_binding=True)) for bound, geometry in fragments]
    located = [(bound, position) for bound, position in estimates if position.coordinates is not None]
    if located:
        bound, position = located[0]
        if any(other.coordinates != position.coordinates for _, other in located[1:]):
            return journey, position.model_copy(update={'coordinates': None, 'method': None, 'missing_reason': 'insufficient_geometry'})
        return bound, position
    if estimates:
        return journey, estimates[0][1]
    return journey, estimate_schedule(journey, None, at, received_at, cancelled=cancelled, stale=stale, include_corridor_binding=True)


class ViewportIndex:
    def __init__(self, snapshot, catalog):
        self.snapshot = snapshot
        self.catalog = catalog
        self.entries = []
        self.starts = []
        self.west = []
        self.lock = RLock()
        self.cache = OrderedDict()
        self.result_cache = OrderedDict()
        self.freshness_generation = 0
        now = datetime.now(timezone.utc).timestamp()
        receipts = [snapshot.get('journey_received_at', {}).get(j.id, snapshot['received_at']).timestamp() for j in snapshot['journeys']]
        transitions = [transition for receipt in receipts for transition in (receipt, receipt + 86400) if transition > now]
        self.cache_until = min(transitions, default=float('inf'))
        self.by_journey = {}
        for original in snapshot['journeys']:
            if hasattr(catalog, 'fragments_for_journey'):
                scopes = journey_corridors(snapshot, original.id)
                fragments = catalog.fragments_for_journey(original, corridor_ids=scopes) if scopes else catalog.fragments_for_journey(original)
            else:
                fragments = [(original, catalog.for_journey(original))]
            for journey, geometry in fragments:
                if geometry is None or not geometry.verified or not geometry.coordinates:
                    continue
                binding = journey.corridor_binding
                stops = [stop for stop in journey.stops if not binding or binding.start_sequence <= stop.sequence <= binding.end_sequence]
                moments = [t.timestamp() for stop in stops for t in (stop.arrival_utc, stop.departure_utc) if t is not None]
                if not moments:
                    continue
                xs = [p[0] for p in geometry.coordinates]
                ys = [p[1] for p in geometry.coordinates]
                idx = len(self.entries)
                self.entries.append((journey, geometry, min(moments), max(moments), min(xs), min(ys), max(xs), max(ys)))
                self.by_journey.setdefault(journey.id, []).append(idx)
                self.starts.append((min(moments), idx))
                self.west.append((min(xs), idx))
        self.starts.sort()
        self.west.sort()

    def query(self, bbox, at):
        key = (tuple(bbox), at.isoformat())
        with self.lock:
            if datetime.now(timezone.utc).timestamp() < self.cache_until:
                cached = self.result_cache.get(key)
                if cached is not None:
                    self.result_cache.move_to_end(key)
                    return cached
            else:
                self.result_cache.clear()
                if self.cache_until:
                    self.freshness_generation += 1
                self.cache_until = 0
            result = self._query(bbox, at)
            if self.cache_until:
                self.result_cache[key] = result
                while len(self.result_cache) > 64:
                    self.result_cache.popitem(last=False)
            return result

    def _query(self, bbox, at):
        west, south, east, north = bbox
        instant = at.timestamp()
        # Both sorted indexes are conservative; exact location is checked afterwards.
        temporal = {i for _, i in self.starts[:bisect_right(self.starts, (instant, len(self.entries)))]}
        spatial = {i for _, i in self.west[:bisect_right(self.west, (east, len(self.entries)))]}
        candidates = temporal & spatial
        candidate_ids = set()
        for i in candidates:
            j, _, start, end, x1, y1, x2, y2 = self.entries[i]
            if end >= instant and x2 >= west and y2 >= south and y1 <= north:
                candidate_ids.add(j.id)
        results = []
        self.last_candidate_count = 0
        for journey_id in candidate_ids:
            positions = []
            for i in self.by_journey[journey_id]:
                j, g, start, end, *_ = self.entries[i]
                if instant < start or instant > end:
                    continue
                self.last_candidate_count += 1
                received = self.snapshot.get('journey_received_at', {}).get(j.id, self.snapshot['received_at'])
                age = datetime.now(timezone.utc) - received
                stale = age.total_seconds() < 0 or age.total_seconds() >= 86400
                key = (i, at.isoformat(), stale)
                pos = self.cache.get(key)
                if pos is None:
                    pos = estimate_schedule(j, g, at, received, cancelled=j.id in self.snapshot.get('cancelled', []), stale=stale, include_corridor_binding=True)
                    self.cache[key] = pos
                    while len(self.cache) > 20000:
                        self.cache.popitem(last=False)
                else:
                    self.cache.move_to_end(key)
                if pos.coordinates is not None:
                    positions.append((j, pos))
            if not positions:
                continue
            j, pos = positions[0]
            # Conflicting overlapping fragments are ambiguous, never drawn as a line or marker.
            if any(other.coordinates != pos.coordinates for _, other in positions[1:]):
                continue
            if west <= pos.coordinates[0] <= east and south <= pos.coordinates[1] <= north:
                results.append((j, pos))
        return sorted(results, key=lambda pair: pair[0].id)
