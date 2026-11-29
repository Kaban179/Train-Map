from datetime import date, datetime, timezone

from rail_tracker.contracts import Journey
from rail_tracker.public_bindings import load_reference_catalog


def journey(variant):
    return Journey.model_validate(dict(id='dated', corridor_id='moscow-klin', service_date=date(2026, 11, 27),
        origin_timezone='Europe/Moscow', train_number=variant['number'], category=variant['category'],
        schedule_revision='r', geometry_id=None, geometry_version=None,
        stops=[dict(station_id=station, sequence=i, timezone='Europe/Moscow', kind='stop', chainage_m=None,
                    arrival_utc=datetime(2026, 11, 27, tzinfo=timezone.utc), departure_utc=None)
               for i, station in enumerate(variant['stations'])]))


def test_sampled_variants_bind_in_both_directions_and_other_date_number():
    catalog = load_reference_catalog()
    for variant in catalog.variants:
        item = journey(variant).model_copy(update={'train_number': 'other', 'service_date': date(2026, 12, 1)})
        bound = catalog.bind_journey(item)
        assert catalog.for_journey(bound) is not None
        assert all(a.chainage_m < b.chainage_m for a, b in zip(bound.stops, bound.stops[1:]))
        assert load_reference_catalog().for_journey(bound) is not None


def test_unknown_incomplete_external_and_reordered_remain_unbound():
    catalog = load_reference_catalog()
    original = journey(catalog.variants[0])
    external = original.stops[1].model_copy(update={'station_id': 'external'})
    cases = [original.model_copy(update={'category': 'train'}),
             original.model_copy(update={'corridor_id': 'other'}),
             original.model_copy(update={'stops': original.stops[:-1]}),
             original.model_copy(update={'stops': original.stops[:1] + [external] + original.stops[2:]}),
             original.model_copy(update={'stops': original.stops + [external]}),
             original.model_copy(update={'stops': original.stops[:1] + list(reversed(original.stops[1:3])) + original.stops[3:]})]
    for item in cases:
        assert catalog.bind_journey(item).geometry_id is None
    bound = catalog.bind_journey(original)
    assert catalog.for_journey(bound.model_copy(update={'category': 'train'})) is None


def test_raw_thread_guard_rejects_status_extensions_and_mismatches():
    from rail_tracker.public_bindings import bind_thread, raw_response_allows_binding
    catalog = load_reference_catalog()
    for variant in catalog.variants:
        item = journey(variant).model_copy(update={'train_number': 'new-number', 'service_date': date(2026, 12, 1)})
        raw = {'uid': 'dated-uid', 'number': item.train_number, 'transport_type': item.category,
               'start_date': item.service_date.isoformat(),
               'stops': [{'station': {'code': stop.station_id}} for stop in item.stops]}
        assert raw_response_allows_binding(raw, item)
        assert bind_thread(catalog, item, raw).geometry_id is not None
        for extension in ({'partial': True}, {'truncated': True}, {'diversion': True}, {'cancelled': True}):
            assert bind_thread(catalog, item, {**raw, **extension}).geometry_id is None
        assert bind_thread(catalog, item, {**raw, 'stops': raw['stops'][:-1]}).geometry_id is None
        assert bind_thread(catalog, item, {**raw, 'start_date': '2026-11-27'}).geometry_id is None
        changed = [dict(row) for row in raw['stops']]
        changed[0] = {**changed[0], 'diversion': True}
        assert bind_thread(catalog, item, {**raw, 'stops': changed}).geometry_id is None
