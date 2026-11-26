import json
import subprocess
import sys
from pathlib import Path
import pytest
from pydantic import ValidationError
from rail_tracker.contracts import PositionSnapshot, PublicPositionSnapshot, PublicPositionsResponse, ErrorResponse, Selection, Journey

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = json.loads((ROOT / 'contracts/examples.json').read_text(encoding='utf-8'))

def test_examples():
    PublicPositionsResponse.model_validate(EXAMPLES['normal'])
    PublicPositionsResponse.model_validate(EXAMPLES['no_data'])
    ErrorResponse.model_validate(EXAMPLES['error'])
    ErrorResponse.model_validate(EXAMPLES['access_denied'])

def test_invalid_position_and_time():
    p = EXAMPLES['normal']['positions'][0].copy()
    for changes in ({'calculated_at': '2026-11-26T12:00:00'}, {'coordinates': [181, 55]}, {'coordinates': None}, {'missing_reason': 'no_data'}, {'coordinates': [float('nan'), 55]}, {'geometry_id': None}):
        with pytest.raises(ValidationError): PositionSnapshot.model_validate({**p, **changes})

def test_selection_limits():
    with pytest.raises(ValidationError): Selection(journey_ids=[str(i) for i in range(11)])
    with pytest.raises(ValidationError): Selection(journey_ids=['a', 'a'])
    with pytest.raises(ValidationError): Selection(journey_ids=[], polling_interval_seconds=60)

def test_generated_files_are_current():
    subprocess.run([sys.executable, str(ROOT / 'tools/generate_contracts.py'), '--check'], check=True)

def test_public_excludes_owner():
    p = EXAMPLES['normal']['positions'][0]
    for changes in ({'method': 'event_estimate'}, {'source': 'rzd'}):
        with pytest.raises(ValidationError): PublicPositionSnapshot.model_validate({**p, **changes})

def test_non_utc_is_normalized():
    p = {**EXAMPLES['normal']['positions'][0], 'calculated_at': '2026-11-26T15:00:00+03:00'}
    assert PositionSnapshot.model_validate(p).model_dump(mode='json')['calculated_at'] == '2026-11-26T12:00:00Z'

def test_examples_against_openapi_response_schema():
    jsonschema = pytest.importorskip('jsonschema')
    spec = json.loads((ROOT / 'contracts/openapi.json').read_text(encoding='utf-8'))
    def check(path, status, example):
        schema = spec['paths'][path]['get']['responses'][status]['content']['application/json']['schema']
        document = {'$ref': schema['$ref'], 'components': spec['components']}
        jsonschema.Draft202012Validator(document, format_checker=jsonschema.FormatChecker()).validate(example)
    for key in ('normal', 'no_data'):
        check('/api/v1/public/positions', '200', EXAMPLES[key])
    check('/api/v1/public/journeys/{journey_id}', '404', EXAMPLES['error'])
    check('/api/v1/owner/positions', '401', EXAMPLES['access_denied'])

def test_journey_geometry_pair_and_chainage():
    base = {'id':'j', 'corridor_id':'c', 'service_date':'2026-11-26', 'origin_timezone':'UTC', 'train_number':'1', 'category':'train', 'schedule_revision':'1', 'geometry_id':'g', 'geometry_version':None, 'stops':[]}
    with pytest.raises(ValidationError): Journey.model_validate(base)
    stop = {'station_id':'s', 'sequence':0, 'timezone':'UTC', 'kind':'stop', 'chainage_m':10, 'arrival_utc':None, 'departure_utc':None}
    base.update(geometry_version='v1', stops=[stop, {**stop, 'sequence':1, 'chainage_m':9}])
    with pytest.raises(ValidationError): Journey.model_validate(base)

def test_retry_after_in_openapi():
    spec = json.loads((ROOT / 'contracts/openapi.json').read_text(encoding='utf-8'))
    for operations in spec['paths'].values():
        for operation in operations.values():
            assert 'Retry-After' in operation['responses']['429']['headers']
