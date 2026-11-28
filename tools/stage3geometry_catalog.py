"""Build a fail-closed evidence catalogue from saved stage-2 and OSM data.

No network requests; station sequence alone does not prove a physical route.
"""
import hashlib
import json
from collections import Counter
from pathlib import Path
from build_rail_route import metres

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'geometry'
PRIVATE = ROOT / 'data/stage2/analysis_private.json'
OSM = ROOT / 'data/stage3raw/rail2.json'
COORDINATE = ROOT / 'data/stage2/cache/92464ed136474b9486f5cc14db2960f5.json'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find_station(obj, code):
    if isinstance(obj, dict):
        if obj.get('code') == code and 'lat' in obj and 'lng' in obj:
            yield obj
        for value in obj.values():
            yield from find_station(value, code)
    elif isinstance(obj, list):
        for value in obj:
            yield from find_station(value, code)


def classify_sequence(catalog, codes):
    """Return reference availability separately from unconfirmed journey assignment."""
    known_codes = {row['provider_code'] for row in catalog['stations']}
    if not isinstance(codes, (list, tuple)) or any(not isinstance(c, str) or c not in known_codes for c in codes):
        return {'reference_status': 'unavailable', 'journey_status': 'unavailable', 'reason': 'invalid_station_sequence'}
    for variant in catalog['sampled_station_sequences']:
        if variant['station_codes'] == list(codes):
            return {'reference_status': variant['status'], 'journey_status': 'unavailable', 'reason': 'journey_route_not_confirmed'}
    return {'reference_status': 'unavailable', 'journey_status': 'unavailable', 'reason': 'no_verified_geometry'}


def create_catalog():
    if sha(PRIVATE) != '6fea3a19501653bea206a0796794ba2748480c773ffe97a057cc2a70a3a6b34e':
        raise ValueError('accepted stage-2 evidence changed; new review required')
    if sha(OSM) != '3577c86615b25e86627c9fbdbd99f6a08c495879fdf0e96c3faf448a229c33fd':
        raise ValueError('OSM extract differs from the fixed candidate version')
    evidence, osm = read(PRIVATE), read(OSM)
    inventory = evidence['station_inventory']['ordered_stations']
    bindings = read(OUT / 'station_bindings.json')
    if [x['code'] for x in inventory] != [x['provider_code'] for x in bindings]:
        raise ValueError('bindings differ from accepted station inventory')
    nodes = {x['id']: x for x in osm['elements'] if x['type'] == 'node'}
    station_evidence = []
    for station, binding in zip(inventory, bindings):
        if station['title'] != binding['name']:
            raise ValueError('station title mismatch')
        row = {'provider_code': station['code'], 'provider_title': station['title'],
               'inventory_evidence': station['evidence']}
        if binding['osm_node_id'] is None:
            matches = list(find_station(read(COORDINATE), station['code']))
            if len(matches) != 1 or binding['provider_coordinates'] != [matches[0]['lng'], matches[0]['lat']]:
                raise ValueError('saved provider coordinate mismatch')
            row.update(coordinate_source='Yandex saved station lookup',
                       coordinate_evidence_sha256=sha(COORDINATE), osm_node_id=None)
        else:
            node = nodes[binding['osm_node_id']]
            tags = node.get('tags', {})
            if tags.get('train') != 'yes':
                raise ValueError('station point is not tagged train=yes')
            row.update(coordinate_source='OSM node', osm_node_id=node['id'],
                       osm_name=tags.get('name'), osm_railway=tags.get('railway'),
                       osm_old_name=tags.get('old_name'), osm_uic_ref=tags.get('uic_ref'))
        station_evidence.append(row)
    order = {x['code']: i for i, x in enumerate(inventory)}
    sequences = Counter()
    sequence_uids = {}
    sequence_samples = {}
    for thread in evidence['sampled_threads']:
        codes = tuple(s for s in thread['stations'] if s in order)
        sequences[codes] += 1
        sequence_uids.setdefault(codes, set()).add(thread['request']['uid'])
        sequence_samples.setdefault(codes, set()).add((thread['request']['uid'], thread['request']['date']))
    variants = []
    for codes, count in sorted(sequences.items()):
        indices = [order[x] for x in codes]
        if len(indices) < 2:
            reason = 'insufficient_corridor_stops_to_establish_route'
        elif len(set(indices)) != len(indices) or not (indices == sorted(indices) or indices == sorted(indices, reverse=True)):
            reason = 'nonmonotonic_or_repeated_station_sequence'
        else:
            reason = 'candidate_subpath_requires_review_and_route_confirmation'
        variants.append({'station_codes': list(codes), 'sample_count': count,
                         'sampled_uids': sorted(sequence_uids[codes]),
                         'sample_instances': [{'uid':uid,'request_date':day} for uid,day in sorted(sequence_samples[codes])],
                         'status': 'unavailable', 'reason': reason})
    gateway = evidence['gateway_probe']
    inspected = {item['uid'] for item in gateway['inspected_threads']}
    inspected_dates = {item['uid']:item['request_date'] for item in gateway['inspected_threads']}
    external = [{'uid': uid, 'status': 'unavailable',
                 'request_date': inspected_dates.get(uid),
                 'reason': 'no_corridor_stops_physical_path_not_proven' if uid in inspected else 'thread_not_inspected'}
                for uid in sorted(gateway['new_uid_candidates'])]
    schedule_uids = set()
    schedule_files = []
    for path in sorted((PRIVATE.parent/'cache').glob('*.json')):
        page = read(path)
        if not isinstance(page, dict) or not isinstance(page.get('schedule'), list):
            continue
        schedule_files.append((path.name, sha(path)))
        for event in page['schedule']:
            thread = event.get('thread') or {}
            if thread.get('uid'):
                schedule_uids.add(thread['uid'])
    inspected_uids = {t['request']['uid'] for t in evidence['sampled_threads']} | inspected
    external_uids = set(gateway['new_uid_candidates'])
    unresolved_uids = sorted(schedule_uids - inspected_uids - external_uids)
    schedule_set_sha = hashlib.sha256(json.dumps(schedule_files,separators=(',',':')).encode()).hexdigest()
    if schedule_set_sha != '23e2c96a4b4702dbb2550a2b2680aa5119dec3207353fcc17ab4290c39cf3770':
        raise ValueError('saved schedule corpus differs; a new catalogue and review are required')
    route = read(OUT / 'corridor.geojson')
    coords = route['geometry']['coordinates']
    cumulative = [0.0]
    for a, b in zip(coords, coords[1:]):
        cumulative.append(cumulative[-1] + metres(a, b))
    stations = {x['properties']['provider_code']:x['properties'] for x in read(OUT/'stations.geojson')['features']}
    subpaths = []
    for variant in variants:
        if variant['reason'] != 'candidate_subpath_requires_review_and_route_confirmation':
            continue
        start, end = (stations[variant['station_codes'][i]] for i in (0, -1))
        lo, hi = sorted((start['chainage_m'], end['chainage_m']))
        forward = [start['projected'] if start['chainage_m'] < end['chainage_m'] else end['projected']]
        forward += [point for point, distance in zip(coords, cumulative) if lo < distance < hi]
        forward += [end['projected'] if start['chainage_m'] < end['chainage_m'] else start['projected']]
        if start['chainage_m'] > end['chainage_m']:
            forward.reverse()
        digest = hashlib.sha256(json.dumps(forward, separators=(',', ':')).encode()).hexdigest()
        variant_id = hashlib.sha256(json.dumps(variant['station_codes'], separators=(',', ':')).encode()).hexdigest()[:16]
        variant['candidate_geometry_id'] = 'sample-' + variant_id
        subpaths.append({'type':'Feature', 'geometry':{'type':'LineString','coordinates':forward},
                         'properties':{'geometry_id':variant['candidate_geometry_id'],
                           'geometry_version':route['properties']['geometry_version'], 'sha256':digest,
                           'status':'candidate_not_verified', 'reviewed':False,
                           'parent_geometry_sha256':route['properties']['sha256'],
                           'station_codes':variant['station_codes']}})
    (OUT/'sampled_subpaths.geojson').write_text(json.dumps({'type':'FeatureCollection','features':subpaths},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    output = {'status': 'candidate_not_verified', 'calculation_available': False,
              'station_inventory_source_sha256': sha(PRIVATE), 'osm_extract_sha256': sha(OSM),
              'stations': station_evidence, 'sampled_thread_count': len(evidence['sampled_threads']),
              'sampled_station_sequences': variants, 'external_candidates': external,
              'saved_schedule_page_count': len(schedule_files), 'saved_schedule_set_sha256': schedule_set_sha,
              'uninspected_schedule_uids': [{'uid':uid,'status':'unavailable','reason':'thread_route_not_inspected'} for uid in unresolved_uids],
              'unknown_variant': {'status':'unavailable','reason':'no_verified_geometry'},
              'uninspected_station_journeys': {'status':'unavailable','reason':'thread_route_not_inspected'},
              'outside_corridor': {'status':'unavailable','reason':'outside_reviewed_reference'},
              'disclaimer':'Station sequences do not establish actual route or dispatch track; UID and date evidence does not authorise future instances; sampled data are not exhaustive.'}
    (OUT / 'catalog.json').write_text(json.dumps(output, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


if __name__ == '__main__':
    create_catalog()
