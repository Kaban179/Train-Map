"""Explicitly reviewed public geometry and journey bindings."""
import hashlib
import json
from pathlib import Path
from .contracts import RouteGeometry
from .positioning import distance


def coordinates_checksum(coordinates):
    return hashlib.sha256(json.dumps(coordinates, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def load_catalog(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or set(data) != {'geometries', 'bindings', 'topology', 'stop_bindings'}:
        raise ValueError('invalid catalog')
    topology = {}
    for entry in data['topology']:
        if not isinstance(entry, dict) or set(entry) != {'geometry_id', 'version', 'ordered_nodes', 'nodes', 'edges'}:
            raise ValueError('invalid topology entry')
        key = (entry['geometry_id'], entry['version'])
        if key in topology:
            raise ValueError('duplicate topology')
        topology[key] = {k: entry[k] for k in ('ordered_nodes', 'nodes', 'edges')}
    return GeometryCatalog(data['geometries'], data['bindings'], topology, data['stop_bindings'])


class GeometryCatalog:
    def __init__(self, geometries=(), bindings=None, topology=None, stop_bindings=None):
        self.geometries = {}
        topology = topology or {}
        for item in geometries:
            geometry = RouteGeometry.model_validate(item)
            key = (geometry.id, geometry.version)
            if not geometry.verified or key in self.geometries:
                raise ValueError('geometry must be verified and unique')
            lengths = [distance(a, b) for a, b in zip(geometry.coordinates, geometry.coordinates[1:])]
            proof = topology.get(key)
            if not isinstance(proof, dict) or set(proof) != {'ordered_nodes', 'nodes', 'edges'}:
                raise ValueError('explicit OSM topology required')
            ordered, nodes, edges = proof['ordered_nodes'], proof['nodes'], proof['edges']
            if not isinstance(ordered, list) or not isinstance(nodes, dict) or not isinstance(edges, list) or len(ordered) != len(geometry.coordinates) or any(not isinstance(n, str) or not n or n not in nodes for n in ordered):
                raise ValueError('invalid node chain')
            if any(tuple(nodes[n]) != tuple(c) for n, c in zip(ordered, geometry.coordinates)):
                raise ValueError('node coordinates do not match geometry')
            if any(a == b or tuple(nodes[a]) == tuple(nodes[b]) for a, b in zip(ordered, ordered[1:])):
                raise ValueError('invalid adjacent nodes')
            if any(not isinstance(e, (list, tuple)) or len(e) != 2 for e in edges):
                raise ValueError('invalid source edges')
            edge_set = {tuple(e) for e in edges}
            if any((a, b) not in edge_set and (b, a) not in edge_set for a, b in zip(ordered, ordered[1:])):
                raise ValueError('missing source edge')
            if geometry.checksum != coordinates_checksum(geometry.coordinates) or abs(sum(lengths) - geometry.length_m) > max(1, geometry.length_m * .01):
                raise ValueError('geometry checksum, continuity or length mismatch')
            self.geometries[key] = geometry
        self.bindings = dict(bindings or {})
        self.stop_bindings = dict(stop_bindings or {})
        if any(not isinstance(j, str) or not j or tuple(key) not in self.geometries for j, key in self.bindings.items()):
            raise ValueError('invalid reviewed binding')

    def bind_journey(self, journey):
        """Bind only an explicitly reviewed sequence of station chainages."""
        binding_id = self._binding_id(journey)
        key = self.bindings.get(binding_id)
        proof = self.stop_bindings.get(binding_id)
        if key is None or proof is None:
            return journey
        if not isinstance(proof, dict) or not isinstance(proof.get('evidence'), str) or not proof['evidence'].strip():
            raise ValueError('binding evidence required')
        stops = proof.get('stops')
        if not isinstance(stops, list) or len(stops) != len(journey.stops):
            raise ValueError('stop binding mismatch')
        geometry = self.geometries[tuple(key)]
        result = []
        for call, binding in zip(journey.stops, stops):
            if not isinstance(binding, dict) or binding.get('station_id') != call.station_id or binding.get('sequence') != call.sequence:
                raise ValueError('station binding mismatch')
            chainage = binding.get('chainage_m')
            if type(chainage) not in (int, float) or not 0 <= chainage <= geometry.length_m:
                raise ValueError('invalid binding chainage')
            result.append(call.model_copy(update={'chainage_m': chainage}))
        return type(journey).model_validate({**journey.model_dump(), 'geometry_id': key[0], 'geometry_version': key[1], 'stops': result})

    def get(self, geometry_id, version):
        return self.geometries.get((geometry_id, version))

    def _binding_id(self, journey):
        if journey.id in self.bindings:
            return journey.id
        # Reconstruct only the historic lookup key, never the durable identity.
        # The existing stop proof is still checked in full before binding.
        from .public_normalize import _hash
        legacy = _hash([journey.corridor_id, journey.service_date.isoformat(),
                        journey.origin_timezone, journey.train_number, journey.category,
                        [s.station_id for s in journey.stops]])
        return legacy if legacy in self.bindings else journey.id

    def for_journey(self, journey):
        key = (journey.geometry_id, journey.geometry_version)
        binding_id = self._binding_id(journey)
        if tuple(self.bindings.get(binding_id, ())) != key:
            return None
        geometry = self.geometries.get(key)
        proof = self.stop_bindings.get(binding_id)
        if not isinstance(proof, dict) or not isinstance(proof.get('evidence'), str) or not proof['evidence'].strip():
            return None
        bound_stops = proof.get('stops')
        if not isinstance(bound_stops, list) or len(bound_stops) != len(journey.stops):
            return None
        if any(not isinstance(b, dict) or (b.get('station_id'), b.get('sequence'), b.get('chainage_m')) != (s.station_id, s.sequence, s.chainage_m) for s, b in zip(journey.stops, bound_stops)):
            return None
        if geometry and (not journey.stops or any(s.chainage_m is None or s.chainage_m > geometry.length_m for s in journey.stops)):
            return None
        return geometry
