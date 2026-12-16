from rail_tracker.public_segments import compose
from rail_tracker.public_catalog import reviewed_axis


def test_shared_reverse_and_gap():
    segments = {('a', '1'): {'nodes': ['x', 'y'], 'coordinates': [[0, 0], [1, 0]]},
                ('b', '1'): {'nodes': ['y', 'z'], 'coordinates': [[1, 0], [2, 0]]}}
    refs = [{'id': 'a', 'version': '1'}, {'id': 'b', 'version': '1'},
            {'id': 'b', 'version': '1', 'direction': -1}]
    result = compose(segments, refs)
    assert result['complete'] and result['fragments'][0]['nodes'] == ['x', 'y', 'z', 'y']
    result = compose(segments, refs[:1] + [{'id': 'missing', 'version': '1'}] + refs[1:2])
    assert not result['complete'] and len(result['fragments']) == 2


def test_reviewed_axis_adapter():
    catalog = reviewed_axis('geometry/reviewed_axis.json')
    segment = catalog['segments'][0]
    result = compose({(segment['id'], segment['version']): segment}, catalog['paths'][0]['segments'])
    assert result['complete'] and segment['source'] == 'osm'


def test_stop_occurrences_and_estimation():
    from datetime import datetime, timedelta, timezone
    from rail_tracker.public_segments import bind_stops, estimate_composite
    segments = {('a', '1'): {'nodes': ['x', 'y'], 'coordinates': [[0, 0], [1, 0]]}}
    result = compose(segments, [{'id': 'a', 'version': '1'}, {'id': 'a', 'version': '1', 'direction': -1}])
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stops = bind_stops(result, [{'sequence': 0, 'station_id': 'x', 'occurrence': 0, 'node_index': 0, 'departure_utc': start},
                                {'sequence': 1, 'station_id': 'x', 'occurrence': 1, 'node_index': 1, 'arrival_utc': start + timedelta(hours=2)}])
    position = estimate_composite(result, stops, start + timedelta(hours=1))
    assert position['coordinates'] == [1, 0]


def test_gap_never_interpolates():
    from datetime import datetime, timedelta, timezone
    from rail_tracker.public_segments import bind_stops, estimate_composite
    segments = {('a', '1'): {'nodes': ['x', 'y'], 'coordinates': [[0, 0], [1, 0]]},
                ('b', '1'): {'nodes': ['z', 'q'], 'coordinates': [[2, 0], [3, 0]]}}
    result = compose(segments, [{'id': 'a', 'version': '1'}, {'id': 'b', 'version': '1'}])
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stops = bind_stops(result, [{'sequence': 0, 'station_id': 'y', 'occurrence': 0, 'node_index': 1, 'departure_utc': t},
                                {'sequence': 1, 'station_id': 'z', 'occurrence': 1, 'node_index': 0, 'arrival_utc': t + timedelta(hours=1)}])
    assert estimate_composite(result, stops, t + timedelta(minutes=30))['reason'] == 'geometry_gap'
