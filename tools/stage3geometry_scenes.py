"""Generate OSM-only inspection targets; these are not review verdicts."""
import json
from collections import defaultdict
from pathlib import Path
from build_rail_route import EXCLUDED_SERVICE, metres

ROOT = Path(__file__).resolve().parents[1]
raw = json.loads((ROOT/'data/stage3raw/rail2.json').read_text(encoding='utf8'))
route = json.loads((ROOT/'geometry/corridor.geojson').read_text(encoding='utf8'))
nodes = {v['id']:v for v in raw['elements'] if v['type']=='node'}
edges = defaultdict(list)
for w in raw['elements']:
    t = w.get('tags', {})
    if w['type'] != 'way' or t.get('railway') != 'rail' or t.get('service') in EXCLUDED_SERVICE or t.get('access') == 'no' or any(k in t for k in ('construction','disused:railway','abandoned:railway')):
        continue
    for a,b in zip(w['nodes'],w['nodes'][1:]):
        edges[a].append((b,w)); edges[b].append((a,w))
ids = route['properties']['osm_node_ids']
coords = route['geometry']['coordinates']
chain = [0.0]
for a,b in zip(coords,coords[1:]):
    chain.append(chain[-1]+metres(a,b))

scenes = []
for i, node_id in enumerate(ids):
    ways = {w['id']:w for _,w in edges[node_id]}
    neighbours = {n for n,_ in edges[node_id]}
    tags = [{k:w.get('tags',{}).get(k) for k in ('railway','bridge','tunnel','layer','usage','service') if k in w.get('tags',{})} | {'way_id': wid} for wid,w in ways.items()]
    structures = [w for w in ways.values() if w.get('tags',{}).get('bridge') not in (None,'no') or w.get('tags',{}).get('tunnel') not in (None,'no')]
    kinds = (['endpoint'] if i in (0,len(ids)-1) else []) + (['junction'] if len(neighbours)>2 else []) + (['bridge_or_tunnel'] if structures else [])
    if kinds:
        scenes.append({'kinds':kinds, 'node_id':node_id, 'coordinates':coords[i],
                       'chainage_m':round(chain[i],2), 'degree':len(neighbours), 'ways':tags})

# Spatially separated samples of nearby distinct, non-connected graph tracks.
route_ids = set(ids)
last = -5000.0
for i,node_id in enumerate(ids):
    if chain[i]-last < 5000:
        continue
    p=coords[i]; best=None
    for other in edges:
        if other in route_ids or abs(nodes[other]['lat']-p[1]) > .0006 or abs(nodes[other]['lon']-p[0]) > .001:
            continue
        distance=metres(p,(nodes[other]['lon'],nodes[other]['lat']))
        if 5 <= distance <= 50 and (best is None or distance < best[0]):
            best=(distance,other)
    if best:
        distance,other=best
        scenes.append({'kinds':['parallel_track_sample'], 'node_id':node_id, 'coordinates':p,
                       'chainage_m':round(chain[i],2), 'other_node_id':other,
                       'other_coordinates':[nodes[other]['lon'],nodes[other]['lat']],
                       'distance_m':round(distance,2), 'other_way_ids':sorted({w['id'] for _,w in edges[other]})})
        last=chain[i]
(ROOT/'geometry/inspection_scenes.json').write_text(json.dumps({'status':'not_reviewed','source':'OSM',
    'geometry_sha256':route['properties']['sha256'], 'scenes':scenes},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
