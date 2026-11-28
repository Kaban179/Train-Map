"""Project candidate station points onto a candidate line; report only, not QA."""
import json
import math
import hashlib
from pathlib import Path
from build_rail_route import metres

def project_and_build_subpath():
    line = json.loads(Path('geometry/corridor.geojson').read_text(encoding='utf8'))['geometry']['coordinates']
    stations = json.loads(Path('geometry/stations.geojson').read_text(encoding='utf8'))
    chain = [0.0]
    for a, b in zip(line, line[1:]):
        chain.append(chain[-1] + metres(a, b))
    for feature in stations['features']:
        lon, lat = feature['geometry']['coordinates']
        best = (float('inf'), 0, None)
        scale = math.cos(math.radians(lat))
        for i, (a,b) in enumerate(zip(line,line[1:])):
            dx, dy = (b[0]-a[0])*scale, b[1]-a[1]
            denom = dx*dx+dy*dy
            t = max(0, min(1, (((lon-a[0])*scale)*dx+(lat-a[1])*dy)/denom)) if denom else 0
            p = [a[0]+t*(b[0]-a[0]), a[1]+t*(b[1]-a[1])]
            dist = metres((lon,lat),p)
            if dist < best[0]: best = dist, chain[i]+t*(chain[i+1]-chain[i]), p
        feature['properties'].update(distance_m=round(best[0],2), chainage_m=round(best[1],2), projected=best[2])
        print(feature['properties']['name'], round(best[0]), round(best[1]))
    Path('geometry/stations.geojson').write_text(json.dumps(stations,ensure_ascii=False),encoding='utf8')

    # Explicit candidate subpath, clipped to projected station positions on the same line.
    first, last = stations['features'][0]['properties'], stations['features'][14]['properties']
    coords = [first['projected']] + [point for point, distance in zip(line, chain)
                                    if first['chainage_m'] < distance < last['chainage_m']] + [last['projected']]
    subpath = {'type':'Feature', 'geometry':{'type':'LineString','coordinates':coords},
               'properties':{'geometry_id':'moscow-kryukovo-reference',
                             'geometry_version':'osm-20261126-candidate-1c617dc7',
                             'parent_geometry_id':'moscow-klin-reference',
                             'reviewed':False,'status':'candidate_not_verified',
                             'from_provider_code':first['provider_code'],
                             'to_provider_code':last['provider_code'],
                             'source':'OpenStreetMap-derived reference line; projected endpoints'}}
    subpath['properties']['sha256'] = hashlib.sha256(json.dumps(coords,separators=(',',':')).encode()).hexdigest()
    Path('geometry/moscow_kryukovo.geojson').write_text(json.dumps(subpath,ensure_ascii=False),encoding='utf8')


if __name__ == "__main__":
    project_and_build_subpath()
