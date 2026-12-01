import pytest
from pydantic import ValidationError
from rail_tracker.contracts import Journey, PublicPositionSnapshot


def journey():
    stop = dict(station_id='s', timezone='UTC', kind='stop', chainage_m=None, arrival_utc=None, departure_utc=None)
    return dict(id='j', corridor_id='c', service_date='2026-11-26', origin_timezone='UTC', train_number='1', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[dict(stop, sequence=n) for n in (2, 5, 9)])


def binding(**changes):
    return dict(dict(geometry_id='g', geometry_version='v', start_sequence=2, end_sequence=9, chainages_m=[0, 1, 2]), **changes)


def test_optional_serialization_and_span():
    data = journey()
    dumped = Journey.model_validate(data).model_dump(mode='json')
    assert 'corridor_binding' not in dumped
    assert dumped['geometry_id'] is None and dumped['stops'][0]['arrival_utc'] is None
    assert Journey.model_validate(dict(data, corridor_binding=binding())).model_dump(mode='json')['corridor_binding']['chainages_m'] == [0, 1, 2]
    for invalid in (binding(start_sequence=3), binding(chainages_m=[0, 1]), binding(chainages_m=[0, 0, 2]), binding(chainages_m=[0, float('nan'), 2]), binding(chainages_m=[-1, 1, 2])):
        with pytest.raises(ValidationError): Journey.model_validate(dict(data, corridor_binding=invalid))
    with pytest.raises(ValidationError): Journey.model_validate(dict(data, geometry_id='g', geometry_version='v', corridor_binding=binding()))


def test_public_optional_revision():
    data = dict(journey_id='j', geometry_id=None, geometry_version=None, calculated_at='2026-11-26T12:00:00Z', coordinates=None, missing_reason='no_data', method=None, source_observed_at=None, source_received_at=None, source='yandex', stale=False)
    dumped = PublicPositionSnapshot.model_validate(data).model_dump(mode='json')
    assert 'schedule_revision' not in dumped and dumped['coordinates'] is None and dumped['source_observed_at'] is None
    assert PublicPositionSnapshot.model_validate(dict(data, schedule_revision='r')).model_dump(mode='json')['schedule_revision'] == 'r'
    with pytest.raises(ValidationError): PublicPositionSnapshot.model_validate(dict(data, source='unknown'))
