"""Validated shared corridor configuration."""
import json
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / 'configs' / 'corridors.json'


def load_corridors(path=DEFAULT_CONFIG):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    corridors = data['corridors']
    if not isinstance(corridors, list) or not corridors:
        raise ValueError('nonempty corridor configuration required')
    ids = set()
    for c in corridors:
        if not isinstance(c, dict) or not isinstance(c.get('id'), str) or not c['id'] or c['id'] in ids:
            raise ValueError('invalid corridor id')
        ids.add(c['id'])
        station_file = c.get('station_geojson')
        if station_file is not None and (not isinstance(station_file, str) or not __import__('re').fullmatch(r'geometry/[A-Za-z0-9_-]+\.geojson', station_file)):
            raise ValueError('invalid station GeoJSON path')
        ZoneInfo(c['timezone'])
        if not isinstance(c.get('categories'), list) or not c['categories'] or len(set(c['categories'])) != len(c['categories']) or any(x not in ('train', 'suburban') for x in c['categories']):
            raise ValueError('invalid categories')
        if c.get('geometry_type') not in ('reviewed_reference', 'reviewed_axis', 'catalog'):
            raise ValueError('invalid geometry type')
        for key in ('stations', 'terminals', 'anchors'):
            values = c[key]
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v for v in values) or len(set(values)) != len(values):
                raise ValueError('invalid station scope')
        if not set(c['terminals'] + c['anchors']) <= set(c['stations']):
            raise ValueError('station scope mismatch')
        if type(c['preload_hour']) is not int or not 0 <= c['preload_hour'] <= 23 or type(c['thread_limit']) is not int or not 0 <= c['thread_limit'] <= 100:
            raise ValueError('invalid scheduler configuration')
        if not all(isinstance(c.get(k), str) and c[k] for k in ('name', 'coverage_version', 'geometry_catalog')):
            raise ValueError('invalid corridor metadata')
    return corridors


def load_geometry(corridor):
    from .public_bindings import load_reference_catalog, load_axis_catalog
    from .public_geometry import load_catalog
    path = (ROOT / corridor['geometry_catalog']).resolve()
    if corridor['geometry_type'] == 'reviewed_reference':
        if path != (ROOT / 'geometry/stage55_reference_candidates.json').resolve():
            raise ValueError('unknown reviewed reference')
        return load_reference_catalog()
    if corridor['geometry_type'] == 'reviewed_axis':
        return load_axis_catalog(path)
    return load_catalog(path)


class CorridorCatalog:
    def __init__(self, corridors):
        self.catalogs = {c['id']: load_geometry(c) for c in corridors}

    def for_journey(self, journey):
        catalog = self.catalogs.get(journey.corridor_id)
        return catalog.for_journey(journey) if catalog else None

    def get(self, geometry_id, version):
        matches = [item for catalog in self.catalogs.values() if (item := catalog.get(geometry_id, version)) is not None]
        if len(matches) > 1 and any(item != matches[0] for item in matches[1:]):
            raise ValueError('ambiguous geometry')
        return matches[0] if matches else None
