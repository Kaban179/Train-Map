"""Validate a catalog and atomically publish a canonical copy."""
import argparse
import json
import os
import tempfile
from pathlib import Path
from rail_tracker.public_catalog import load_catalog


def publish(source, destination):
    catalog = load_catalog(source)
    raw = json.loads(Path(source).read_text(encoding='utf-8-sig'))
    content = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
    destination = Path(destination)
    if destination.exists():
        previous = json.loads(destination.read_text(encoding='utf-8'))
        if previous.get('revision') == catalog['revision']:
            if previous != raw:
                raise ValueError('revision conflict')
            return False
        for field in ('segments', 'paths'):
            old = {(x['id'], x['version']): x for x in previous[field]}
            for entry in raw[field]:
                key = (entry['id'], entry['version'])
                if key in old and old[key] != entry:
                    raise ValueError('immutable version conflict')
    destination.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent, delete=False) as handle:
            name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, destination)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)
    return True


def run_fixture(source, store_path, payloads):
    """Run local fixture payloads through identity, binding and atomic snapshots.

    Payloads are injected by job id; no upstream service is contacted.
    Synthetic geometry remains internal and is never published as OSM.
    """
    from datetime import date, datetime, timezone
    from rail_tracker.public_normalize import normalize_thread
    from rail_tracker.public_store import PublicStore
    from rail_tracker.public_segments import bind_stops, estimate_composite
    catalog = load_catalog(source)
    store = PublicStore(store_path)
    fixture_codes = {code['code']: station['id'] for station in catalog['stations']
                     for code in station['codes'] if code['namespace'] == 'fixture'}
    batch = store.identity_batch()
    result, batches = [], []
    for job in catalog['jobs']:
      for day in job['dates']:
        raw = payloads[job['id']][day]
        corridor = next(c for c in catalog['corridors'] if c['id'] == job['corridor_id'])
        normalized = normalize_thread(raw, service_date=date.fromisoformat(day),
                                      origin_timezone=job['timezone'], corridor_id=corridor['id'])
        converted = []
        for stop in normalized.journey.stops:
            if stop.station_id not in fixture_codes:
                raise ValueError('unknown fixture station code')
            converted.append(stop.model_copy(update={'station_id': fixture_codes[stop.station_id]}))
        from dataclasses import replace
        normalized = replace(normalized, journey=normalized.journey.model_copy(update={'stops': converted}))
        pattern = [s.station_id for s in normalized.journey.stops]
        matches = [catalog['paths'][tuple(ref)] for ref in corridor['paths']
                   if [s['station_id'] for s in catalog['paths'][tuple(ref)]['definition'].get('stops', [])] == pattern]
        if len(matches) != 1:
            raise ValueError('unresolved path')
        path = matches[0]
        bindings = path['definition']['stops']
        if [x['station_id'] for x in bindings] != [s.station_id for s in normalized.journey.stops]:
            raise ValueError('fixture stop pattern mismatch')
        timed = [{**binding, 'arrival_utc': stop.arrival_utc, 'departure_utc': stop.departure_utc}
                 for binding, stop in zip(bindings, normalized.journey.stops)]
        stops = bind_stops(path, timed)
        journey_id = batch.resolve(normalized.journey, normalized.uid_alias)
        journey = normalized.journey.model_copy(update={'id': journey_id})
        receipt = datetime.fromisoformat(job['received_at'].replace('Z', '+00:00'))
        if receipt.tzinfo is None or receipt.utcoffset() is None:
            raise ValueError('fixture receipt must be aware')
        previous = store.scoped(corridor['id'], day).read()
        batches.append(dict(journeys=[journey], received_at=receipt,
                            scope=(corridor['id'], day),
                            expected_revision=previous.get('revision') if previous else None,
                            aliases={journey_id: [normalized.uid_alias]},
                            identity_batch=batch, source_refreshed=False))
        instant = journey.stops[0].departure_utc
        position = estimate_composite(path, stops, instant)
        result.append({'corridor_id': corridor['id'], 'journey_id': journey_id,
                       'position': position, 'source': 'fixture'})
    store.publish_many(batches)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('publish', 'run-fixture'))
    parser.add_argument('source')
    parser.add_argument('destination')
    args = parser.parse_args()
    if args.action == 'publish':
        publish(args.source, args.destination)
    else:
        manifest_path = Path(args.source).resolve()
        manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
        payloads = {}
        for job in manifest['jobs']:
            payloads[job['id']] = {}
            for day, filename in job['payload_files'].items():
                path = (manifest_path.parent / filename).resolve()
                if not path.is_relative_to(manifest_path.parent):
                    raise ValueError('payload outside manifest directory')
                payloads[job['id']][day] = json.loads(path.read_text(encoding='utf-8-sig'))
        print(json.dumps(run_fixture(manifest_path, args.destination, payloads), ensure_ascii=False))
