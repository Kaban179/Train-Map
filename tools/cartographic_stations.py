"""Build a cartographic layer from a Geofabrik OSM extract and Overpass JSON."""
import argparse, json, math
from pathlib import Path
import osmium

p = argparse.ArgumentParser()
p.add_argument('pbf'); p.add_argument('overpass'); p.add_argument('output')
a = p.parse_args()
features = []
def add(kind, oid, lon, lat, tags):
    railway = tags.get('railway')
    name = tags.get('name:ru') or tags.get('name')
    if railway not in ('station', 'halt') or not name or tags.get('station') in ('subway', 'light_rail') or tags.get('subway') == 'yes' or tags.get('train') == 'no' or tags.get('access') in ('private', 'no'):
        return
    terminal_names = {'Москва-Пассажирская', 'Москва-Пассажирская-Курская', 'Москва-Пассажирская-Казанская', 'Москва-Пассажирская-Ярославская', 'Москва-Пассажирская-Павелецкая', 'Москва-Пассажирская-Киевская', 'Москва-Пассажирская-Смоленская', 'Москва-Рижская', 'Санкт-Петербург-Главный', 'Тула-1-Курская', 'Калуга-1', 'Калуга-I', 'Рязань-1', 'Рязань-2', 'Владимир'}
    if name in terminal_names: railway = 'terminal'
    features.append({'type':'Feature','properties':{'osm_id':f'{kind}/{oid}','name':name,'kind':railway},'geometry':{'type':'Point','coordinates':[lon,lat]}})
for n in osmium.FileProcessor(a.pbf, osmium.osm.NODE).with_filter(osmium.filter.TagFilter(('railway', 'station'), ('railway', 'halt'))):
    if n.location.valid(): add('node', n.id, n.location.lon, n.location.lat, dict(n.tags))
overpass = json.loads(Path(a.overpass).read_text(encoding='utf-8-sig'))
for e in overpass['elements']:
    coord = e if e['type']=='node' else e.get('center',{})
    if 'lon' in coord: add(e['type'],e['id'],coord['lon'],coord['lat'],e.get('tags',{}))
# Collapse duplicate node/area representations with the same name within 200 m.
features.sort(key=lambda f:(f['properties']['osm_id'].split('/')[0] != 'node',f['properties']['osm_id']))
result=[]; grid={}
for f in features:
    lon,lat=f['geometry']['coordinates']; name=f['properties']['name'].casefold().strip(); x,y=round(lon*300),round(lat*300)
    duplicate=False
    for dx in (-1,0,1):
        for dy in (-1,0,1):
            for other in grid.get((name,x+dx,y+dy),[]):
                ox,oy=other['geometry']['coordinates']
                if math.hypot((lon-ox)*math.cos(math.radians(lat)),lat-oy)*111000 < 200: duplicate=True
    if not duplicate:
        result.append(f); grid.setdefault((name,x,y),[]).append(f)
Path(a.output).write_text(json.dumps({'type':'FeatureCollection','metadata':{'source':'OpenStreetMap via Geofabrik central-fed-district 2026-11-26 and supplied Overpass extract','license':'ODbL 1.0','copyright':'© OpenStreetMap contributors','overpass_timestamp':overpass.get('osm3s', {}).get('timestamp_osm_base'),'overpass_bbox':[53,29,60.1,40.5],'limitations':'PBF node-only outside Overpass bbox; OSM tagging and coverage vary'},'features':result},ensure_ascii=False,separators=(',',':')),encoding='utf-8')
print('features:',len(result),'station:',sum(f['properties']['kind']=='station' for f in result),'halt:',sum(f['properties']['kind']=='halt' for f in result))
