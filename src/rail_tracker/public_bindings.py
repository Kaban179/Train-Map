"""Conservative, explicitly sampled schedule-reference geometry candidates.

This assigns a reference line, not a physical track or an observed position.
"""
import hashlib
import json
import math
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
        if any(s.chainage_m is None or not math.isfinite(s.chainage_m) or abs(s.chainage_m - m) > 1e-6 for s, m in zip(journey.stops, measures)):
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


def load_axis_catalog(path, root=ROOT):
    """Load a reviewed schedule reference axis, with pinned evidence."""
    root = Path(root).resolve()
    policy = json.loads(Path(path).read_text(encoding='utf-8'))
    required = {'corridor_id', 'geometry_prefix', 'version', 'geometry_file', 'stations_file', 'evidence_file', 'source_sha256', 'stations', 'segments', 'imported_at', 'legacy_reference'}
    if set(policy) != required or not all(isinstance(policy[k], str) and policy[k] for k in ('corridor_id', 'geometry_prefix', 'version')):
        raise ValueError('invalid axis policy')
    if not isinstance(policy['imported_at'], str) or type(policy['legacy_reference']) is not bool:
        raise ValueError('invalid axis metadata')
    sources = {}
    for key in ('geometry_file', 'stations_file', 'evidence_file'):
        name = policy[key]
        if not isinstance(name, str) or name not in policy['source_sha256']:
            raise ValueError('invalid source')
        source = (root / name).resolve()
        if not source.is_relative_to(root) or hashlib.sha256(source.read_bytes()).hexdigest() != policy['source_sha256'][name]:
            raise ValueError('reference source changed')
        sources[key] = json.loads(source.read_text(encoding='utf-8'))
    if set(policy['source_sha256']) != {policy[k] for k in ('geometry_file', 'stations_file', 'evidence_file')}:
        raise ValueError('invalid source set')
    stations = policy['stations']
    actual = [{'station_id': x['properties']['provider_code'], 'chainage_m': x['properties']['chainage_m']} for x in sources['stations_file']['features'] if x['properties']['reviewed']]
    if stations != actual or len(stations) < 2 or any(set(x) != {'station_id', 'chainage_m'} for x in stations):
        raise ValueError('station evidence mismatch')
    codes = [x['station_id'] for x in stations]
    measures = [x['chainage_m'] for x in stations]
    if len(set(codes)) != len(codes) or any(not isinstance(x, str) or not x for x in codes) or any(type(x) not in (int, float) or not math.isfinite(x) for x in measures) or any(a >= b for a, b in zip(measures, measures[1:])):
        raise ValueError('ambiguous station mapping')
    if policy['segments'] != [list(pair) for pair in zip(codes, codes[1:])]:
        raise ValueError('unreviewed station segment')
    feature, evidence = sources['geometry_file'], sources['evidence_file']
    coords = feature['geometry']['coordinates']
    ids = list(map(str, feature['properties']['osm_node_ids']))
    # Compose the validated axis through the shared segment mechanism.
    from .public_segments import compose
    key = ('reviewed-axis', policy['version'])
    composed = compose({key: {'nodes': ids, 'coordinates': coords}},
                       [{'id': key[0], 'version': key[1]}])
    if not composed['complete']:
        raise ValueError('incomplete reviewed axis')
    ids = composed['fragments'][0]['nodes']
    coords = composed['fragments'][0]['coordinates']
    nodes = dict(zip(ids, coords))
    length = sum(distance(a, b) for a, b in zip(coords, coords[1:]))
    if measures[0] < 0 or measures[-1] > length or len(ids) != len(nodes):
        raise ValueError('invalid axis measures')
    geometries, topology = [], {}
    for direction in ('forward', 'reverse'):
        ordered_coords = coords if direction == 'forward' else list(reversed(coords))
        ordered_ids = ids if direction == 'forward' else list(reversed(ids))
        key = (policy['geometry_prefix'] + '-' + direction, policy['version'])
        geometries.append(dict(id=key[0], version=key[1], coordinates=ordered_coords, length_m=length, provenance='osm', license='ODbL-1.0', imported_at=policy['imported_at'], checksum=coordinates_checksum(ordered_coords), verified=True))
        topology[key] = dict(ordered_nodes=ordered_ids, nodes=nodes, edges=evidence['source_edges'])
    legacy = load_reference_catalog(root) if policy['legacy_reference'] else None
    return AxisCatalog(geometries, topology, dict(zip(codes, measures)), length, policy, legacy)


class AxisCatalog(GeometryCatalog):
    def __init__(self, geometries, topology, stations, length, policy, legacy=None):
        super().__init__(geometries, topology=topology)
        self.stations, self.length, self.policy, self.legacy = stations, length, policy, legacy

    def get(self, geometry_id, version):
        return super().get(geometry_id, version) or (self.legacy.get(geometry_id, version) if self.legacy else None)

    def _match(self, journey):
        if journey.corridor_id != self.policy['corridor_id'] or any(s.kind != 'stop' for s in journey.stops):
            return None
        pattern = [s.station_id for s in journey.stops]
        if len(set(pattern)) != len(pattern):
            return None
        indexes = [i for i, code in enumerate(pattern) if code in self.stations]
        if len(indexes) < 2 or indexes != list(range(indexes[0], indexes[-1] + 1)):
            return None
        measures = [self.stations[pattern[i]] for i in indexes]
        if all(a < b for a, b in zip(measures, measures[1:])):
            direction = 'forward'
        elif all(a > b for a, b in zip(measures, measures[1:])):
            direction = 'reverse'
            measures = [self.length - x for x in measures]
        else:
            return None
        return indexes, measures, self.policy['geometry_prefix'] + '-' + direction

    def bind_journey(self, journey):
        match = self._match(journey)
        if match is None or journey.geometry_id is not None or journey.corridor_binding is not None:
            return journey
        indexes, measures, geometry_id = match
        data = journey.model_dump()
        if len(indexes) == len(journey.stops):
            data.update(geometry_id=geometry_id, geometry_version=self.policy['version'])
            for i, measure in zip(indexes, measures):
                data['stops'][i]['chainage_m'] = measure
        else:
            data['corridor_binding'] = dict(geometry_id=geometry_id, geometry_version=self.policy['version'], start_sequence=journey.stops[indexes[0]].sequence, end_sequence=journey.stops[indexes[-1]].sequence, chainages_m=measures)
        return type(journey).model_validate(data)

    def for_journey(self, journey):
        if self.legacy and journey.corridor_binding is None and (journey.geometry_id, journey.geometry_version) in self.legacy.geometries:
            return self.legacy.for_journey(journey)
        match = self._match(journey)
        if not match:
            return None
        indexes, measures, geometry_id = match
        key = (geometry_id, self.policy['version'])
        if len(indexes) == len(journey.stops):
            if journey.corridor_binding is not None or (journey.geometry_id, journey.geometry_version) != key or any(s.chainage_m is None or not math.isfinite(s.chainage_m) or abs(s.chainage_m - m) > 1e-6 for s, m in zip(journey.stops, measures)):
                return None
        else:
            b = journey.corridor_binding
            if b is None or (b.geometry_id, b.geometry_version) != key or (b.start_sequence, b.end_sequence) != (journey.stops[indexes[0]].sequence, journey.stops[indexes[-1]].sequence) or len(b.chainages_m) != len(measures) or any(not math.isfinite(a) or abs(a-b) > 1e-6 for a, b in zip(b.chainages_m, measures)):
                return None
        return self.get(*key)
