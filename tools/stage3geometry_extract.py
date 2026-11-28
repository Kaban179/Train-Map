"""Extract railway topology and station points from a local OSM PBF.

Requires pyosmium. Ways touching the bounding box retain all their nodes.
"""
import argparse
import json
import osmium


class Ways(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.ways = []
        self.ids = set()

    def way(self, way):
        if way.tags.get('railway') != 'rail':
            return
        ids = [n.ref for n in way.nodes]
        self.ways.append({'type': 'way', 'id': way.id, 'nodes': ids, 'tags': dict(way.tags)})
        self.ids.update(ids)


class Nodes(osmium.SimpleHandler):
    def __init__(self, ids):
        super().__init__()
        self.ids = ids
        self.nodes = {}
        self.stations = []

    def node(self, n):
        lon, lat = n.location.lon, n.location.lat
        if n.id in self.ids:
            self.nodes[n.id] = {'type': 'node', 'id': n.id, 'lon': lon, 'lat': lat}
        if 36.65 <= lon <= 37.68 and 55.75 <= lat <= 56.36 and n.tags.get('railway') in ('station', 'halt', 'stop'):
            self.stations.append({'type': 'node', 'id': n.id, 'lon': lon, 'lat': lat, 'tags': dict(n.tags)})


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('input')
    p.add_argument('output')
    a = p.parse_args()
    w = Ways()
    w.apply_file(a.input)
    n = Nodes(w.ids)
    n.apply_file(a.input)
    selected = [way for way in w.ways if any(i in n.nodes and 36.65 <= n.nodes[i]['lon'] <= 37.68 and 55.75 <= n.nodes[i]['lat'] <= 56.36 for i in way['nodes'])]
    ids = {i for way in selected for i in way['nodes']}
    if not ids <= n.nodes.keys():
        raise ValueError('PBF contains missing way nodes')
    with open(a.output, 'w', encoding='utf-8') as f:
        json.dump({'elements': selected + [n.nodes[i] for i in sorted(ids)] + n.stations}, f, ensure_ascii=False)
