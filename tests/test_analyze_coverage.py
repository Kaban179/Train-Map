import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location('analyze_coverage', Path(__file__).resolve().parents[1] / 'tools/analyze_coverage.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_paginated_groups_require_contiguous_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(MODULE, 'DATA', tmp_path)
    monkeypatch.setattr(MODULE, 'PAIRS', ['sample_threads', 'example'])
    cache = tmp_path / 'cache'
    cache.mkdir()
    (tmp_path / 'sample_threads.json').write_text('{"requests": []}', encoding='utf-8')
    (tmp_path / 'sample_threads_summary.json').write_text('{"pages": [], "complete": true}', encoding='utf-8')
    params = {'station': 's1', 'date': '2026-11-27', 'transport_types': 'train', 'event': 'departure', 'offset': 0}
    request = {'endpoint': 'schedule', 'params': params}
    (tmp_path / 'example.json').write_text(json.dumps({'requests': [request]}), encoding='utf-8')
    page = {'cache': 'a.json', 'total': 2, 'rows': 1}
    (tmp_path / 'example_summary.json').write_text(json.dumps({'pages': [page], 'complete': True}), encoding='utf-8')
    raw = {'schedule': [{'thread': {'uid': 'u1', 'title': 'A — B'}, 'departure': '2026-11-27T12:00:00+03:00'}]}
    (cache / 'a.json').write_text(json.dumps(raw), encoding='utf-8')
    result, _ = MODULE.analyze()
    assert result['schedule_groups'][0]['pagination_complete'] is False
    assert result['daily_distinct_candidate_uid_counts']['2026-11-27'] == 1
    assert result['coverage_confirmed'] is False
    assert result['one_day_replay']['cold_started_with_empty_data_cache'] is True
    assert result['one_day_replay']['ledger_without_errors_or_night_corrections']['cold']['D'] == 1
    assert result['one_day_replay']['coverage_proven'] is False


def complete_scope_groups():
    return [{'station': station, 'date': day, 'transport': kind, 'event': event, 'pagination_complete': True}
            for day in ('2026-11-26', '2026-11-27', '2026-11-28', '2026-11-29')
            for kind in ('train', 'suburban')
            for event, stations in ((('departure', MODULE.STATIONS), ('arrival', MODULE.TERMINALS)) if day in ('2026-11-27', '2026-11-28') else (('departure', MODULE.ANCHORS),))
            for station in stations]


def test_station_replacement_does_not_satisfy_scope():
    groups = complete_scope_groups()
    assert MODULE.station_scope_complete(groups)
    next(g for g in groups if g['date'] == '2026-11-27' and g['event'] == 'departure')['station'] = 'unknown'
    assert not MODULE.station_scope_complete(groups)


def test_anchor_replacement_does_not_satisfy_scope():
    groups = complete_scope_groups()
    assert MODULE.station_scope_complete(groups)
    next(g for g in groups if g['date'] == '2026-11-26')['station'] = 'unknown'
    assert not MODULE.station_scope_complete(groups)
