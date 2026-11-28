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
