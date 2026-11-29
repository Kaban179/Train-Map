"""Conservative, explicitly sampled schedule-reference geometry candidates.

This assigns a reference line, not a physical track or an observed position.
"""
import hashlib
import json
from pathlib import Path

from .public_geometry import GeometryCatalog, coordinates_checksum
from .positioning import distance

ROOT = Path(__file__).resolve().parents[2]


def load_reference_catalog(root=ROOT):
    root = Path(root)
    def read(path):
        return json.loads(path.read_text(encoding='utf-8'))
    evidence = read(root / 'geometry/stage55_reference_candidates.json')
    paths = [root / 'geometry/corridor.geojson', root / 'geometry/stations.geojson']
    for path, key in zip(paths, ('source_geometry_sha256', 'station_file_sha256')):
        if hashlib.sha256(path.read_bytes()).hexdigest() != evidence[key]:
            raise ValueError('reference source changed')
    feature, station_file = map(read, paths)
    coords = feature['geometry']['coordinates']
    ids = list(map(str, feature['properties']['osm_node_ids']))
    nodes = dict(zip(ids, coords))
    length = sum(distance(a, b) for a, b in zip(coords, coords[1:]))
    points = {f['properties']['provider_code']: f['properties']['chainage_m'] for f in station_file['features'] if f['properties']['reviewed']}
    geometries, topology = [], {}
    for direction in ('forward', 'reverse'):
        points_ordered = coords if direction == 'forward' else list(reversed(coords))
        ids_ordered = ids if direction == 'forward' else list(reversed(ids))
        key = ('moscow-klin-reference-' + direction, evidence['version'])
        geometries.append(dict(id=key[0], version=key[1], coordinates=points_ordered,
            length_m=length, provenance='osm', license='ODbL-1.0',
            imported_at='2026-11-26T21:21:01Z', checksum=coordinates_checksum(points_ordered), verified=True))
        topology[key] = dict(ordered_nodes=ids_ordered, nodes=nodes, edges=evidence['source_edges'])
    return ReferenceCatalog(geometries, topology, points, evidence['variants'], length, evidence['version'])


class ReferenceCatalog(GeometryCatalog):
    def __init__(self, geometries, topology, stations, variants, length, version):
        super().__init__(geometries, topology=topology)
        self.stations, self.variants, self.length, self.version = stations, variants, length, version

    def _match(self, journey):
        if journey.corridor_id != 'moscow-klin':
            return None
        pattern = [s.station_id for s in journey.stops]
        matches = [v for v in self.variants if (v['corridor_id'], v['category'], v['stations']) ==
                   (journey.corridor_id, journey.category, pattern)]
        if len(matches) != 1 or any(s.kind != 'stop' for s in journey.stops):
            return None
        measures = [self.stations[x] for x in pattern]
        if len(set(measures)) != len(measures):
            return None
        if measures == sorted(measures):
            return 'forward', measures
        if measures == sorted(measures, reverse=True):
            return 'reverse', [self.length - m for m in measures]
        return None

    def bind_journey(self, journey):
        match = self._match(journey)
        if match is None or journey.geometry_id is not None:
            return journey
        direction, measures = match
        stops = [s.model_copy(update={'chainage_m': m}) for s, m in zip(journey.stops, measures)]
        return type(journey).model_validate({**journey.model_dump(), 'geometry_id': 'moscow-klin-reference-' + direction,
            'geometry_version': self.version, 'stops': stops})

    def for_journey(self, journey):
        match = self._match(journey)
        if not match:
            return None
        direction, measures = match
        if (journey.geometry_id, journey.geometry_version) != ('moscow-klin-reference-' + direction, self.version):
            return None
        if any(s.chainage_m is None or abs(s.chainage_m - m) > 1e-6 for s, m in zip(journey.stops, measures)):
            return None
        return self.get(journey.geometry_id, journey.geometry_version)


# Fields actually observed in the 80 locally saved thread responses. Unknown
# response extensions fail closed until reviewed; they may carry material status.
_THREAD_FIELDS = frozenset({
    'arrival_date', 'carrier', 'days', 'departure_date', 'except_days',
    'express_type', 'from', 'number', 'short_title', 'start_date', 'start_time',
    'stops', 'title', 'to', 'transport_subtype', 'transport_type', 'uid',
    'vehicle', 'cancelled',
})
_STOP_FIELDS = frozenset({'station', 'departure', 'arrival', 'duration', 'stop_time', 'platform', 'terminal'})
_STATION_FIELDS = frozenset({'type', 'title', 'short_title', 'popular_title', 'code', 'station_type', 'station_type_name', 'transport_type'})


def raw_response_allows_binding(raw, journey):
    """Fail closed on unreviewed extensions and a mismatch with normalized data.

    This detects unknown partial/diversion flags, not undisclosed upstream
    truncation: the provider must supply the complete thread response.
    """
    if not isinstance(raw, dict) or set(raw) - _THREAD_FIELDS:
        return False
    if raw.get('cancelled', False) is not False:
        return False
    if (raw.get('number'), raw.get('transport_type'), raw.get('start_date')) != (
            journey.train_number, journey.category, journey.service_date.isoformat()):
        return False
    if not isinstance(raw.get('uid'), str) or not raw['uid']:
        return False
    rows = raw.get('stops')
    if not isinstance(rows, list) or len(rows) != len(journey.stops):
        return False
    for row, call in zip(rows, journey.stops):
        if not isinstance(row, dict) or set(row) - _STOP_FIELDS:
            return False
        station = row.get('station')
        if not isinstance(station, dict) or set(station) - _STATION_FIELDS or station.get('code') != call.station_id:
            return False
    return True


def bind_thread(catalog, journey, raw):
    """Bind a normalized dated thread only after the raw-response guard."""
    return catalog.bind_journey(journey) if raw_response_allows_binding(raw, journey) else journey
