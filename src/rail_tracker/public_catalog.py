"""Validate and compose a versioned direction catalog."""
import hashlib
import json
from datetime import date
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from .public_segments import compose, bind_stops


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def verify_osm_segment(segment, root):
    """Check every segment node and edge against pinned local evidence."""
    proof = segment.get('proof')
    if not isinstance(proof, dict):
        raise ValueError('OSM proof required')
    sources = []
    for kind in ('geometry', 'edges'):
        entry = proof[kind]
        path = (root / entry['path']).resolve()
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']:
            raise ValueError('OSM evidence changed')
        sources.append(json.loads(path.read_text(encoding='utf-8-sig')))
    feature, evidence = sources
    source_nodes = {str(node): coord for node, coord in zip(feature['properties']['osm_node_ids'], feature['geometry']['coordinates'])}
    if any(source_nodes.get(node) != coord for node, coord in zip(segment['nodes'], segment['coordinates'])):
        raise ValueError('OSM node evidence mismatch')
    edges = {tuple(map(str, edge)) for edge in evidence['source_edges']}
    if any((a, b) not in edges and (b, a) not in edges for a, b in zip(segment['nodes'], segment['nodes'][1:])):
        raise ValueError('OSM edge evidence mismatch')


def load_catalog(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if data.get('schema_version') != 1 or not isinstance(data.get('revision'), str) or not data['revision']:
        raise ValueError('unsupported catalog')
    if data.get('checksum') != digest({k: v for k, v in data.items() if k != 'checksum'}):
        raise ValueError('catalog checksum mismatch')
    stations = data.get('stations')
    if not isinstance(stations, list):
        raise ValueError('stations required')
    ids, codes = set(), set()
    for station in stations:
        ident = station['id']
        if not isinstance(ident, str) or not ident or ident in ids:
            raise ValueError('duplicate station')
        ids.add(ident)
        for alias in station['codes']:
            code = (alias['namespace'], alias['code'])
            if not all(isinstance(x, str) and x for x in code) or code in codes:
                raise ValueError('ambiguous station code')
            codes.add(code)
    if not isinstance(data.get('jobs'), list):
        raise ValueError('jobs required')
    segments = {}
    node_coordinates = {}
    for segment in data.get('segments', []):
        key = (segment['id'], segment['version'])
        if key in segments or segment.get('source') not in ('fixture', 'osm'):
            raise ValueError('invalid or duplicate segment')
        if segment.get('checksum') != digest({k: v for k, v in segment.items() if k != 'checksum'}):
            raise ValueError('segment checksum mismatch')
        if segment['source'] == 'osm':
            verify_osm_segment(segment, Path(__file__).resolve().parents[2])
        segments[key] = segment
        compose(segments, [{'id': key[0], 'version': key[1]}])
        for node, coordinate in zip(segment['nodes'], segment['coordinates']):
            if not isinstance(node, str) or not node:
                raise ValueError('invalid node id')
            if node in node_coordinates and node_coordinates[node] != coordinate:
                raise ValueError('node coordinate conflict')
            node_coordinates[node] = coordinate
    paths = {}
    for path in data.get('paths', []):
        key = (path['id'], path['version'])
        if key in paths or not path.get('segments'):
            raise ValueError('invalid or duplicate path')
        result = compose(segments, path['segments'])
        calls = path.get('stops', [])
        if calls:
            if any(call.get('station_id') not in ids for call in calls):
                raise ValueError('unknown stop station')
            bound = bind_stops(result, calls)
            station_nodes = {s['id']: s.get('node_id') for s in stations}
            for stop in bound:
                expected = station_nodes[stop['station_id']]
                if expected is not None:
                    node_index = stop['fragment_node_index']
                    if node_index is None or expected != result['fragments'][stop['fragment']]['nodes'][node_index]:
                        raise ValueError('stop station does not match path')
        paths[key] = {'definition': path, **result}
    corridors = data.get('corridors')
    if not isinstance(corridors, list) or not corridors or len({c['id'] for c in corridors}) != len(corridors):
        raise ValueError('invalid corridors')
    for corridor in corridors:
        if any(tuple(path) not in paths for path in corridor['paths']):
            raise ValueError('unknown path')
    corridor_ids = {c['id'] for c in corridors}
    job_ids = set()
    for job in data['jobs']:
        if not isinstance(job.get('id'), str) or not job['id'] or job['id'] in job_ids:
            raise ValueError('invalid job id')
        job_ids.add(job['id'])
        if job.get('corridor_id') not in corridor_ids or type(job.get('budget')) is not int or job['budget'] < 0:
            raise ValueError('invalid job scope or budget')
        if not job.get('discovery_nodes') or not set(job['discovery_nodes']) <= ids:
            raise ValueError('invalid discovery scope')
        if job.get('source') not in ('fixture', 'yandex'):
            raise ValueError('unsupported job source')
        mode = job.get('date_mode', 'fixed')
        if mode not in ('fixed', 'rolling') or (mode == 'fixed' and not job.get('dates')) or (mode == 'rolling' and (job['source'] != 'yandex' or 'dates' in job)):
            raise ValueError('invalid date mode')
        if job['source'] == 'fixture' and set(job.get('payload_files', {})) != set(job['dates']):
            raise ValueError('invalid fixture payloads')
        try:
            ZoneInfo(job['timezone'])
            if job['source'] == 'fixture':
                receipt = datetime.fromisoformat(job['received_at'].replace('Z', '+00:00'))
                if receipt.tzinfo is None or receipt.utcoffset() is None:
                    raise ValueError('naive receipt')
            for value in job.get('dates', []):
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError('invalid date')
        except (KeyError, TypeError, ValueError):
            raise ValueError('invalid job time or timezone') from None
    return {'revision': data['revision'], 'segments': segments, 'paths': paths, 'corridors': corridors,
            'stations': stations, 'jobs': data['jobs']}


def reviewed_axis(path):
    """Convert the already validated OSM axis to the same segment vocabulary."""
    from .public_bindings import load_axis_catalog
    axis = load_axis_catalog(path)
    geometry = axis.geometries[(axis.policy['geometry_prefix'] + '-forward', axis.policy['version'])]
    import json
    from pathlib import Path
    feature = json.loads((Path(__file__).resolve().parents[2] / axis.policy['geometry_file']).read_text(encoding='utf-8'))
    segment = {'id': geometry.id, 'version': geometry.version, 'source': 'osm',
               'license': geometry.license, 'nodes': list(map(str, feature['properties']['osm_node_ids'])),
               'coordinates': [list(c) for c in geometry.coordinates],
               'proof': {'geometry': {'path': axis.policy['geometry_file'], 'sha256': axis.policy['source_sha256'][axis.policy['geometry_file']]},
                         'edges': {'path': axis.policy['evidence_file'], 'sha256': axis.policy['source_sha256'][axis.policy['evidence_file']]}}}
    segment['checksum'] = digest(segment)
    result = {'schema_version': 1, 'revision': geometry.version, 'segments': [segment],
            'paths': [{'id': geometry.id, 'version': geometry.version,
                       'segments': [{'id': geometry.id, 'version': geometry.version, 'direction': 1}],
                       'stops': [{'sequence': i, 'station_id': station, 'occurrence': 0, 'offset_m': measure}
                                 for i, (station, measure) in enumerate(axis.stations.items())]}],
            'corridors': [{'id': axis.policy['corridor_id'], 'paths': [[geometry.id, geometry.version]]}],
            'stations': [{'id': key, 'codes': [{'namespace': 'yandex', 'code': key}]} for key in axis.stations],
            'jobs': [],
            'station_chainages': axis.stations}
    result['checksum'] = digest(result)
    return result
