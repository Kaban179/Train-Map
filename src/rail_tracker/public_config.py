"""Validated shared corridor configuration."""
import json
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / 'configs' / 'corridors.json'


def load_corridors(path=DEFAULT_CONFIG):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('schema_version') == 1:
        from .public_catalog import load_catalog
        catalog = load_catalog(path)
        result = []
        for corridor in catalog['corridors']:
            fields = {'provider', 'service_date', 'old_uid', 'old_origin_station', 'old_origin_time',
                      'new_uid', 'origin_station', 'origin_time', 'fingerprint', 'source_confirmation'}
            confirmations = corridor.get('identity_confirmations', {})
            departures = corridor.get('new_departure_confirmations', [])
            def valid_evidence(value, required):
                return (isinstance(value, dict) and set(value) == required
                        and all(isinstance(item, str) and item.strip() for item in value.values()))
            if (not isinstance(confirmations, dict) or any(not isinstance(key, str) or not key.strip()
                    or not valid_evidence(value, fields) for key, value in confirmations.items())
                    or not isinstance(departures, list)
                    or any(not valid_evidence(value, fields | {'prior_id'}) for value in departures)):
                raise ValueError('invalid identity confirmation')
            jobs = [job for job in catalog['jobs'] if job['corridor_id'] == corridor['id']]
            if not jobs or len({job['source'] for job in jobs}) != 1 or len({job['timezone'] for job in jobs}) != 1:
                raise ValueError('ambiguous corridor jobs')
            source = jobs[0]['source']
            runtime_jobs = [dict(job) for job in jobs]
            discovery = list(dict.fromkeys(node for job in jobs for node in job['discovery_nodes']))
            stations = list(dict.fromkeys(call['station_id'] for ref in corridor['paths']
                for call in catalog['paths'][tuple(ref)]['definition'].get('stops', [])))
            if not stations:
                raise ValueError('missing station bindings')
            if source == 'yandex':
                aliases = {station['id']: [code['code'] for code in station['codes'] if code['namespace'] == 'yandex']
                           for station in catalog['stations']}
                if any(len(aliases.get(station, [])) != 1 for station in stations):
                    raise ValueError('station needs unambiguous yandex code')
                if any(len(aliases.get(station, [])) != 1 for station in discovery):
                    raise ValueError('discovery node needs unambiguous yandex code')
                stations = [aliases[station][0] for station in stations]
                discovery = [aliases[station][0] for station in discovery]
                for job in runtime_jobs:
                    job['discovery_nodes'] = [aliases[station][0] for station in job['discovery_nodes']]
            if not set(discovery) <= set(stations):
                raise ValueError('discovery node outside corridor')
            categories = corridor.get('categories', ['train'])
            preload_hour, thread_limit = corridor.get('preload_hour', 0), corridor.get('thread_limit', 0)
            if (not isinstance(categories, list) or not categories or len(set(categories)) != len(categories)
                    or any(category not in ('train', 'suburban') for category in categories)
                    or type(preload_hour) is not int or not 0 <= preload_hour <= 23
                    or type(thread_limit) is not int or not 0 <= thread_limit <= 100):
                raise ValueError('invalid scheduler configuration')
            geometry_type = 'fixture' if source == 'fixture' else 'reviewed_axis'
            geometry_catalog = str(path) if source == 'fixture' else corridor.get('axis_policy')
            if source == 'yandex':
                policies = corridor.get('axis_policies', [geometry_catalog])
                if (not isinstance(policies, list) or not policies or any(not isinstance(p, str) for p in policies)
                        or len(set(policies)) != len(policies)):
                    raise ValueError('reviewed axis policies required')
                from .public_bindings import load_axis_catalog
                from .public_segments import bind_stops
                from .positioning import distance
                axes = []
                for policy in policies:
                    policy_path = (ROOT / policy).resolve()
                    if not policy_path.is_relative_to(ROOT.resolve()):
                        raise ValueError('axis policy outside workspace')
                    axis = load_axis_catalog(policy_path)
                    if axis.policy['corridor_id'] != corridor['id']:
                        raise ValueError('axis corridor mismatch')
                    forward = axis.geometries[(axis.policy['geometry_prefix'] + '-forward', axis.policy['version'])]
                    reviewed = [list(c) for c in forward.coordinates]
                    axes.append((axis, reviewed))
                    def contains(fragment):
                        coords = fragment['coordinates']
                        return any(coords[i:i + len(reviewed)] in (reviewed, reviewed[::-1])
                                   for i in range(len(coords) - len(reviewed) + 1))
                    if not any(contains(fragment) for ref in corridor['paths']
                               for fragment in catalog['paths'][tuple(ref)]['fragments']):
                        raise ValueError('manifest does not match reviewed axis')
                aliases = {station['id']: next(code['code'] for code in station['codes']
                           if code['namespace'] == 'yandex') for station in catalog['stations']
                           if len([code for code in station['codes'] if code['namespace'] == 'yandex']) == 1}
                for ref in corridor['paths']:
                    path_result = catalog['paths'][tuple(ref)]
                    for segment in path_result['definition']['segments']:
                        source = catalog['segments'].get((segment['id'], segment['version']))
                        if source is None or source['source'] != 'osm':
                            raise ValueError('reviewed path requires OSM evidence')
                    for stop in bind_stops(path_result, path_result['definition'].get('stops', [])):
                        coords = path_result['fragments'][stop['fragment']]['coordinates']
                        matched = False
                        for axis, reviewed in axes:
                            for index in range(len(coords) - len(reviewed) + 1):
                                portion = coords[index:index + len(reviewed)]
                                if portion != reviewed and portion != reviewed[::-1]:
                                    continue
                                chainage = axis.stations.get(aliases.get(stop['station_id']))
                                if chainage is None:
                                    continue
                                start = sum(distance(a, b) for a, b in zip(coords[:index], coords[1:index + 1]))
                                expected = start + (chainage if portion == reviewed else axis.length - chainage)
                                if abs(stop['fragment_offset_m'] - expected) <= 0.01:
                                    matched = True
                        if not matched:
                            raise ValueError('manifest stop lacks reviewed axis evidence')
                geometry_type = 'reviewed_composite' if len(policies) > 1 else 'reviewed_axis'
                geometry_catalog = policies if len(policies) > 1 else policies[0]
            result.append(dict(id=corridor['id'], name=corridor.get('name', corridor['id']),
                timezone=jobs[0]['timezone'], stations=stations, terminals=discovery,
                anchors=discovery, categories=categories, coverage_version=catalog['revision'],
                preload_hour=preload_hour, thread_limit=thread_limit,
                geometry_type=geometry_type, geometry_catalog=geometry_catalog, jobs=runtime_jobs,
                identity_confirmations=confirmations, new_departure_confirmations=departures))
        return result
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
    if corridor['geometry_type'] == 'fixture':
        # Fixture coordinates are never exposed as verified public OSM geometry.
        from .public_geometry import GeometryCatalog
        return GeometryCatalog()
    if corridor['geometry_type'] == 'reviewed_composite':
        return CompositeAxisCatalog([load_axis_catalog(ROOT / policy) for policy in corridor['geometry_catalog']])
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

    def fragments_for_journey(self, journey, corridor_ids=None):
        # Membership must come from published scopes; absent evidence keeps legacy scope.
        allowed = {journey.corridor_id} if corridor_ids is None else set(corridor_ids)
        result, seen = [], set()
        for corridor_id in sorted(allowed & self.catalogs.keys()):
            catalog = self.catalogs[corridor_id]
            candidate = journey.model_copy(update={'corridor_id': corridor_id})
            if hasattr(catalog, 'fragments_for_journey'):
                fragments = catalog.fragments_for_journey(candidate)
            else:
                data = candidate.model_dump()
                data.update(geometry_id=None, geometry_version=None, corridor_binding=None)
                for stop in data['stops']:
                    stop['chainage_m'] = None
                unbound = type(candidate).model_validate(data)
                bound = catalog.bind_journey(unbound) if hasattr(catalog, 'bind_journey') else unbound
                geometry = catalog.for_journey(bound)
                fragments = [(bound, geometry)] if geometry is not None else []
            for bound, geometry in fragments:
                binding = bound.corridor_binding
                key = (geometry.id, geometry.version,
                       binding.start_sequence if binding else None,
                       binding.end_sequence if binding else None,
                       tuple(binding.chainages_m) if binding else tuple(stop.chainage_m for stop in bound.stops),
                       tuple(map(tuple, geometry.coordinates)))
                if key not in seen:
                    seen.add(key)
                    result.append((bound.model_copy(update={'corridor_id': journey.corridor_id}), geometry))
        return result

    def get(self, geometry_id, version):
        matches = [item for catalog in self.catalogs.values() if (item := catalog.get(geometry_id, version)) is not None]
        if len(matches) > 1 and any(item != matches[0] for item in matches[1:]):
            raise ValueError('ambiguous geometry')
        return matches[0] if matches else None


class CompositeAxisCatalog:
    def __init__(self, catalogs):
        self.catalogs = catalogs

    def bind_journey(self, journey):
        for catalog in self.catalogs:
            bound = catalog.bind_journey(journey)
            if bound != journey:
                return bound
        return journey

    def for_journey(self, journey):
        return next((g for catalog in self.catalogs if (g := catalog.for_journey(journey)) is not None), None)

    def get(self, geometry_id, version):
        return next((g for catalog in self.catalogs if (g := catalog.get(geometry_id, version)) is not None), None)

    def fragments_for_journey(self, journey):
        data = journey.model_dump()
        data.update(geometry_id=None, geometry_version=None, corridor_binding=None)
        for stop in data['stops']:
            stop['chainage_m'] = None
        unbound = type(journey).model_validate(data)
        result = []
        for catalog in self.catalogs:
            bound = catalog.bind_journey(unbound)
            geometry = catalog.for_journey(bound)
            if geometry is not None:
                result.append((bound, geometry))
        return result
