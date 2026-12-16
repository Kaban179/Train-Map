from copy import deepcopy
from datetime import date

import pytest

from rail_tracker.public_normalize import normalize_thread


def test_per_stop_timezones_across_days():
    raw = {'number': '1', 'transport_type': 'train', 'uid': 'u', 'start_date': '2026-01-01', 'stops': [
        {'station': {'code': 'a', 'timezone': 'Europe/Moscow'}, 'departure': '2026-01-01T23:00:00'},
        {'station': {'code': 'b', 'timezone': 'Asia/Yekaterinburg'}, 'arrival': '2026-01-02T03:00:00'}]}
    journey = normalize_thread(raw, service_date=date(2026, 1, 1), origin_timezone='Europe/Moscow', corridor_id='c').journey
    assert journey.stops[1].timezone == 'Asia/Yekaterinburg'
    assert journey.stops[1].arrival_utc.isoformat() == '2026-01-01T22:00:00+00:00'


def thread():
    return {'number': '123', 'transport_type': 'suburban', 'uid': 'old', 'start_date': '2026-11-27', 'stops': [
        {'station': {'code': 'a'}, 'arrival': None, 'departure': '2026-11-27 23:50:00'},
        {'station': {'code': 'b'}, 'arrival': '2026-11-28 00:10:00', 'departure': None}]}


def normalize(data, **kwargs):
    return normalize_thread(data, service_date=date(2026, 11, 27), origin_timezone='Europe/Moscow', corridor_id='c', **kwargs)


def test_short_night_thread_is_dated_and_has_no_geometry():
    result = normalize(thread())
    assert result.journey.geometry_id is None
    assert all(stop.chainage_m is None for stop in result.journey.stops)
    assert result.journey.stops[1].arrival_utc.isoformat() == '2026-11-27T21:10:00+00:00'
    assert result.uid_alias == 'old'


def test_identity_and_revision_are_distinct():
    original = normalize(thread())
    changed = deepcopy(thread())
    changed['uid'] = 'new'
    changed['stops'][1]['arrival'] = '2026-11-28 00:20:00'
    updated = normalize(changed)
    assert updated.journey.id == original.journey.id
    assert updated.journey.schedule_revision != original.journey.schedule_revision
    cancelled = normalize(changed, cancelled=True)
    assert cancelled.cancelled and cancelled.journey.schedule_revision != updated.journey.schedule_revision
    changed['stops'][1]['station']['code'] = 'other'
    assert normalize(changed).journey.id != original.journey.id


def test_undated_and_invalid_time_are_rejected():
    data = thread()
    data['start_date'] = None
    with pytest.raises(ValueError):
        normalize(data)
    data = thread()
    data['stops'][1]['arrival'] = '2026-11-27 20:00:00'
    with pytest.raises(ValueError):
        normalize(data)
