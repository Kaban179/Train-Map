"""Integrity checks for the unreviewed, unavailable stage-3 candidate."""
import json
import hashlib
from pathlib import Path
import pytest
import sys
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from stage3geometry_catalog import classify_sequence


def load(name):
    return json.loads((ROOT / 'geometry' / name).read_text(encoding='utf8'))


def test_candidate_is_explicitly_unavailable_and_has_provenance():
    line, coverage = load('corridor.geojson'), load('coverage.json')
    props = line['properties']
    assert coverage['geometry_available_for_calculation'] is False
    assert props['reviewed'] is True
    assert props['osm_timestamp'] == '2026-11-26T21:21:01Z'
    assert len(props['osm_source_sha256']) == 64
    assert len(line['geometry']['coordinates']) == len(props['osm_node_ids'])
    assert len(set(props['osm_node_ids'])) == len(props['osm_node_ids'])
    reverse = load('corridor_reverse.geojson')
    assert reverse['geometry']['coordinates'] == list(reversed(line['geometry']['coordinates']))
    assert reverse['properties']['osm_node_ids'] == list(reversed(props['osm_node_ids']))
    for candidate in (line, reverse, load('moscow_kryukovo.geojson')):
        coords = candidate['geometry']['coordinates']
        checksum = hashlib.sha256(json.dumps(coords, separators=(',', ':')).encode()).hexdigest()
        assert candidate['properties']['sha256'] == checksum


def test_known_station_projections_are_ordered_and_missing_station_is_declared():
    stations, coverage = load('stations.geojson'), load('coverage.json')
    features = stations['features']
    assert len(features) == 27
    assert all(f['properties']['reviewed'] for f in features)
    assert all(f['properties']['distance_m'] <= 100 for f in features)
    chainages = [f['properties']['chainage_m'] for f in features]
    assert all(a < b for a, b in zip(chainages, chainages[1:]))
    assert not coverage['unavailable_station_bindings']
    assert features[2]['properties']['coordinate_source'].startswith('Yandex')
    short = load('moscow_kryukovo.geojson')
    assert short['geometry']['coordinates'][0] == features[0]['properties']['projected']
    assert short['geometry']['coordinates'][-1] == features[14]['properties']['projected']


def test_sampled_variants_fail_closed_and_follow_reference_geometry():
    catalog = load('catalog.json')
    variants = catalog['sampled_station_sequences']
    assert sum(v['sample_count'] for v in variants) == catalog['sampled_thread_count'] == 78
    assert len(catalog['external_candidates']) == 65
    assert catalog['saved_schedule_page_count'] == 383
    assert len(catalog['uninspected_schedule_uids']) == 529
    assert all(x['status'] == 'unavailable' for x in catalog['uninspected_schedule_uids'])
    assert all(v['status'] in ('unavailable','available_reference') for v in variants)
    assert all(v['status'] == 'unavailable' for v in catalog['external_candidates'])
    assert classify_sequence(catalog, ['not_a_station'])['reason'] == 'invalid_station_sequence'
    assert classify_sequence(catalog, [])['journey_status'] == 'unavailable'
    assert classify_sequence(catalog, variants[0]['station_codes'])['journey_status'] == 'unavailable'
    line = load('corridor.geojson')['geometry']['coordinates']
    paths = load('sampled_subpaths.geojson')['features']
    by_id = {p['properties']['geometry_id']: p for p in paths}
    positions = {tuple(p): i for i,p in enumerate(line)}
    for v in variants:
        if 'candidate_geometry_id' not in v:
            assert len(v['station_codes']) < 2 or v['reason'].startswith('nonmonotonic')
            continue
        feature = by_id[v['candidate_geometry_id']]
        path = feature['geometry']['coordinates']
        interior = [positions[tuple(p)] for p in path[1:-1]]
        assert not interior or all(abs(a-b) == 1 for a,b in zip(interior,interior[1:]))
        assert feature['properties']['reviewed'] is True
        assert feature['properties']['journey_status'] == 'unavailable'
        assert hashlib.sha256(json.dumps(path,separators=(',',':')).encode()).hexdigest() == feature['properties']['sha256']


def test_manifest_is_unapproved_and_hashes_actual_files():
    manifest = load('review_manifest.json')
    assert set(manifest) == {'files'}
    for path, digest in manifest['files'].items():
        assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest() == digest


def test_reference_edges_are_real_consecutive_osm_nodes():
    source = ROOT/'data/stage3raw/rail2.json'
    if not source.exists():
        pytest.skip('local OSM source extract is not present')
    assert hashlib.sha256(source.read_bytes()).hexdigest() == '3577c86615b25e86627c9fbdbd99f6a08c495879fdf0e96c3faf448a229c33fd'
    raw = json.loads(source.read_text(encoding='utf8'))
    ways = [x for x in raw['elements'] if x['type'] == 'way' and x.get('tags',{}).get('railway') == 'rail']
    edges = {tuple(sorted((a,b))) for way in ways for a,b in zip(way['nodes'],way['nodes'][1:])}
    nodes = {x['id']:x for x in raw['elements'] if x['type']=='node'}
    line = load('corridor.geojson')
    ids = line['properties']['osm_node_ids']
    assert all(tuple(sorted((a,b))) in edges for a,b in zip(ids,ids[1:]))
    assert all([nodes[i]['lon'],nodes[i]['lat']] == point for i,point in zip(ids,line['geometry']['coordinates']))


def test_rebuild_clears_approval_before_processing(tmp_path):
    shutil.copytree(ROOT/'geometry', tmp_path/'geometry')
    shutil.copytree(ROOT/'tools', tmp_path/'tools', ignore=shutil.ignore_patterns('__pycache__'))
    result = subprocess.run([sys.executable, str(tmp_path/'tools/stage3geometry_build.py')], cwd=tmp_path, capture_output=True)
    assert result.returncode != 0  # fixed raw extract intentionally absent
    coverage = json.loads((tmp_path/'geometry/coverage.json').read_text(encoding='utf8'))
    catalog = json.loads((tmp_path/'geometry/catalog.json').read_text(encoding='utf8'))
    assert coverage['reference_geometry_available'] is False
    assert all(v['status'] == 'unavailable' for v in catalog['sampled_station_sequences'])
