"""Summarize cached stage-two evidence without publishing source responses."""
import json
import hashlib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data/stage2'
PAIRS = ['departures', 'remaining_pages', 'sample_threads', 'internal15', 'internal_follow', 'internal_last', 'night_threads', 'night_last', 'night_missing', 'catalog_0', 'catalog_1', 'catalog_more_0', 'catalog_retry', 'catalog_finish', 'mcd_station', 'terminal_arrivals', 'terminal_pages', 'new_template_0', 'template_retry', 'template_retry2', 'template_final', 'ambiguity_threads']


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


STATIONS = set('s2006004 s9603505 s9603458 s9603256 s9603478 s9603877 s9878110 s9603663 s9603401 s9603638 s9603404 s9603406 s9603486 s9603604 s9600212 s9603668 s9603761 s9603411 s9602925 s9603765 s9603468 s9603714 s9603732 s9603708 s9603744 s9603436 s9602944'.split())
TERMINALS = set('s2006004 s9600212 s9602925 s9602944 s9603468 s9603486'.split())
ANCHORS = set('s2006004 s9600212 s9602944'.split())


def station_scope_complete(groups):
    expected = {(station, day, kind, event)
                for day in ('2026-11-27', '2026-11-28')
                for kind in ('train', 'suburban')
                for event, stations in (('departure', STATIONS), ('arrival', TERMINALS))
                for station in stations}
    expected |= {(station, day, kind, 'departure')
                 for day in ('2026-11-26', '2026-11-29')
                 for kind in ('train', 'suburban') for station in ANCHORS}
    actual = {(g['station'], g['date'], g['transport'], g['event'])
              for g in groups if g['date'] in ('2026-11-26', '2026-11-27', '2026-11-28', '2026-11-29')
              and g['pagination_complete']}
    return actual == expected


def analyze():
    groups = defaultdict(list)
    schedule_pages = {}
    page_evidence = {}
    thread_evidence = {}
    threads = []
    for name in PAIRS:
        requests = load(DATA / (name + '.json'))['requests']
        summary = load(DATA / (name + '_summary.json'))
        if len(summary['pages']) > len(requests) or (not summary['complete'] and name not in {'night_threads', 'catalog_more_0', 'new_template_0', 'template_retry'}):
            raise ValueError('incomplete manifest: ' + name)
        for request, page in zip(requests, summary['pages']):
            cache_path = DATA / 'cache' / page['cache']
            raw = load(cache_path)
            evidence = {'request': request, 'cache': page['cache'], 'sha256': hashlib.sha256(cache_path.read_bytes()).hexdigest(), 'http_status': 200, 'file_mtime_utc': datetime.fromtimestamp(cache_path.stat().st_mtime, timezone.utc).isoformat()}
            params = request['params']
            if request['endpoint'] == 'schedule':
                key = tuple(params[k] for k in ('station', 'date', 'transport_types', 'event'))
                groups[key].append((params['offset'], page, raw))
                schedule_pages[(key, params['offset'])] = raw
                page_evidence[(key, params['offset'])] = evidence
            elif request['endpoint'] == 'thread':
                threads.append((params, raw))
                thread_evidence[(params['uid'], params['date'])] = evidence
    public_groups, private_groups = [], []
    daily = defaultdict(set)
    schedule_events = []
    interval_rows = 0
    for key, pages in sorted(groups.items()):
        pages.sort(key=lambda x: x[0])
        expected = 0
        total = pages[0][1]['total']
        rows = []
        valid = isinstance(total, int)
        for offset, page, raw in pages:
            values = raw.get('schedule', [])
            interval_rows += len(raw.get('interval_schedule') or [])
            valid &= offset == expected and page['total'] == total and page['rows'] == len(values)
            expected += len(values)
            rows.extend(values)
        valid &= expected == total
        uids = {r.get('thread', {}).get('uid') for r in rows} - {None}
        variants = {(r.get('thread', {}).get('uid'), r.get('thread', {}).get('title'), r.get('stops')) for r in rows}
        daily[key[1]].update(uids)
        for row in rows:
            schedule_events.append((key, row.get('thread', {}).get('uid'), row.get(key[3])))
        public_groups.append({'station': key[0], 'date': key[1], 'transport': key[2], 'event': key[3], 'pages': len(pages), 'rows': len(rows), 'uids': len(uids), 'uid_title_stops_candidates': len(variants), 'pagination_complete': bool(valid)})
        private_groups.append({'group': key, 'uids': sorted(uids), 'variants': sorted(variants, key=str)})
    corridors = []
    mismatches = 0
    thread_detail = []
    for params, raw in threads:
        stops = raw.get('stops', [])
        codes = [x.get('station', {}).get('code') for x in stops]
        if 's2006004' in codes and 's9602944' in codes:
            a, b = codes.index('s2006004'), codes.index('s9602944')
            seq = stops[min(a,b):max(a,b)+1]
            corridors.append([(x['station'].get('code'), x['station'].get('title')) for x in seq])
        first = next((x.get('departure') or x.get('arrival') for x in stops if x.get('departure') or x.get('arrival')), None)
        mismatch = bool(first and first[:10] != params['date'])
        mismatches += mismatch
        thread_detail.append({'request': params, 'title': raw.get('title'), 'first_time': first, 'origin_date_differs': mismatch, 'stations': codes})
    stations = {code: title for seq in corridors for code, title in seq if code}
    comparisons = []
    original = {(r['params']['uid'], r['params']['date']) for r in load(DATA / 'sample_threads.json')['requests']}
    for params, raw in threads:
        if (params['uid'], params['date']) not in original:
            continue
        stop_by_code = {x.get('station', {}).get('code'): x for x in raw.get('stops', [])}
        for key, uid, event_time in schedule_events:
            if uid != params['uid'] or key[1] != params['date'] or key[0] not in stop_by_code or not event_time:
                continue
            thread_time = stop_by_code[key[0]].get(key[3])
            if thread_time:
                same = event_time[:19].replace('T', ' ') == thread_time[:19].replace('T', ' ')
                comparisons.append({'uid': uid, 'station': key[0], 'date': key[1], 'event': key[3], 'schedule': event_time, 'thread': thread_time, 'same': same})
    anchor_checks = []
    for params, raw in threads:
        stop_by_code = {x.get('station', {}).get('code'): x for x in raw.get('stops', [])}
        for key, uid, event_time in schedule_events:
            if uid != params['uid'] or key[0] not in stop_by_code or not event_time:
                continue
            thread_time = stop_by_code[key[0]].get(key[3])
            if thread_time:
                delta = datetime.fromisoformat(event_time[:19]) - datetime.fromisoformat(thread_time[:19])
                anchor_checks.append({'uid': uid, 'date': key[1], 'station': key[0], 'event': key[3], 'clock_matches': delta.total_seconds() % 86400 == 0})
    thread_versions = defaultdict(dict)
    for params, raw in threads:
        stops = raw.get('stops', [])
        base = next((x.get('departure') or x.get('arrival') for x in stops if x.get('departure') or x.get('arrival')), None)
        if not base:
            continue
        base_dt = datetime.fromisoformat(base[:19])
        signature = []
        for stop in stops:
            values = []
            for event in ('arrival', 'departure'):
                value = stop.get(event)
                values.append(None if not value else (datetime.fromisoformat(value[:19]) - base_dt).total_seconds())
            signature.append((stop.get('station', {}).get('code'), *values))
        thread_versions[params['uid']][params['date']] = signature
    version_pairs = []
    for uid, versions in thread_versions.items():
        if '2026-11-27' in versions and '2026-11-28' in versions:
            version_pairs.append({'uid': uid, 'equal_relative_stops_and_times': versions['2026-11-27'] == versions['2026-11-28']})
    known = {(p['uid'], p['date']) for p, _ in threads}
    targets = set()
    for c in comparisons:
        if not c['same']:
            delta = datetime.fromisoformat(c['schedule'][:19]) - datetime.fromisoformat(c['thread'][:19])
            if delta.seconds == 0:
                targets.add((c['uid'], (datetime.fromisoformat(c['date']) + delta).date().isoformat()))
    corrected = []
    for uid, day in sorted(targets):
        for params, raw in threads:
            if (params['uid'], params['date']) != (uid, day):
                continue
            stops = {x.get('station', {}).get('code'): x for x in raw.get('stops', [])}
            for c in comparisons:
                if c['uid'] == uid and not c['same'] and c['station'] in stops and (datetime.fromisoformat(c['date']) + (datetime.fromisoformat(c['schedule'][:19]) - datetime.fromisoformat(c['thread'][:19]))).date().isoformat() == day:
                    value = stops[c['station']].get(c['event'])
                    if value:
                        corrected.append({'uid': uid, 'date': day, 'same': c['schedule'][:19].replace('T', ' ') == value[:19].replace('T', ' ')})
    grouped_events = defaultdict(set)
    per_uid_station = defaultdict(set)
    for key, uid, timestamp in schedule_events:
        if uid and timestamp:
            grouped_events[(key[1], uid)].add((key[0], key[3], timestamp))
            per_uid_station[(key[1], uid, key[0], key[3])].add(timestamp)
    ambiguous = defaultdict(set)
    for (day, uid, station, event), stamps in per_uid_station.items():
        if len(stamps) > 1:
            ambiguous[day].add(uid)
    cross_midnight = defaultdict(set)
    for (day, uid), events in grouped_events.items():
        if any(t[:10] != day for _, _, t in events):
            cross_midnight[day].add(uid)
    actual_event_dates = defaultdict(set)
    for key, uid, timestamp in schedule_events:
        if uid and timestamp:
            actual_event_dates[timestamp[:10]].add(uid)
    station_set = set(stations) | {'s9603458'}
    coverage_candidates = defaultdict(lambda: defaultdict(int))
    unresolved = defaultdict(list)
    for (day, uid), events in grouped_events.items():
        served = {station for station, _, _ in events if station in station_set}
        if len(served) >= 2:
            coverage_candidates[day]['at_least_two_sampled_stations'] += 1
        elif served:
            coverage_candidates[day]['one_sampled_station'] += 1
            unresolved[day].append(uid)
    single_lookup_candidates = defaultdict(set)
    single_reasons = defaultdict(lambda: defaultdict(set))
    for key, uid, timestamp in schedule_events:
        if uid in unresolved.get(key[1], []):
            reason = 'moscow_terminal_train' if key[0] == 's2006004' and key[2] == 'train' else 'other_single_station'
            single_reasons[key[1]][reason].add(uid)
            if timestamp and timestamp[:10] in ('2026-11-27', '2026-11-28'):
                single_lookup_candidates[timestamp[:10]].add(uid)
    origin_candidates = defaultdict(set)
    for key, pages in groups.items():
        for _, _, raw in pages:
            for row in raw.get('schedule', []):
                t = row.get('thread', {})
                origin = (t.get('title') or '').split(' — ')[0].strip().casefold()
                for code, title in stations.items():
                    if title and origin == title.casefold():
                        origin_candidates[code].add(t.get('uid'))
    refresh = {'attempted': 0, 'completed': 0, 'same_schedule_pages': 0, 'changed_schedule_pages': 0, 'changed_pagination_pages': 0, 'full_scenario_complete': False}
    refreshed_groups = defaultdict(list)
    refreshed_schedule_pages = {}
    refreshed_evidence = {}
    prior_uids, refresh_uids = set(), set()
    for (key, offset), raw in schedule_pages.items():
        if key[1] == '2026-11-27':
            prior_uids.update(row.get('thread', {}).get('uid') for row in raw.get('schedule', []))
    for name in ('refresh_0', 'refresh_1', 'refresh_2'):
        refresh_path = DATA / (name + '_summary.json')
        if not refresh_path.exists():
            continue
        summary = load(refresh_path)
        requests = load(DATA / (name + '.json'))['requests']
        refresh['attempted'] += summary['attempted']['D']
        refresh['completed'] += len(summary['pages'])
        for request, page in zip(requests, summary['pages']):
            params = request['params']
            key = tuple(params[k] for k in ('station', 'date', 'transport_types', 'event'))
            previous = schedule_pages[(key, params['offset'])]
            current = load(DATA / 'cache' / page['cache'])
            refreshed_schedule_pages[(key, params['offset'])] = current
            cache_path = DATA / 'cache' / page['cache']
            refreshed_evidence[(key, params['offset'])] = {'request': request, 'cache': page['cache'], 'sha256': hashlib.sha256(cache_path.read_bytes()).hexdigest(), 'http_status': 200, 'file_mtime_utc': datetime.fromtimestamp(cache_path.stat().st_mtime, timezone.utc).isoformat()}
            refresh['same_schedule_pages' if previous.get('schedule') == current.get('schedule') else 'changed_schedule_pages'] += 1
            refresh['changed_pagination_pages'] += previous.get('pagination') != current.get('pagination')
            refresh_uids.update(row.get('thread', {}).get('uid') for row in current.get('schedule', []))
            refreshed_groups[key].append((params['offset'], page))
    complete_groups = 0
    for key, pages in refreshed_groups.items():
        pages.sort()
        expected = 0
        total = pages[0][1]['total']
        valid = isinstance(total, int)
        for offset, page in pages:
            valid &= offset == expected and page['total'] == total and page['rows'] is not None
            expected += page['rows'] or 0
        complete_groups += bool(valid and expected == total)
    refresh.update(groups=len(refreshed_groups), complete_groups=complete_groups,
                   added_uids=len(refresh_uids - prior_uids - {None}), removed_uids=len(prior_uids - refresh_uids - {None}))
    refresh['full_scenario_complete'] = len(refreshed_groups) == 66 and complete_groups == 66
    latest_anchor_checks = []
    latest_events = [(key, uid, timestamp) for key, uid, timestamp in schedule_events if key[1] != '2026-11-27']
    for (key, offset), raw in refreshed_schedule_pages.items():
        for row in raw.get('schedule', []):
            latest_events.append((key, row.get('thread', {}).get('uid'), row.get(key[3])))
    for params, raw in threads:
        stop_by_code = {x.get('station', {}).get('code'): x for x in raw.get('stops', [])}
        for key, uid, event_time in latest_events:
            if uid != params['uid'] or key[0] not in stop_by_code or not event_time:
                continue
            thread_time = stop_by_code[key[0]].get(key[3])
            if thread_time:
                delta = datetime.fromisoformat(event_time[:19]) - datetime.fromisoformat(thread_time[:19])
                latest_anchor_checks.append({'uid': uid, 'day': key[1], 'station': key[0], 'event': key[3], 'clock_matches': delta.total_seconds() % 86400 == 0})
    # The long all-stop thread supplies an ordered base; other observations add
    # branch stops without claiming a surveyed track geometry.
    inventory = list(corridors[0]) if corridors else []
    for after, code, title, source in [
        ('s9603505', 's9603458', 'Петровско-Разумовская (МЦД-3)', 'mos-2024-and-api-zero'),
        ('s9878110', 's9603663', stations.get('s9603663'), 'sampled-thread')]:
        index = next((i for i, pair in enumerate(inventory) if pair[0] == after), None)
        if index is not None and title:
            inventory.insert(index + 1, (code, title))
    inventory_detail = {'ordered_stations': [{'code': code, 'title': title, 'evidence': ('control-mcd3-and-empty-api' if code == 's9603458' else 'api-thread-stops')} for code, title in inventory],
        'control_sources': ['https://www.mos.ru/upload/documents/files/9690/Itogi_raboti_Transportnogo_kompleksa_goroda_Moskvi_v_2024_gody_i.pdf', 'https://transport.mos.ru/mostrans/all_news/130643', 'https://transport.mos.ru/mostrans/all_news/112468'],
        'local_evidence': ['sample_threads.json', 'sample_threads_summary.json', 'missing_station.json', 'missing_station_summary.json', 'mcd_station.json', 'mcd_station_summary.json'],
        'exclusions': ['Petrovsko-Razumovskaya MCD-1 belongs to a different line.', 'Rizhskaya was reported closed; no service included without API evidence.'],
        'order_caveat': 'Operational station order from sampled service and MCD control; not a track geometry or proof of every operating branch.'}
    inventory_hash = hashlib.sha256(json.dumps(inventory_detail, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    exception_cases = []
    for day in ('2026-11-27', '2026-11-28'):
        for uid in sorted(ambiguous.get(day, set())):
            observed = []
            for (query_day, candidate, station, event), stamps in per_uid_station.items():
                if query_day == day and candidate == uid and len(stamps) > 1:
                    observed.append({'station': station, 'event': event, 'times': sorted(stamps)})
            matches = []
            for params, raw in threads:
                if params['uid'] != uid:
                    continue
                by_station = {x.get('station', {}).get('code'): x for x in raw.get('stops', [])}
                for obs in observed:
                    stop = by_station.get(obs['station'], {})
                    source_time = stop.get(obs['event'])
                    if source_time:
                        for t in obs['times']:
                            if t[:19].replace('T', ' ') == source_time[:19].replace('T', ' '):
                                matches.append({'event': t, 'thread_date': params['date'], 'station': obs['station'], 'kind': obs['event']})
            unique_events = {(x['station'], x['event'], t) for x in observed for t in x['times']}
            matched_events = {(x['station'], x['kind'], x['event']) for x in matches}
            exception_cases.append({'query_date': day, 'uid': uid, 'observed': observed, 'matches': matches, 'all_events_matched': unique_events <= matched_events})
    replay_groups = [g for g in public_groups if g['date'] in ('2026-11-27', '2026-11-28')]
    replay_29_groups = [g for g in public_groups if g['date'] == '2026-11-29']
    # Replay one active date plus the previous/next anchor schedules. Inventory is
    # explicit static config. The cache starts empty; threads expire after 48 h.
    anchors = {'s2006004', 's9600212', 's9602944'}
    def keys_for(day, active):
        return {k for k in groups if k[1] == day and (active or (k[0] in anchors and k[3] == 'departure'))}
    def count_pages(keys):
        return sum(len(refreshed_groups[k]) if k[1] == '2026-11-27' and k in refreshed_groups else len(groups[k]) for k in keys)
    previous_keys = keys_for('2026-11-26', False)
    current_keys = keys_for('2026-11-27', True)
    next_keys = keys_for('2026-11-28', False)
    next_active = keys_for('2026-11-28', True)
    next_anchors = keys_for('2026-11-29', False)
    current_candidates = set(single_lookup_candidates.get('2026-11-27', set())) - (prior_uids - refresh_uids)
    next_candidates = set(single_lookup_candidates.get('2026-11-28', set()))
    available_uids = {params['uid'] for params, _ in threads}
    cold_time = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    refresh_time = cold_time + timedelta(hours=24)
    ttl = timedelta(hours=48)
    cache = {uid: cold_time for uid in current_candidates if uid in available_uids}
    hits = {uid for uid in next_candidates if uid in cache and refresh_time - cache[uid] < ttl}
    new_uids = next_candidates - hits
    replay_ledger = {'cold': {'D': count_pages(previous_keys | current_keys | next_keys), 'T': len(current_candidates), 'S': 0},
                     'regular': {'D': count_pages(keys_for('2026-11-27', False) | next_active | next_anchors), 'T': len(new_uids), 'S': 0}}
    for value in replay_ledger.values():
        value['Q'] = value['D'] + value['T'] + value['S']
    replay = {'method': 'offline replay of measured pages and thread identities; not live run', 'timezone': 'UTC', 'inventory': 'static local config',
              'schedule_ttl_hours': 24, 'template_ttl_hours': 48, 'refresh_interval_hours': 24, 'window': 'one active date and previous/next boundary departure anchors',
              'cold_started_with_empty_data_cache': True, 'cold_time': cold_time.isoformat(), 'regular_time': refresh_time.isoformat(),
              'cold_missing_template_uids': len(current_candidates - available_uids), 'regular_missing_template_uids': len(new_uids - available_uids),
              'regular_template_cache_hits': len(hits), 'next_expiry_case_same_observed_uid_set_Q': replay_ledger['regular']['D'] + len(next_candidates), 'next_expiry_case_note': 'hypothetical same observed 28 UID set with all templates expired, not a measured 29-date cycle', 'ledger_without_errors_or_night_corrections': replay_ledger,
              'observed_additional_template_failures': 2, 'observed_additional_night_corrections': 2, 'observed_additional_schedule_failures': 2,
              'coverage_proven': False, 'limitations': ['Observed corpus only; no guarantee for later dates or changes.', 'Adjacent boundary anchors may miss a train crossing without an event at any anchor.', 'Inventory branch completeness has not been independently established.']}
    selected_keys = previous_keys | current_keys | next_keys | next_active | next_anchors
    replay_pages = []
    for k in sorted(selected_keys):
        page_map = refreshed_evidence if k[1] == '2026-11-27' and k in refreshed_groups else page_evidence
        replay_pages.extend(value for (group, offset), value in sorted(page_map.items()) if group == k)
    selected_uids = current_candidates | new_uids
    replay_threads = [value for (uid, day), value in sorted(thread_evidence.items()) if uid in selected_uids]
    replay_evidence = {'schedule_pages': replay_pages, 'thread_responses': replay_threads, 'response_status_note': 'HTTP 200 inferred from successfully persisted probe responses; failures recorded in batch summaries', 'time_note': 'file modification time is persistence time, not a measured provider timestamp'}
    replay['evidence_sha256'] = hashlib.sha256(json.dumps(replay_evidence, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    replay['conservative_cold_Q_with_observed_extra_attempts'] = replay_ledger['cold']['Q'] + 6
    replay['conservative_regular_Q_with_observed_extra_attempts'] = replay_ledger['regular']['Q'] + 6
    measured_profile = {'query_dates': ['2026-11-27', '2026-11-28'], 'departure_pages': 191, 'terminal_arrival_pages': 43, 'schedule_successes': 234, 'schedule_failed_attempts_in_collection': 2, 'unique_single_station_template_uids': 63, 'template_failed_attempts_in_collection': 2, 'additional_night_correction_requests': 2, 'station_reference_requests': 3, 'reconstructed_attempts_including_failures_and_corrections': 306, 'method': 'sum of measured components; not a separately executed cold run', 'complete_service_coverage_proven': False}
    gateway = {'available': False}
    gateway_detail = {}
    if (DATA / 'limit_gateway_schedules_summary.json').exists():
        gateway_groups = defaultdict(list)
        gateway_uids = defaultdict(set)
        for name in ('limit_gateway_schedules', 'limit_gateway_extra_pages'):
            manifest = load(DATA / (name + '.json'))['requests']
            summary = load(DATA / (name + '_summary.json'))
            for req, page in zip(manifest, summary['pages']):
                par = req['params']
                key = tuple(par[k] for k in ('station', 'date', 'transport_types', 'event'))
                raw = load(DATA / 'cache' / page['cache'])
                gateway_groups[key].append((par['offset'], page))
                gateway_uids[key[1]].update(row.get('thread', {}).get('uid') for row in raw.get('schedule', []))
        known_uids = set().union(*(set(g['uids']) for g in private_groups)) | {p['uid'] for p, _ in threads}
        discovered = set().union(*gateway_uids.values()) - known_uids - {None}
        complete = 0
        for key, pages in gateway_groups.items():
            pages.sort()
            expected = 0
            total = pages[0][1]['total']
            valid = isinstance(total, int)
            for offset, page in pages:
                valid &= offset == expected and page['total'] == total and page['rows'] is not None
                expected += page['rows'] or 0
            complete += bool(valid and expected == total)
        thread_manifest = load(DATA / 'limit_last_29.json')['requests']
        thread_summary = load(DATA / 'limit_last_29_summary.json')
        inspected = []
        for req, page in zip(thread_manifest, thread_summary['pages']):
            raw = load(DATA / 'cache' / page['cache'])
            stops = [x.get('station', {}).get('code') for x in raw.get('stops', [])]
            inspected.append({'uid': req['params']['uid'], 'request_date': req['params']['date'], 'corridor_station_stops': len(set(stops) & station_set), 'stops': stops, 'title': raw.get('title'), 'cache': page['cache']})
        gateway = {'available': True, 'groups': len(gateway_groups), 'complete_groups': complete, 'pages': sum(len(x) for x in gateway_groups.values()), 'candidate_uids_by_query_date': {k: len(v - {None}) for k,v in gateway_uids.items()}, 'distinct_new_uid_candidates': len(discovered), 'thread_responses': len(inspected), 'threads_without_catalogued_stops': sum(x['corridor_station_stops'] == 0 for x in inspected), 'remaining_candidate_uids_without_thread': len(discovered - {x['uid'] for x in inspected}), 'coverage_proven': False, 'limitation': 'No corridor passenger stops does not establish whether a route crosses a corridor track; topology is required.'}
        gateway_detail = {'new_uid_candidates': sorted(discovered), 'inspected_threads': inspected, 'groups': [{'key': k, 'offsets': [p[0] for p in v]} for k,v in gateway_groups.items()]}
    # Completeness is bounded to observed dates, configured station inventory and
    # the explicitly selected terminal-arrival and adjacent-anchor groups.
    replay['yandex_station_scope_complete_observed_dates'] = station_scope_complete(public_groups)
    replay['all_physical_transit_complete'] = False
    replay['service_plan'] = '27 departure stations both categories, six terminal arrival stations both categories per active date, three departure anchors both categories on adjacent dates; known corridor-observed transit included; gateway experiment excluded'
    result = {'accepted_scope': 'Station schedules and confirmed transit; exhaustive nonstop transit excluded by user on 2026-11-27', 'stage_verdict': 'READY_FOR_REVIEW', 'source': 'local cached responses, not a full corridor census', 'schedule_groups': public_groups, 'daily_distinct_candidate_uid_counts': {k: len(v) for k,v in sorted(daily.items())}, 'sampled_threads': len(threads), 'sampled_through_corridor_threads': len(corridors), 'sampled_station_count': len(stations), 'thread_origin_date_mismatches': mismatches, 'event_comparisons': len(comparisons), 'event_time_mismatches': sum(not c['same'] for c in comparisons), 'corrected_uid_date_targets': len(targets), 'corrected_targets_cached': len(targets & known), 'corrected_event_checks': len(corrected), 'corrected_event_matches': sum(c['same'] for c in corrected), 'sampled_station_exact_title_origin_candidate_counts': {k: len(v) for k,v in sorted(origin_candidates.items())}, 'latest_template_anchor_checks': len(latest_anchor_checks), 'latest_template_anchor_conflicts': sum(not x['clock_matches'] for x in latest_anchor_checks), 'template_anchor_checks': len(anchor_checks), 'template_anchor_clock_matches': sum(x['clock_matches'] for x in anchor_checks), 'template_anchor_clock_conflicts': sum(not x['clock_matches'] for x in anchor_checks), 'thread_weekday_weekend_comparisons': len(version_pairs), 'thread_weekday_weekend_equal_relative': sum(v['equal_relative_stops_and_times'] for v in version_pairs), 'station_inventory': {'count': len(inventory), 'detail_sha256': inventory_hash, 'api_thread_count': len(stations), 'mcd3_empty_schedule_count': 1, 'fully_proven_topology': False}, 'repeated_event_cases': {'cases': len(exception_cases), 'all_observed_events_matched_cases': sum(c['all_events_matched'] for c in exception_cases)}, 'gateway_probe': gateway, 'one_day_replay': replay, 'rolling_replay': {'cache_ttl_hours': 48, 'refresh_interval_hours': 24, 'days_in_window': 2, 'measured_group_count_per_date': 66, 'groups_available_2026_11_29': len(replay_29_groups), 'groups_missing_2026_11_29': 66 - len(replay_29_groups), 'minimum_missing_requests': 66 - len(replay_29_groups), 'latest_27_groups_refreshed': refresh['complete_groups'], 'observed_corpus_regular_27_28_schedule_page_cost': 234, 'scope': 'component replay, not a measured next-day rolling cycle'}, 'measured_bootstrap_profile': measured_profile, 'refresh_measurement': refresh, 'actual_event_date_candidate_uid_counts': {d: len(u) for d,u in sorted(actual_event_dates.items())}, 'schedule_interval_rows': interval_rows, 'single_station_reason_counts': {d: {r: len(u) for r,u in v.items()} for d,v in single_reasons.items()}, 'single_station_uid_event_date_candidate_counts': {d: len(u) for d,u in single_lookup_candidates.items()}, 'candidate_station_join_counts': {k: dict(v) for k,v in sorted(coverage_candidates.items())}, 'ambiguous_repeated_station_event_uid_counts': {k: len(v) for k,v in sorted(ambiguous.items())}, 'station_event_date_diff_uid_counts': {k: len(v) for k,v in sorted(cross_midnight.items())}, 'coverage_confirmed': False, 'Q_cold': None, 'Q_regular': None, 'limitations': ['Candidates include services outside the corridor; UID counts are not T.', 'A sample of thread stops cannot establish all corridor stations, origins or variants.', 'Request date and station event date do not necessarily identify origin date.', 'The 27-date refresh covers the measured 66 groups, not a proven complete service census.']}
    private = {'schedule_groups': private_groups, 'sampled_threads': thread_detail, 'sampled_corridor_sequences': corridors, 'station_inventory': inventory_detail, 'gateway_probe': gateway_detail, 'one_day_replay_evidence': replay_evidence, 'one_day_replay_keys': {'previous': sorted(previous_keys), 'cold_active': sorted(current_keys), 'cold_next': sorted(next_keys), 'regular_active': sorted(next_active), 'regular_next': sorted(next_anchors), 'cold_template_uids': sorted(current_candidates), 'regular_new_template_uids': sorted(new_uids)}, 'repeated_event_cases': exception_cases, 'station_titles': stations, 'event_comparisons': comparisons, 'thread_version_pairs': version_pairs, 'template_anchor_checks': anchor_checks, 'latest_template_anchor_checks': latest_anchor_checks, 'one_station_candidate_uids': dict(unresolved), 'single_station_lookup_candidates_event_date_not_origin': {d: sorted(u) for d,u in single_lookup_candidates.items()}, 'ambiguous_uid_groups': {k: sorted(v) for k,v in ambiguous.items()}, 'station_date_diff_uid_groups': {k: sorted(v) for k,v in cross_midnight.items()}, 'corrected_targets': sorted(targets), 'corrected_checks': corrected, 'exact_title_origin_candidate_uids': {k: sorted(v - {None}) for k,v in origin_candidates.items()}}
    return result, private


if __name__ == '__main__':
    public, private = analyze()
    (ROOT / 'research/yandex_probe/analysis.json').write_text(json.dumps(public, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (DATA / 'analysis_private.json').write_text(json.dumps(private, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'groups': len(public['schedule_groups']), 'complete_groups': sum(g['pagination_complete'] for g in public['schedule_groups']), 'daily_candidates': public['daily_distinct_candidate_uid_counts'], 'sampled_station_count': public['sampled_station_count'], 'origin_date_mismatches': public['thread_origin_date_mismatches']}, ensure_ascii=False))




