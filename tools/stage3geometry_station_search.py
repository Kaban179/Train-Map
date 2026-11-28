"""Inspect named OSM platform ways in a local PBF; manual review remains required."""
import sys
import osmium

class Search(osmium.SimpleHandler):
    def way(self, way):
        if way.tags.get('name') == 'Петровско-Разумовская' and way.tags.get('railway') == 'platform':
            print(way.id, dict(way.tags), [n.ref for n in way.nodes], flush=True)

Search().apply_file(sys.argv[1])
