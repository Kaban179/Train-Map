"""Versioned segment composition; gaps remain separate fragments."""
import math


def compose(segments, references):
    fragments, current = [], None
    for occurrence_index, ref in enumerate(references):
        key = (ref['id'], ref['version'])
        if key not in segments:
            if current:
                fragments.append(current)
                current = None
            continue
        segment = segments[key]
        nodes, coords = segment['nodes'], segment['coordinates']
        if ref.get('direction', 1) == -1:
            nodes, coords = nodes[::-1], coords[::-1]
        elif ref.get('direction', 1) != 1:
            raise ValueError('invalid direction')
        if len(nodes) < 2 or len(nodes) != len(coords):
            raise ValueError('invalid segment')
        if any(len(c) != 2 or any(not isinstance(x, (int, float)) or not math.isfinite(x) for x in c) or abs(c[0]) > 180 or abs(c[1]) > 90 for c in coords):
            raise ValueError('invalid coordinate')
        occurrence = {**ref, 'occurrence': occurrence_index, '_node_count': len(nodes)}
        if current and current['nodes'][-1] == nodes[0]:
            if current['coordinates'][-1] != coords[0]:
                raise ValueError('inconsistent node coordinates')
            current['nodes'].extend(nodes[1:])
            current['coordinates'].extend(coords[1:])
            current['occurrences'].append(occurrence)
        else:
            if current:
                fragments.append(current)
            current = {'nodes': list(nodes), 'coordinates': list(coords), 'occurrences': [occurrence]}
    if current:
        fragments.append(current)
    return {'fragments': fragments, 'complete': len(fragments) == 1 and sum(len(f['occurrences']) for f in fragments) == len(references), 'reason': None if len(fragments) == 1 and sum(len(f['occurrences']) for f in fragments) == len(references) else 'geometry_gap'}


def bind_stops(result, calls):
    """Resolve occurrence and node index or distance, rejecting out-of-order calls."""
    from .positioning import distance
    lookup = {}
    for fragment_index, fragment in enumerate(result['fragments']):
        offset = 0
        measure = 0.0
        for occurrence in fragment['occurrences']:
            index = occurrence['occurrence']
            if index in lookup:
                raise ValueError('duplicate occurrence')
            length = occurrence['_node_count']
            coords = fragment['coordinates'][offset:offset + length]
            distances = [distance(a, b) for a, b in zip(coords, coords[1:])]
            lookup[index] = (fragment_index, offset, length, measure, distances)
            offset += length - 1
            measure += sum(distances)
    bound = []
    previous = (-1, -1)
    for sequence, call in enumerate(calls):
        if call['sequence'] != sequence or call['occurrence'] not in lookup:
            raise ValueError('invalid stop sequence or occurrence')
        fragment, start, length, measure, distances = lookup[call['occurrence']]
        if ('node_index' in call) == ('offset_m' in call):
            raise ValueError('choose exactly one stop position')
        if 'node_index' in call:
            node_index = call['node_index']
            if type(node_index) is not int or not 0 <= node_index < length:
                raise ValueError('invalid stop position')
            relative = sum(distances[:node_index])
        else:
            node_index = None
            relative = call['offset_m']
            if type(relative) not in (int, float) or not math.isfinite(relative) or not 0 <= relative <= sum(distances):
                raise ValueError('invalid stop offset')
        position = (fragment, measure + relative)
        if position < previous:
            raise ValueError('stop order')
        previous = position
        bound.append({**call, 'fragment': fragment, 'fragment_offset_m': position[1],
                      'fragment_node_index': start + node_index if node_index is not None else None})
    return bound


def estimate_composite(result, bound_stops, at):
    """Estimate on a contiguous fragment only; input calls carry aware UTC moments."""
    from .positioning import distance
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError('aware time required')
    def point(fragment_index, measure):
        coords = result['fragments'][fragment_index]['coordinates']
        remaining = measure
        for a, b in zip(coords, coords[1:]):
            length = distance(a, b)
            if remaining <= length and length > 0:
                t = remaining / length
                return [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]
            remaining -= length
        return coords[-1]
    for stop in bound_stops:
        arrival, departure = stop.get('arrival_utc'), stop.get('departure_utc')
        if at == arrival or at == departure or (arrival is not None and departure is not None and arrival <= at <= departure):
            coord = point(stop['fragment'], stop['fragment_offset_m'])
            return {'coordinates': coord, 'reason': None, 'method': 'schedule_estimate'}
    for first, second in zip(bound_stops, bound_stops[1:]):
        start, end = first.get('departure_utc'), second.get('arrival_utc')
        if start is None or end is None or not start <= at <= end:
            continue
        if first['fragment'] != second['fragment']:
            return {'coordinates': None, 'reason': 'geometry_gap', 'method': None}
        if end <= start:
            return {'coordinates': None, 'reason': 'no_schedule', 'method': None}
        fraction = (at - start).total_seconds() / (end - start).total_seconds()
        measure = first['fragment_offset_m'] + fraction * (second['fragment_offset_m'] - first['fragment_offset_m'])
        return {'coordinates': point(first['fragment'], measure), 'reason': None, 'method': 'schedule_estimate'}
    return {'coordinates': None, 'reason': 'outside_coverage', 'method': None}
