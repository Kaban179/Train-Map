"""Rebuild the unreviewed OSM candidate using the fixed extract and bindings."""
import json
import hashlib
from pathlib import Path
from build_rail_route import build_route

RAW = Path('data/stage3raw/rail2.json')
OUT = Path('geometry')
# Rebuilding invalidates the reviewed reference before any candidate is written.
coverage_path = OUT / 'coverage.json'
if coverage_path.exists():
    coverage = json.loads(coverage_path.read_text(encoding='utf8'))
    coverage.update(status='candidate_not_verified', reference_geometry_available=False,
                    geometry_available_for_calculation=False, reason='Rebuilt candidate requires review')
    coverage.pop('visual_review', None)
    coverage_path.write_text(json.dumps(coverage,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
catalog_path = OUT / 'catalog.json'
if catalog_path.exists():
    catalog = json.loads(catalog_path.read_text(encoding='utf8'))
    catalog.update(status='candidate_not_verified', reference_geometry_available=False, calculation_available=False)
    for variant in catalog.get('sampled_station_sequences', []):
        if variant.get('candidate_geometry_id'):
            variant.update(status='unavailable', reason='candidate_subpath_requires_review_and_route_confirmation')
    for station in catalog.get('stations', []): station['reviewed'] = False
    catalog_path.write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
for name in ('corridor.geojson', 'corridor_reverse.geojson', 'moscow_kryukovo.geojson', 'stations.geojson', 'sampled_subpaths.geojson'):
    path = OUT / name
    if path.exists():
        data = json.loads(path.read_text(encoding='utf8'))
        features = data.get('features', [data])
        for feature in features:
            props = feature.setdefault('properties', {})
            props['reviewed'] = False
            props.pop('visual_review', None)
            if 'status' in props: props['status'] = 'candidate_not_verified'
            if 'geometry_reviewed' in props: props['geometry_reviewed'] = False
        path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
if hashlib.sha256(RAW.read_bytes()).hexdigest() != '3577c86615b25e86627c9fbdbd99f6a08c495879fdf0e96c3faf448a229c33fd':
    raise ValueError('OSM extract does not match the fixed candidate version')
doc = json.loads(RAW.read_text(encoding='utf8'))
nodes = {v['id']: v for v in doc['elements'] if v['type'] == 'node'}
bindings = json.loads((OUT / 'station_bindings.json').read_text(encoding='utf8'))
line = build_route(doc, [2016683768, 1994682642])
if line['properties']['sha256'] != '1c617dc702369e585aad55774c8d454ceac0d9663ee1c8b1615e94955e8f2209':
    raise ValueError('reference path changed; a new version and review are required')
line['properties'].update(osm_timestamp='2026-11-26T21:21:01Z',
    osm_source_url='https://download.geofabrik.de/russia/central-fed-district/central-fed-district-261126.osm.pbf',
    osm_source_sha256='5c5a8766ff704d046611c3a1f951d69627335631d69d63b5ef0f57187f4d8e36',
    status='candidate_not_verified', geometry_id='moscow-klin-reference',
    geometry_version='osm-20261126-candidate-1c617dc7')
(OUT / 'corridor.geojson').write_text(json.dumps(line, ensure_ascii=False), encoding='utf8')
reverse = json.loads(json.dumps(line))
reverse['geometry']['coordinates'].reverse()
reverse['properties']['osm_node_ids'].reverse()
reverse['properties']['geometry_id'] = 'klin-moscow-reference'
reverse['properties']['checkpoints'].reverse()
reverse['properties']['checkpoint_metres'] = [0.0, line['properties']['length_metres']]
reverse['properties']['checkpoint_fractions'] = [0.0, 1.0]
reverse['properties']['sha256'] = hashlib.sha256(json.dumps(reverse['geometry']['coordinates'], separators=(',', ':')).encode()).hexdigest()
(OUT / 'corridor_reverse.geojson').write_text(json.dumps(reverse, ensure_ascii=False), encoding='utf8')
features = []
for b in bindings:
    node = nodes.get(b['osm_node_id'])
    coordinates = [node['lon'], node['lat']] if node else b['provider_coordinates']
    properties = dict(b, reviewed=False)
    if node:
        properties['coordinate_source'] = 'OpenStreetMap node'
    features.append({'type':'Feature', 'geometry':{'type':'Point','coordinates':coordinates},
                     'properties':properties})
(OUT / 'stations.geojson').write_text(json.dumps({'type':'FeatureCollection','features':features},ensure_ascii=False),encoding='utf8')
from stage3geometry_project import project_and_build_subpath
project_and_build_subpath()
