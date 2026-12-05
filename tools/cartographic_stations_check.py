"""Check route stop positions against the independent cartographic layer."""
import json, math
from pathlib import Path

def load(p): return json.loads(Path(p).read_text(encoding='utf-8'))
f=load('frontend/src/cartographic-stations.json')['features']
report={'feature_count':len(f),'route_checks':{},'method':'Each OSM route stop_position is compared to station/halt points within 350 m; exact names checked after normalizing ё. Distance-only matches require review.', 'visual':'Coordinator inspected light/dark map and old Фроловское interaction on 2026-12-05.'}
for path in ('data/stage3raw/route-stops.json','data/stage3raw/mck-stops.json'):
 elements=load(path)['elements']
 for r in (e for e in elements if e['type']=='relation'):
  ids={m['ref'] for m in r['members'] if m['type']=='node' and m['role'].startswith('stop')}
  stops=[e for e in elements if e['type']=='node' and e['id'] in ids];missing=[];names=[]
  for stop in stops:
   lon,lat=stop['lon'],stop['lat'];name=stop.get('tags',{}).get('name','').casefold().replace('ё','е')
   candidates=[x for x in f if math.hypot((lon-x['geometry']['coordinates'][0])*math.cos(math.radians(lat)),lat-x['geometry']['coordinates'][1])*111000<350]
   if not candidates: missing.append(name)
   elif not any(x['properties']['name'].casefold().replace('ё','е')==name for x in candidates):names.append(name)
  report['route_checks'][str(r['id'])]={'stops':len(stops),'missing_within_350m':missing,'name_mismatches':names}
# Every eligible object from the bounded nwr extract must survive as itself or
# as a same-named representative within the generator's 200 m dedup radius.
raw=load('data/stage3raw/all-stations.json')['elements']; eligible=[]; missed=[]
for e in raw:
 t=e.get('tags',{}); name=t.get('name:ru') or t.get('name'); point=e if e['type']=='node' else e.get('center',{})
 if t.get('railway') not in ('station','halt') or not name or t.get('station') in ('subway','light_rail') or t.get('subway')=='yes' or t.get('train')=='no' or t.get('access') in ('private','no') or 'lon' not in point: continue
 eligible.append(e);lon,lat=point['lon'],point['lat']
 if not any(z['properties']['name'].casefold().strip()==name.casefold().strip() and math.hypot((lon-z['geometry']['coordinates'][0])*math.cos(math.radians(lat)),lat-z['geometry']['coordinates'][1])*111000<200 for z in f): missed.append(f"{e['type']}/{e['id']}")
report['bounded_input']={'source_objects':len(raw),'eligible':len(eligible),'missing_after_dedup':missed,'bbox':[53,29,60.1,40.5],'timestamp_osm_base':'2026-12-05T11:09:57Z'}
main='Крюково|Клин|Тверь|Лихославль|Спирово|Вышний Волочёк|Бологое-Московское|Угловка|Окуловка|Боровёнка|Торбино|Малая Вишера|Чудово-Московское|Любань|Тосно|Колпино|Санкт-Петербург-Главный'.split('|')
lookup={x['properties']['name'].casefold().replace('ё','е'):x for x in f}
missing=[n for n in main if n.casefold().replace('ё','е') not in lookup]
coords=[lookup[n.casefold().replace('ё','е')]['geometry']['coordinates'] for n in main if n.casefold().replace('ё','е') in lookup]
report['mainline_spot_check']={'source':'https://rlw.gov.ru/storage/document/document_file/2026-08/24/leningradskaa.pdf', 'names':main,'missing':missing,'northward_latitude_order':all(a[1]<b[1] for a,b in zip(coords,coords[1:])), 'note':'Selected major stations, not an exhaustive list of halts.'}
report['resolved_aliases']={'белорусская':'Москва-Пассажирская-Смоленская (47–68 м)', 'курская':'Москва-Пассажирская-Курская (16–56 м)', 'зеленоград-крюково':'Крюково (13 м)', 'очаково':'Очаково I (17 м)'}
report['limitations']=['Central PBF outside Overpass bbox is node-only.', 'Six MCD stop entries have four distinct name differences, resolved by nearby OSM aliases listed above.', 'OSM coverage and tags are not a guarantee of real-world completeness.', 'MCC relation uses current name Москва-Сити.']
Path('research/stations/coverage.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(report,ensure_ascii=True))
