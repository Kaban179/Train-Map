"""Bounded, atomic Yandex collection; no network calls from the HTTP service."""
from datetime import date, datetime, timezone
import hashlib
import json
import logging

from rail_tracker.public_normalize import normalize_thread
from rail_tracker.schedule_probe import ProbeClient, ProbeError


class ProductionLedger:
    """Apply the routine ceiling atomically even to a research ledger."""
    def __init__(self, ledger):
        self.ledger = ledger

    def reserve(self):
        return self.ledger.reserve(max_ceiling=400)

    def block_until(self, until):
        return self.ledger.block_until(until)


def collect(client: ProbeClient, store, groups, *, corridor_id, timezone_name,
            approved_aliases=None, now=None, geometry_catalog=None):
    try:
        return _collect(client, store, groups, corridor_id=corridor_id, timezone_name=timezone_name,
                        approved_aliases=approved_aliases, now=now, geometry_catalog=geometry_catalog)
    except Exception:
        store.record_failure(now or datetime.now(timezone.utc))
        raise


def _collect(client: ProbeClient, store, groups, *, corridor_id, timezone_name,
            approved_aliases=None, now=None, geometry_catalog=None):
    """Fetch all declared groups and dated threads before publishing anything.

    Groups are explicit station/date/category/event dictionaries. A group is not
    a claim of complete corridor coverage; publication is always partial.
    """
    if not isinstance(client.ledger, ProductionLedger):
        raise ValueError('production quota guard required')
    if not isinstance(groups, list) or not groups:
        raise ValueError('nonempty groups required')
    approved_aliases = approved_aliases or {}
    receipt = now or datetime.now(timezone.utc)
    if receipt.tzinfo is None or receipt.utcoffset() is None:
        raise ValueError('aware collection timestamp required')

    source_times = []
    fetched = []
    pending_cache = []
    def request(endpoint, params):
        key = hashlib.sha256(json.dumps([endpoint, params], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        cached = store.cache_get(key, receipt, 86400 if endpoint == 'schedule' else 172800)
        if cached is not None:
            source_times.append(cached[0])
            return cached[1]
        try:
            for name in ('httpx', 'httpcore', 'httpcore.connection', 'httpcore.http11', 'httpcore.http2', 'httpcore.proxy', 'httpcore.socks_proxy'):
                logging.getLogger(name).disabled = True
            result = client.request(endpoint, params)
            encoded = json.dumps(result, ensure_ascii=False)
            if client._key in encoded:
                raise ProbeError('unsafe source response')
            pending_cache.append((key, result))
            source_times.append(receipt)
            fetched.append(True)
            return result
        except Exception:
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
    for station, day, category, event in sorted(requests):
        offset, total = 0, None
        while True:
            response = request('schedule', {'station': station, 'date': day, 'transport_types': category,
                'event': event, 'limit': 100, 'offset': offset, 'format': 'json'})
            pagination, rows = response.get('pagination'), response.get('schedule')
            if not isinstance(pagination, dict) or not isinstance(rows, list):
                raise ProbeError('invalid schedule response')
            count = pagination.get('total')
            if type(count) is not int or count < 0 or pagination.get('offset') != offset or pagination.get('limit') != 100 or len(rows) > 100 or offset + len(rows) > count or (total is not None and total != count):
                raise ProbeError('invalid pagination')
            total = count
            for row in rows:
                thread = row.get('thread') if isinstance(row, dict) else None
                uid = thread.get('uid') if isinstance(thread, dict) else None
                if not isinstance(uid, str) or not uid:
                    raise ProbeError('invalid thread reference')
                threads.add((uid, day))
            offset += len(rows)
            if offset == total:
                break
            if not rows:
                raise ProbeError('incomplete pagination')
    previous = store.read()
    prior_aliases = previous['aliases'] if previous else {}
    results = {}
    for uid, day in sorted(threads):
        response = request('thread', {'uid': uid, 'date': day, 'format': 'json'})
        # Only an explicitly dated origin response can establish a service date.
        origin_day = date.fromisoformat(response.get('start_date', ''))
        cancellation = response.get('cancelled', False)
        if type(cancellation) is not bool:
            raise ProbeError('invalid explicit cancellation')
        item = normalize_thread(response, service_date=origin_day, origin_timezone=timezone_name,
                                corridor_id=corridor_id, cancelled=cancellation)
        if item.uid_alias != uid:
            raise ProbeError('thread UID mismatch')
        identity = item.journey.id
        if identity in results:
            previous_item = results[identity]
            if previous_item.uid_alias == uid and previous_item.journey == item.journey and previous_item.cancelled == item.cancelled:
                continue
            raise ProbeError('ambiguous journey identity')
        old = prior_aliases.get(identity, [])
        approval = approved_aliases.get(identity, {})
        if old and uid not in old and not (isinstance(approval, dict) and uid in approval.get('uids', []) and isinstance(approval.get('evidence'), str) and approval['evidence'].strip()):
            raise ProbeError('unreviewed UID change')
        results[identity] = item
    aliases = {identity: sorted(set(prior_aliases.get(identity, []) + [item.uid_alias]))
               for identity, item in results.items()}
    for key, value in pending_cache:
        store.cache_put(key, receipt, value)
    journeys = [geometry_catalog.bind_journey(item.journey) if geometry_catalog else item.journey for item in results.values()]
    return store.publish(journeys, min(source_times, default=receipt), 'partial',
                         cancelled=[identity for identity, item in results.items() if item.cancelled], aliases=aliases,
                         source_refreshed=bool(fetched))
