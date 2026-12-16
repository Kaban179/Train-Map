"""Bounded, atomic Yandex collection; no network calls from the HTTP service."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
import hashlib
import json
import logging

from rail_tracker.public_normalize import normalize_thread
from rail_tracker.schedule_probe import ProbeClient, ProbeError
from rail_tracker.quota import QuotaError, DEFAULT_REQUEST_LIMIT, RollingQuotaLedger
from rail_tracker.public_bindings import raw_response_allows_binding


class ProductionLedger:
    """Apply the routine ceiling atomically even to a research ledger."""
    def __init__(self, ledger, *, provider_limits_only=False, request_limit=DEFAULT_REQUEST_LIMIT, job=None):
        self.ledger = ledger
        self.provider_limits_only = provider_limits_only
        self.request_limit = request_limit
        self.job = job

    def reserve(self):
        options = {'max_ceiling': self.request_limit}
        if self.provider_limits_only:
            options['provider_limits_only'] = True
        if self.job is not None:
            options['job'] = self.job
        return self.ledger.reserve(**options)

    def snapshot(self):
        if isinstance(self.ledger, RollingQuotaLedger):
            return self.ledger.snapshot(provider_limits_only=self.provider_limits_only, max_ceiling=self.request_limit)
        result = self.ledger.snapshot()
        result['remaining'] = min(result['remaining'], max(0, self.request_limit - result['used']))
        return result

    def block_until(self, until):
        return self.ledger.block_until(until)


class SourceJobYield(Exception):
    """The current slice has consumed its turn; cached pages are checkpoints."""


def collect(client: ProbeClient, store, groups, *, corridor_id, timezone_name,
            approved_aliases=None, new_departure_confirmations=None, source_jobs=None, now=None, geometry_catalog=None, thread_limit=100, allow_partial_threads=False, diagnostics=None, station_only=False, schedule_refresh_since=None, active_window=None, source_job_limit=None, fresh_thread_limit=None):
    try:
        return _collect(client, store, groups, corridor_id=corridor_id, timezone_name=timezone_name,
                        approved_aliases=approved_aliases, new_departure_confirmations=new_departure_confirmations, source_jobs=source_jobs, now=now, geometry_catalog=geometry_catalog, thread_limit=thread_limit, allow_partial_threads=allow_partial_threads, diagnostics=diagnostics, station_only=station_only, schedule_refresh_since=schedule_refresh_since, active_window=active_window, source_job_limit=source_job_limit, fresh_thread_limit=fresh_thread_limit)
    except SourceJobYield:
        raise
    except Exception:
        store.record_failure(now or datetime.now(timezone.utc))
        raise


def _collect(client: ProbeClient, store, groups, *, corridor_id, timezone_name,
            approved_aliases=None, new_departure_confirmations=None, source_jobs=None, now=None, geometry_catalog=None, thread_limit=100, allow_partial_threads=False, diagnostics=None, station_only=False, schedule_refresh_since=None, active_window=None, source_job_limit=None, fresh_thread_limit=None):
    """Fetch all declared groups and dated threads before publishing anything.

    Groups are explicit station/date/category/event dictionaries. A group is not
    a claim of complete corridor coverage; publication is always partial.
    """
    if not isinstance(client.ledger, ProductionLedger):
        raise ValueError('production quota guard required')
    if not isinstance(groups, list) or not groups:
        raise ValueError('nonempty groups required')
    if type(thread_limit) is not int or not 0 <= thread_limit <= 100:
        raise ValueError('invalid thread limit')
    if fresh_thread_limit is not None and (type(fresh_thread_limit) is not int or not 0 <= fresh_thread_limit <= thread_limit):
        raise ValueError('invalid fresh thread limit')
    approved_aliases = approved_aliases or {}
    new_departure_confirmations = new_departure_confirmations or []
    receipt = now or datetime.now(timezone.utc)
    if receipt.tzinfo is None or receipt.utcoffset() is None:
        raise ValueError('aware collection timestamp required')

    active_job = None
    thread_jobs = {}
    source_times = []
    schedule_times = []
    fetched = []
    if source_job_limit is not None and (type(source_job_limit) is not int or source_job_limit < 1):
        raise ValueError('invalid source job limit')
    def make_cache_key(endpoint, params):
        return hashlib.sha256(json.dumps([endpoint, params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def request(endpoint, params):
        key = make_cache_key(endpoint, params)
        cached = store.cache_get(key, receipt, 86400 if endpoint == 'schedule' else 172800)
        if cached is not None and endpoint == 'schedule' and schedule_refresh_since is not None and cached[0] < schedule_refresh_since:
            cached = None
        if cached is not None:
            source_times.append(cached[0])
            if endpoint == 'schedule':
                schedule_times.append(cached[0])
            return cached[1], None, cached[0]
        if source_job_limit is not None and len(fetched) >= source_job_limit:
            raise SourceJobYield()
        try:
            for name in ('httpx', 'httpcore', 'httpcore.connection', 'httpcore.http11', 'httpcore.http2', 'httpcore.proxy', 'httpcore.socks_proxy'):
                logging.getLogger(name).disabled = True
            if diagnostics is not None and source_job_limit is not None:
                diagnostics['source_requests'] = diagnostics.get('source_requests', 0) + 1
                if endpoint == 'thread':
                    diagnostics['thread_requests'] = diagnostics.get('thread_requests', 0) + 1
            old_job = client.ledger.job
            client.ledger.job = active_job
            try:
                result = client.request(endpoint, params)
            finally:
                client.ledger.job = old_job
            encoded = json.dumps(result, ensure_ascii=False)
            if client._key in encoded:
                raise ProbeError('unsafe source response')
            source_times.append(receipt)
            if endpoint == 'schedule':
                schedule_times.append(receipt)
            fetched.append(True)
            return result, key, receipt
        except Exception as exc:
            if not (endpoint == 'thread' and (isinstance(exc, QuotaError) or isinstance(exc, ProbeError) and exc.status_code == 404)):
                store.record_failure(receipt)
            raise
    requests = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) != {'station', 'date', 'category', 'event'}:
            raise ValueError('invalid group')
        station, day, category, event = (group[k] for k in ('station', 'date', 'category', 'event'))
        if not isinstance(station, str) or not station or category not in ('train', 'suburban') or event not in ('arrival', 'departure'):
            raise ValueError('invalid group')
        if client._key in station:
            raise ValueError('invalid station')
        date.fromisoformat(day)
        requests.add((station, day, category, event))
    if len(requests) != len(groups):
        raise ValueError('duplicate group')
    threads = set()
    observations = []
    for station, day, category, event in sorted(requests):
        active_job = source_jobs[(station, day, category, event)] if source_jobs is not None else client.ledger.job
        offset, total = 0, None
        while True:
            response, cache_key, source_at = request('schedule', {'station': station, 'date': day, 'transport_types': category,
                'event': event, 'limit': 100, 'offset': offset, 'format': 'json'})
            pagination, rows = response.get('pagination'), response.get('schedule')
            if not isinstance(pagination, dict) or not isinstance(rows, list):
                raise ProbeError('invalid schedule response')
            count = pagination.get('total')
            if type(count) is not int or count < 0 or pagination.get('offset') != offset or pagination.get('limit') != 100 or len(rows) > 100 or offset + len(rows) > count or (total is not None and total != count):
                raise ProbeError('invalid pagination')
            total = count
            for index, row in enumerate(rows):
                thread = row.get('thread') if isinstance(row, dict) else None
                uid = thread.get('uid') if isinstance(thread, dict) else None
                if not isinstance(uid, str) or not uid:
                    raise ProbeError('invalid thread reference')
                number = thread.get('number')
                if not isinstance(number, str) or not number.strip() or thread.get('transport_type') != category:
                    raise ProbeError('invalid schedule identity')
                def timestamp(value):
                    if value is None:
                        return None
                    if not isinstance(value, str):
                        raise ProbeError('invalid event time')
                    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo(timezone_name))).astimezone(timezone.utc)
                arrival, departure = timestamp(row.get('arrival')), timestamp(row.get('departure'))
                if (arrival if event == 'arrival' else departure) is None or (arrival and departure and arrival > departure):
                    raise ProbeError('invalid queried event')
                evidence = [station, day, category, event, offset, index, uid, number,
                            arrival.isoformat() if arrival else None, departure.isoformat() if departure else None]
                oid = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
                title = thread.get('title') or ''
                if not isinstance(title, str):
                    raise ProbeError('invalid title')
                obs = dict(id=oid, corridor_id=corridor_id, source='yandex', train_number=number,
                           category=category, station_id=station, arrival_utc=arrival, departure_utc=departure,
                           query_date=day, query_event=event, received_at=source_at,
                           linked_journey_id=None, missing_reason='unresolved_match')
                origin_day = thread.get('start_date', day)
                try:
                    origin_day = date.fromisoformat(origin_day).isoformat()
                except (TypeError, ValueError):
                    raise ProbeError('invalid thread start date') from None
                observations.append((obs, uid, origin_day, title))
                threads.add((uid, origin_day))
                if active_job is not None:
                    prior_job = thread_jobs.get((uid, origin_day))
                    if prior_job is None or active_job[0] < prior_job[0]:
                        thread_jobs[(uid, origin_day)] = active_job
            offset += len(rows)
            if offset != total and not rows:
                raise ProbeError('incomplete pagination')
            if cache_key is not None:
                store.cache_put(cache_key, receipt, response)
            if offset == total:
                break
    previous = store.read()
    identity_batch = store.identity_batch()
    try:
        prior_aliases = previous['aliases'] if previous else {}
        results = {}
        # Reconsider the window on every scheduled cycle. Cached responses remain
        # eligible outside it so that existing journeys are not lost.
        candidates = {}
        for obs, uid, day, _ in observations:
            distance = abs((obs[obs['query_event'] + '_utc'] - receipt).total_seconds())
            target = (uid, day)
            if active_window is not None and distance <= active_window:
                old = candidates.get(target)
                if old is None or distance < old[0]:
                    candidates[target] = (distance, obs['category'])
        cached_targets = set()
        for uid, day in threads if thread_limit and active_window is not None else ():
            params = {'uid': uid, 'date': day, 'format': 'json'}
            if (store.cache_get(make_cache_key('thread', params), receipt, 172800) is not None
                    or store.cache_get(make_cache_key('thread-not-found-v1', params), receipt, 3600) is not None):
                cached_targets.add((uid, day))
        if active_window is None:
            near = {(uid, day) for obs, uid, day, _ in observations
                    if abs((obs[obs['query_event'] + '_utc'] - receipt).total_seconds()) <= 7200}
            plan_key = make_cache_key('thread-selection-v3', [sorted(requests), thread_limit, sorted(threads)])
            saved = store.cache_get(plan_key, receipt, 86400)
            if saved is None:
                selected = sorted(threads, key=lambda target: (target not in near, target))[:thread_limit]
                store.cache_put(plan_key, receipt, selected)
            else:
                selected = [tuple(item) for item in saved[1]]
                if len(selected) > thread_limit or len(set(selected)) != len(selected) or not set(selected) <= threads:
                    raise ProbeError('invalid cached selection')
        else:
            queues = {category: sorted((target for target, (_, c) in candidates.items()
                                        if c == category and target not in cached_targets),
                                       key=lambda target: (candidates[target][0], target))
                      for category in ('train', 'suburban')}
            selected = sorted(cached_targets)
            fresh_limit = thread_limit if fresh_thread_limit is None else fresh_thread_limit
            while len(selected) - len(cached_targets) < fresh_limit and any(queues.values()):
                for category in ('train', 'suburban'):
                    if queues[category] and len(selected) - len(cached_targets) < fresh_limit:
                        selected.append(queues[category].pop(0))
        matches = {}
        binding_allowed = {}
        vetoed = set()
        seen = {}
        rejected = 0
        conflicted = set()
        pending = 0
        stop_reason = None
        unavailable = set()
        source_claims = {}
        for uid, day in threads - set(selected):
            if not thread_limit:
                unavailable.add((uid, day))
                continue
            params = {'uid': uid, 'date': day, 'format': 'json'}
            negative = store.cache_get(make_cache_key('thread-not-found-v1', params), receipt, 3600)
            if negative is None or negative[1] != {'status': 404}:
                unavailable.add((uid, day))
                if active_window is None or (uid, day) in candidates:
                    pending += 1
        for uid, day in selected:
            active_job = thread_jobs.get((uid, day)) if source_jobs is not None else client.ledger.job
            params = {'uid': uid, 'date': day, 'format': 'json'}
            negative_key = make_cache_key('thread-not-found-v1', params)
            negative = store.cache_get(negative_key, receipt, 3600)
            if negative is not None and negative[1] == {'status': 404}:
                source_times.append(negative[0])
                rejected += 1
                continue
            cached = store.cache_get(make_cache_key('thread', params), receipt, 172800)
            if station_only and cached is None:
                pending += 1
                unavailable.add((uid, day))
                continue
            quota = client.ledger.snapshot() if hasattr(client.ledger, "snapshot") else client.ledger.ledger.snapshot()
            if cached is None and ((quota.get('remaining') is not None and quota['remaining'] <= 0) or quota.get('blocked')):
                pending += 1
                unavailable.add((uid, day))
                stop_reason = stop_reason or 'quota'
                continue
            try:
                response, cache_key, _ = request('thread', params)
            except QuotaError:
                if not allow_partial_threads:
                    raise
                pending += 1
                unavailable.add((uid, day))
                stop_reason = 'quota'
                continue
            except ProbeError as exc:
                if allow_partial_threads and exc.status_code == 429:
                    pending += 1
                    unavailable.add((uid, day))
                    stop_reason = 'rate_limited'
                    continue
                if exc.status_code != 404:
                    raise
                store.cache_put(negative_key, receipt, {'status': 404})
                source_times.append(receipt)
                fetched.append(True)
                rejected += 1
                continue
            # Only an explicitly dated origin response can establish a service date.
            try:
                origin_day = date.fromisoformat(response.get('start_date', ''))
                cancellation = response.get('cancelled', False)
                if type(cancellation) is not bool:
                    raise ValueError('invalid explicit cancellation')
                item = normalize_thread(response, service_date=origin_day, origin_timezone=timezone_name,
                                        corridor_id=corridor_id, cancelled=cancellation)
                if item.uid_alias != uid:
                    raise ValueError('thread UID mismatch')
            except (ValueError, TypeError, AttributeError):
                rejected += 1
                continue
            from rail_tracker.public_identity import fingerprint, key_for
            try:
                current_key = key_for(item.journey, uid)
            except ValueError:
                rejected += 1
                continue
            approved = [identity for identity, evidence in approved_aliases.items()
                        if isinstance(evidence, dict) and evidence.get('provider') == 'yandex'
                        and evidence.get('service_date') == origin_day.isoformat()
                        and evidence.get('new_uid') == uid and evidence.get('origin_station') == current_key[3]
                        and evidence.get('origin_time') == current_key[4]
                        and evidence.get('fingerprint') == fingerprint(item.journey)
                        and isinstance(evidence.get('source_confirmation'), str) and evidence['source_confirmation'].strip()
                        and isinstance(evidence.get('old_uid'), str) and evidence['old_uid']
                        and identity_batch.has_evidence(identity, ('yandex', evidence['old_uid'], origin_day.isoformat(), evidence.get('old_origin_station'), evidence.get('old_origin_time')))]
            new_proofs = [e for e in new_departure_confirmations if isinstance(e, dict)
                          and e.get('provider') == 'yandex' and e.get('service_date') == origin_day.isoformat()
                          and e.get('new_uid') == uid and e.get('origin_station') == current_key[3]
                          and e.get('origin_time') == current_key[4] and e.get('fingerprint') == fingerprint(item.journey)
                          and isinstance(e.get('source_confirmation'), str) and e['source_confirmation'].strip()
                          and (e.get('old_uid'), e.get('old_origin_station'), e.get('old_origin_time')) != (uid, current_key[3], current_key[4])
                          and identity_batch.has_evidence(e.get('prior_id'), ('yandex', e.get('old_uid'), origin_day.isoformat(), e.get('old_origin_station'), e.get('old_origin_time')))]
            if len(approved) > 1 or len(new_proofs) > 1 or (approved and new_proofs):
                rejected += 1
                continue
            if new_proofs and identity_batch.has_evidence(new_proofs[0]['prior_id'], current_key):
                rejected += 1
                continue
            try:
                from dataclasses import replace
                identity = identity_batch.resolve(item.journey, uid, approved[0] if approved else None, new_departure=bool(new_proofs))
                item = replace(item, journey=item.journey.model_copy(update={'id': identity}))
            except ValueError:
                vetoed.update(obs['id'] for obs, obs_uid, _, _ in observations if obs_uid == uid)
                prior_claim = source_claims.get((uid, origin_day))
                prior_times = identity_batch.prior_times(prior_claim, uid)
                if prior_claim is not None and current_key[4] not in prior_times:
                    conflicted.add(prior_claim)
                    results.pop(prior_claim, None)
                rejected += 1
                continue
            claim = (uid, origin_day)
            prior_claim = source_claims.get(claim)
            source_claims[claim] = identity
            if prior_claim is not None and prior_claim != identity:
                conflicted.update((prior_claim, identity))
                results.pop(prior_claim, None)
                vetoed.update(obs['id'] for obs, obs_uid, _, _ in observations if obs_uid == uid)
            if cache_key is not None:
                store.cache_put(cache_key, receipt, response)
            identity = item.journey.id
            binding_allowed[identity] = binding_allowed.get(identity, True) and raw_response_allows_binding(response, item.journey)
            prior = seen.get(identity)
            if prior is not None and (prior.uid_alias != uid or prior.journey != item.journey or prior.cancelled != item.cancelled):
                conflicted.add(identity)
                results.pop(identity, None)
                rejected += 1
            else:
                seen[identity] = item
            matching = []
            for obs, obs_uid, obs_day, _ in observations:
                if obs_uid != uid or obs['train_number'] != item.journey.train_number or obs['category'] != item.journey.category:
                    continue
                candidates = [s for s in item.journey.stops if s.station_id == obs['station_id']
                              and all(obs[k] is None or obs[k] == getattr(s, k) for k in ('arrival_utc', 'departure_utc'))]
                if len(candidates) == 1:
                    matching.append(obs['id'])
                elif len(candidates) > 1:
                    vetoed.add(obs['id'])
            if not matching:
                continue
            for oid in matching:
                matches.setdefault(oid, set()).add(identity)
            if identity in conflicted:
                rejected += 1
                continue
            if identity in results:
                previous_item = results[identity]
                if previous_item.uid_alias == uid and previous_item.journey == item.journey and previous_item.cancelled == item.cancelled:
                    continue
                conflicted.add(identity)
                del results[identity]
                rejected += 1
                continue
            old = prior_aliases.get(identity, [])
            approval = approved_aliases.get(identity, {})
            if old and uid not in old and identity not in approved:
                raise ProbeError('unreviewed UID change')
            results[identity] = item
        preserved = {}
        if previous:
            fields = ('station_id', 'train_number', 'category', 'arrival_utc', 'departure_utc', 'query_event')
            old_index = {}
            for old in previous.get('observations', []):
                if old.linked_journey_id:
                    key = (old.query_date.isoformat(), *(getattr(old, field) for field in fields))
                    old_index.setdefault(key, set()).add(old.linked_journey_id)
            old_journeys = {j.id: j for j in previous.get('journeys', [])}
            for obs, uid, day, _ in observations:
                key = (day, *(obs[field] for field in fields))
                identities = {identity for identity in old_index.get(key, ())
                              if uid in prior_aliases.get(identity, [])}
                identity = next(iter(identities)) if len(identities) == 1 else None
                if ((uid, day) in unavailable and identity in old_journeys
                        and uid in prior_aliases.get(identity, []) and identity not in conflicted and identity not in results
                        and obs['id'] not in vetoed and not matches.get(obs['id'])):
                    journey = old_journeys[identity]
                    candidates = [stop for stop in journey.stops if stop.station_id == obs['station_id']
                                  and all(obs[k] is None or obs[k] == getattr(stop, k) for k in ('arrival_utc', 'departure_utc'))]
                    if len(candidates) == 1 and journey.train_number == obs['train_number'] and journey.category == obs['category']:
                        preserved[identity] = journey
                        matches[obs['id']] = {identity}
        aliases = {identity: sorted(set(prior_aliases.get(identity, []) + [item.uid_alias]))
                   for identity, item in results.items()}
        aliases.update({identity: prior_aliases[identity] for identity in preserved if identity not in aliases})
        journeys = list(preserved.values()) + [geometry_catalog.bind_journey(item.journey) if geometry_catalog and binding_allowed[identity] else item.journey for identity, item in results.items()]
        for obs, _, _, _ in observations:
            candidates = matches.get(obs['id'], set())
            if len(candidates) == 1 and obs['id'] not in vetoed and not candidates.intersection(conflicted):
                obs['linked_journey_id'] = next(iter(candidates))
                obs['missing_reason'] = None
        journey_receipts = {}
        for obs, _, _, _ in observations:
            identity = obs['linked_journey_id']
            if identity is not None:
                journey_receipts[identity] = min(journey_receipts.get(identity, obs['received_at']), obs['received_at'])
        for identity in preserved:
            journey_receipts[identity] = previous.get('journey_received_at', {}).get(identity, previous['received_at'])
        cancelled = sorted({identity for identity, item in results.items() if item.cancelled} | (set(previous.get('cancelled', [])) & set(preserved) if previous else set()))
        receipt_at = min(schedule_times, default=receipt)
        observation_models = [o for o, _, _, _ in observations]
        # Avoid writes only when every published field, including provenance, agrees.
        from rail_tracker.contracts import ScheduleObservation
        unchanged = previous and not fetched and previous['received_at'] == receipt_at and previous['coverage'] == 'partial' and (
            sorted(previous['journeys'], key=lambda j: j.id) == sorted(journeys, key=lambda j: j.id)
            and sorted(previous['observations'], key=lambda o: o.id) == sorted((ScheduleObservation.model_validate(o) for o in observation_models), key=lambda o: o.id)
            and previous['aliases'] == aliases and previous['cancelled'] == cancelled
            and previous['rejected_threads_count'] == rejected
            and previous.get('journey_received_at', {}) == journey_receipts)
        if unchanged:
            revision = previous['revision']
        else:
            revision = store.publish(journeys, receipt_at, 'partial', observations=observation_models, rejected_threads_count=rejected, journey_receipts=journey_receipts,
                                 cancelled=cancelled, aliases=aliases, source_refreshed=bool(fetched), identity_batch=identity_batch)
    finally:
        identity_batch.close()

    if diagnostics is not None:
        diagnostics.update(pending_threads=pending, stop_reason=stop_reason)
    return revision
