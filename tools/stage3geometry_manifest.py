"""Freeze/check candidate files for independent review; never grants approval."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ['geometry/corridor.geojson', 'geometry/corridor_reverse.geojson',
         'geometry/moscow_kryukovo.geojson', 'geometry/stations.geojson',
         'geometry/station_bindings.json', 'geometry/catalog.json',
         'geometry/sampled_subpaths.geojson', 'geometry/coverage.json',
         'geometry/inspection_scenes.json', 'tools/build_rail_route.py',
         'tools/stage3geometry_extract.py', 'tools/stage3geometry_build.py',
         'tools/stage3geometry_project.py', 'tools/stage3geometry_catalog.py',
         'tools/stage3geometry_scenes.py', 'tools/stage3geometry_manifest.py',
         'tests/test_stage3_geometry_candidate.py']
DEST = ROOT / 'geometry/review_manifest.json'


def current():
    return {'files':{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in FILES}}


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args=parser.parse_args()
    manifest=current()
    if args.check:
        if json.loads(DEST.read_text(encoding='utf8')) != manifest:
            raise SystemExit('Candidate changed; previous review does not apply')
    else:
        DEST.write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf8')
    print('candidate hashes match' if args.check else 'candidate hashes recorded; review remains pending')
