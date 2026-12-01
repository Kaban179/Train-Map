import json
import shutil
from pathlib import Path
import pytest
from rail_tracker.contracts import Journey
from rail_tracker.public_bindings import load_axis_catalog

ROOT = Path(__file__).resolve().parents[1]

def journey(codes, corridor='moscow-klin'):
    return Journey.model_validate(dict(id='j', corridor_id=corridor, service_date='2026-11-27', origin_timezone='UTC', train_number='x', category='train', schedule_revision='r', geometry_id=None, geometry_version=None, stops=[dict(station_id=c, sequence=i*2, timezone='UTC', kind='stop', chainage_m=None, arrival_utc=None, departure_utc=None) for i,c in enumerate(codes)]))

def test_generic_full_partial_and_rejections():
    cat = load_axis_catalog(ROOT/'geometry/reviewed_axis.json')
    codes = list(cat.stations)
    for selected in ([codes[0], codes[7], codes[-1]], [codes[-1], codes[5]], [codes[3], codes[4]]):
        bound = cat.bind_journey(journey(selected))
        assert bound.geometry_id and cat.for_journey(bound)
    for selected in (['outside',codes[2],codes[8],'outside2'], ['outside',codes[8],codes[2]]):
        bound = cat.bind_journey(journey(selected))
        assert bound.geometry_id is None and bound.corridor_binding and cat.for_journey(bound)
        assert all(s.chainage_m is None for s in bound.stops)
    for selected in ([codes[0],'outside',codes[2]], [codes[0],codes[1],codes[0]], [codes[0],codes[2],codes[1]]):
        bound = cat.bind_journey(journey(selected))
        assert bound.geometry_id is None and bound.corridor_binding is None

def test_policy_other_corridor_and_source_hash(tmp_path):
    shutil.copytree(ROOT/'geometry',tmp_path/'geometry')
    policy_path=tmp_path/'geometry/reviewed_axis.json'
    policy=json.loads(policy_path.read_text(encoding='utf8'))
    policy['corridor_id']='second'; policy['geometry_prefix']='second-axis'
    policy_path.write_text(json.dumps(policy),encoding='utf8')
    cat=load_axis_catalog(policy_path,tmp_path)
    codes=list(cat.stations)
    assert cat.for_journey(cat.bind_journey(journey([codes[0],codes[-1]],'second')))
    with (tmp_path/'geometry/corridor.geojson').open('a',encoding='utf8') as f: f.write(' ')
    with pytest.raises(ValueError): load_axis_catalog(policy_path,tmp_path)

def test_forged_binding_and_conflicting_station_policy(tmp_path):
    cat=load_axis_catalog(ROOT/'geometry/reviewed_axis.json')
    codes=list(cat.stations)
    bound=cat.bind_journey(journey(['external',codes[0],codes[2]]))
    bad=bound.corridor_binding.model_copy(update={'chainages_m':[0.0, 1.0]})
    assert cat.for_journey(bound.model_copy(update={'corridor_binding':bad})) is None
    shutil.copytree(ROOT/'geometry',tmp_path/'geometry')
    path=tmp_path/'geometry/reviewed_axis.json'
    policy=json.loads(path.read_text(encoding='utf8'))
    policy['stations'][1]['station_id']=policy['stations'][0]['station_id']
    path.write_text(json.dumps(policy),encoding='utf8')
    with pytest.raises(ValueError): load_axis_catalog(path,tmp_path)

def test_nonfinite_claims_and_unsafe_raw_are_rejected(tmp_path):
    from rail_tracker.public_bindings import bind_thread
    cat=load_axis_catalog(ROOT/'geometry/reviewed_axis.json')
    codes=list(cat.stations)
    original=journey([codes[0],codes[2]])
    full=cat.bind_journey(original)
    for value in (float('nan'), float('inf')):
        badstop=full.stops[0].model_copy(update={'chainage_m': value})
        assert cat.for_journey(full.model_copy(update={'stops':[badstop,full.stops[1]]})) is None
        partial=cat.bind_journey(journey(['external',codes[0],codes[2]]))
        claim=partial.corridor_binding.model_copy(update={'chainages_m':[value,partial.corridor_binding.chainages_m[1]]})
        assert cat.for_journey(partial.model_copy(update={'corridor_binding':claim})) is None
    assert bind_thread(cat,original,{'cancelled':True}) == original
    shutil.copytree(ROOT/'geometry',tmp_path/'geometry')
    path=tmp_path/'geometry/reviewed_axis.json'
    policy=json.loads(path.read_text(encoding='utf8'))
    policy['stations'][0]['chainage_m']=float('nan')
    path.write_text(json.dumps(policy),encoding='utf8')
    with pytest.raises(ValueError): load_axis_catalog(path,tmp_path)

def test_legacy_bound_is_read_only_compatible():
    from rail_tracker.public_bindings import load_reference_catalog
    legacy=load_reference_catalog()
    axis=load_axis_catalog(ROOT/'geometry/reviewed_axis.json')
    item=journey(legacy.variants[0]['stations']).model_copy(update={'category':legacy.variants[0]['category']})
    bound=legacy.bind_journey(item)
    assert axis.for_journey(bound) == legacy.for_journey(bound)
    assert axis.get(bound.geometry_id,bound.geometry_version) is not None
    assert axis.for_journey(item) is None
    assert axis.bind_journey(item).geometry_id != bound.geometry_id
