from datetime import datetime, timezone

import pytest

from rail_tracker.contracts import Journey, RouteGeometry
from rail_tracker.public_core import estimate_schedule
from rail_tracker.public_store import PublicStore


def moment(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def sample():
    return Journey.model_validate({'id': 'one', 'corridor_id': 'c', 'service_date': '2026-01-01', 'origin_timezone': 'UTC', 'train_number': '1', 'category': 'train', 'schedule_revision': 'r', 'geometry_id': 'g', 'geometry_version': 'v', 'stops': [
        {'station_id': 'a', 'sequence': 0, 'timezone': 'UTC', 'kind': 'stop', 'chainage_m': 0, 'arrival_utc': None, 'departure_utc': '2026-01-01T23:50:00Z'},
        {'station_id': 'b', 'sequence': 1, 'timezone': 'UTC', 'kind': 'stop', 'chainage_m': 100, 'arrival_utc': '2026-01-02T00:10:00Z', 'departure_utc': '2026-01-02T00:15:00Z'}]})


def geometry():
    return RouteGeometry.model_validate({'id': 'g', 'version': 'v', 'coordinates': [[37, 55], [38, 55]], 'length_m': 100, 'provenance': 'osm', 'license': 'ODbL', 'imported_at': '2026-01-01T00:00:00Z', 'checksum': 'x', 'verified': True})


def test_night_motion_dwell_and_missing_geometry():
    j = sample()
    mid = estimate_schedule(j, geometry(), moment('2026-01-02T00:00:00'), moment('2026-01-01T12:00:00'))
    assert mid.coordinates == pytest.approx((37.5, 55))
    assert mid.method == 'schedule_estimate'
    assert estimate_schedule(j, geometry(), moment('2026-01-02T00:12:00'), None).coordinates == (38, 55)
    assert estimate_schedule(j, None, moment('2026-01-02T00:00:00'), None).missing_reason == 'insufficient_geometry'
    assert estimate_schedule(j, geometry(), moment('2026-01-02T00:00:00'), None, cancelled=True).missing_reason == 'cancelled'


def test_invalid_batch_preserves_snapshot(tmp_path):
    store = PublicStore(tmp_path / 'public.sqlite')
    revision = store.publish([sample()], moment('2026-01-01T12:00:00'))
    with pytest.raises(ValueError):
        store.publish([sample(), sample()], moment('2026-01-01T12:00:00'))
    assert store.read()['revision'] == revision


def test_partial_span_and_provenance():
    data = sample().model_dump(mode='json')
    data.update(geometry_id=None, geometry_version=None, corridor_binding=dict(geometry_id='g', geometry_version='v', start_sequence=0, end_sequence=1, chainages_m=[0, 100]))
    for stop in data['stops']: stop['chainage_m'] = None
    j = Journey.model_validate(data)
    at = moment('2026-01-02T00:00:00')
    received = moment('2026-01-01T12:00:00')
    assert estimate_schedule(j, geometry(), at, received).coordinates is None
    result = estimate_schedule(j, geometry(), at, received, include_corridor_binding=True)
    assert result.coordinates == pytest.approx((37.5, 55))
    assert result.schedule_revision == 'r' and result.source == 'yandex' and result.source_received_at == received
    assert estimate_schedule(j, geometry(), moment('2026-01-01T23:49:00'), received, include_corridor_binding=True).missing_reason == 'outside_coverage'
    assert estimate_schedule(j, geometry(), moment('2026-01-01T23:50:00'), received, include_corridor_binding=True).coordinates == (37, 55)
    assert estimate_schedule(j, geometry(), at, received, stale=True, include_corridor_binding=True).missing_reason == 'stale'
    assert estimate_schedule(j, geometry(), at, received, cancelled=True, include_corridor_binding=True).missing_reason == 'cancelled'
    assert estimate_schedule(j, geometry().model_copy(update={'version': 'other'}), at, received, include_corridor_binding=True).missing_reason == 'insufficient_geometry'
