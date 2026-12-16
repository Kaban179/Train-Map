"""Read-only HTTP access to the local public snapshot."""
import base64
import binascii
import json
import os
import json as _json
from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from uuid import uuid4
from collections import OrderedDict
from threading import RLock

from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime
from starlette.exceptions import HTTPException as StarletteHTTPException

from .contracts import Corridor, CorridorsResponse, JourneysResponse, Journey, PublicPositionsResponse, RouteGeometry, StatusResponse, ScheduleObservationsResponse, ViewportResponse, PublicPositionSnapshot, ActiveDetail, StationsMetadataResponse
from .public_core import estimate_schedule
from .public_geometry import load_catalog
from .public_bindings import load_reference_catalog
from .public_store import PublicStore


def default_corridors():
    from .public_config import load_corridors
    return [dict(id=c['id'], name=c['name'], station_ids=c['stations'], coverage_version=c['coverage_version']) for c in load_corridors(os.environ.get('RAIL_PUBLIC_CONFIG', str(Path(__file__).resolve().parents[2] / 'configs/corridors.json')))]


def create_app(store=None, geometry_catalog=None, corridors=None, corridor_zones=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    catalog_path = os.environ.get('RAIL_PUBLIC_GEOMETRY_CATALOG')
    if geometry_catalog is not None:
        catalog = geometry_catalog
    elif catalog_path:
        catalog = load_catalog(catalog_path)
    else:
        from .public_config import CorridorCatalog, load_corridors, DEFAULT_CONFIG
        catalog = CorridorCatalog(load_corridors(os.environ.get('RAIL_PUBLIC_CONFIG', DEFAULT_CONFIG)))
    configured_corridors = [Corridor.model_validate(c) for c in (default_corridors() if corridors is None else corridors)]
    if corridor_zones is None:
        from .public_config import load_corridors, DEFAULT_CONFIG
        corridor_zones = {c['id']: c['timezone'] for c in load_corridors(os.environ.get('RAIL_PUBLIC_CONFIG', DEFAULT_CONFIG))}

    def visible(journey, at):
        zone = ZoneInfo(corridor_zones.get(journey.corridor_id, journey.origin_timezone))
        day = at.astimezone(zone).date()
        if not journey.stops or (journey.stops[-1].arrival_utc is None and journey.stops[-1].departure_utc is None):
            return True
        moments = [t for stop in journey.stops for t in (stop.arrival_utc, stop.departure_utc) if t is not None]
        return not moments or max(moments).astimezone(zone).date() >= day

    def day_key(corridor_id, at, journeys):
        zones = {corridor_zones.get(corridor_id, j.origin_timezone) for j in journeys if j.corridor_id == corridor_id}
        return sorted([zone, at.astimezone(ZoneInfo(zone)).date().isoformat()] for zone in zones)

    active_ids = {c.id for c in configured_corridors} if store is None or corridors is not None else None
    public_store = store

    def get_store():
        nonlocal public_store
        if public_store is None:
            public_store = PublicStore(os.environ.get('RAIL_PUBLIC_DB', 'public.sqlite3'))
        return public_store

    from .public_query import ViewportIndex, estimate_journey, journey_corridors, journey_in_corridor
    viewport_indexes = OrderedDict()
    app.state.viewport_indexes = viewport_indexes
    snapshots = OrderedDict()
    cache_lock = RLock()
    metadata_lock = RLock()

    @app.middleware('http')
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response

    def metadata():
        try:
            with metadata_lock:
                signature = get_store().signature()
        except Exception:
            raise HTTPException(503) from None
        if not signature[0] and not signature[1] and not signature[3]:
            raise HTTPException(503)
        return signature

    def read(corridor=None):
        try:
            if isinstance(get_store(), PublicStore):
                while True:
                    signature = metadata()
                    key = (signature, corridor)
                    with cache_lock:
                        cached = snapshots.get(key)
                        if cached is not None:
                            snapshots.move_to_end(key)
                    if cached is not None:
                        data = cached
                        break
                    data = public_store.read(corridor)
                    if signature != metadata():
                        continue
                    if data is not None:
                        import hashlib
                        data['revision'] = hashlib.sha256(repr(signature).encode()).hexdigest()
                        with cache_lock:
                            snapshots[key] = data
                            snapshots.move_to_end(key)
                            while len(snapshots) > 64:
                                snapshots.popitem(last=False)
                    break
            else:
                data = public_store.read()
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503) from None
        if data is None:
            raise HTTPException(503)
        data = dict(data)
        if active_ids is not None:
            data['journeys'] = [j for j in data['journeys'] if any(journey_in_corridor(data, j, corridor) for corridor in active_ids)]
            if 'journey_scopes' in data:
                data['journey_scopes'] = {key: [scope for scope in scopes if scope[0] in active_ids] for key, scopes in data['journey_scopes'].items()}
            data['observations'] = [o for o in data['observations'] if o.corridor_id in active_ids]
            if 'scopes' in data:
                data['scopes'] = [x for x in data['scopes'] if x['corridor_id'] in active_ids]
            if 'scope_failures' in data:
                data['scope_failures'] = [x for x in data['scope_failures'] if x[0] in active_ids]
                data['failure_reason'] = data.get('legacy_failure') or ('source_unavailable' if data['scope_failures'] else None)
        return data

    def light():
        if not isinstance(get_store(), PublicStore):
            return read()
        import hashlib
        signature = metadata()
        return {'revision': hashlib.sha256(repr(signature).encode()).hexdigest(), 'failure_reason': (signature[2][1] if signature[2] else None) or ('source_unavailable' if signature[3] else None)}

    def error(status, code, message):
        return JSONResponse(status_code=status, content={'code': code, 'message': message, 'request_id': uuid4().hex})

    def receipt_stale(received_at):
        age = datetime.now(timezone.utc) - received_at
        return age < timedelta(0) or age >= timedelta(hours=24)

    def stale(s):
        return bool(s.get('failure_reason')) or receipt_stale(s['received_at'])

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        code, message = {404: ('not_found', 'Object not found'), 409: ('cursor_conflict', 'Cursor does not match snapshot or query'), 503: ('unavailable', 'Local snapshot unavailable')}.get(exc.status_code, ('http_error', 'Request failed'))
        return error(exc.status_code, code, message)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(422, 'invalid_request', 'Invalid request')

    @app.exception_handler(Exception)
    async def internal(request, exc):
        return error(500, 'internal_error', 'Request failed')

    def decode(cursor):
        try:
            obj = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
            if not isinstance(obj, dict): raise ValueError()
            return obj
        except (ValueError, TypeError, UnicodeError, binascii.Error):
            raise HTTPException(409) from None

    def page(items, snap, kind, filt, limit, cursor, at=None):
        offset = 0
        if cursor:
            data = decode(cursor)
            if (data.get('revision'), data.get('failure'), data.get('kind'), data.get('filter'), data.get('at')) != (snap['revision'], snap.get('failure_reason'), kind, filt, at):
                raise HTTPException(409)
            offset = data.get('offset')
            if type(offset) is not int or offset < 0 or offset > len(items): raise HTTPException(409)
        end = offset + limit
        token = None
        if end < len(items):
            raw = json.dumps(dict(revision=snap['revision'], failure=snap.get('failure_reason'), kind=kind, filter=filt, at=at, offset=end), separators=(',', ':')).encode()
            token = base64.urlsafe_b64encode(raw).decode().rstrip('=')
        return items[offset:end], token

    @app.get('/api/v1/public/corridors', response_model=CorridorsResponse)
    def corridors(limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        s = light()
        items = sorted(configured_corridors, key=lambda c: c.id)
        items, cursor = page(items, s, 'corridors', None, limit, cursor)
        return dict(corridors=items, next_cursor=cursor)

    @app.get('/api/v1/public/stations', response_model=StationsMetadataResponse)
    def station_metadata(limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        from .public_config import DEFAULT_CONFIG
        path = Path(os.environ.get('RAIL_PUBLIC_CONFIG', DEFAULT_CONFIG))
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
        if raw.get('schema_version') == 1:
            from .public_catalog import load_catalog as load_station_catalog
            manifest = load_station_catalog(path)
            items = [dict(id=x['id'], name=x.get('name'), codes=[c['code'] for c in x['codes'] if c['namespace'] == 'yandex'], provenance='manifest:' + manifest['revision']) for x in manifest['stations']]
        else:
            items = []
        items.sort(key=lambda x: x['id'])
        s = light()
        items, token = page(items, s, 'station_metadata', raw.get('checksum'), limit, cursor)
        return dict(stations=items, next_cursor=token)

    @app.get('/api/v1/public/journeys', response_model=JourneysResponse)
    def journeys(corridor_id: str = Query(..., min_length=1, max_length=256), include_corridor_binding: bool = False, membership: bool = False, limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        s = read() if membership else read(corridor_id)
        now = datetime.now(timezone.utc)
        items = sorted((j for j in s['journeys'] if (journey_in_corridor(s, j, corridor_id) if membership else j.corridor_id == corridor_id) and visible(j, now)), key=lambda j: j.id)
        days = sorted({(corridor_zones.get(corridor_id, j.origin_timezone), now.astimezone(ZoneInfo(corridor_zones.get(corridor_id, j.origin_timezone))).date().isoformat()) for j in items}) if membership else day_key(corridor_id, now, s['journeys'])
        items, cursor = page(items, s, 'journeys', [corridor_id, include_corridor_binding, days, membership], limit, cursor)
        return dict(journeys=[j if include_corridor_binding else j.model_copy(update={'corridor_binding': None}) for j in items], next_cursor=cursor)

    @app.get('/api/v1/public/schedule-observations', response_model=ScheduleObservationsResponse)
    def schedule_observations(corridor_id: str = Query(..., min_length=1, max_length=256), limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        s = read(corridor_id)
        items = sorted((o for o in s['observations'] if o.corridor_id == corridor_id), key=lambda o: o.id)
        unresolved = sum(o.linked_journey_id is None for o in items)
        items, cursor = page(items, s, 'schedule_observations', corridor_id, limit, cursor)
        return dict(observations=items, unresolved_count=unresolved, rejected_threads_count=s['rejected_threads_count'], next_cursor=cursor)

    @app.get('/api/v1/public/journeys/{journey_id}', response_model=Journey)
    def journey(journey_id: str, include_corridor_binding: bool = False):
        now = datetime.now(timezone.utc)
        item = next((j for j in read()['journeys'] if j.id == journey_id and visible(j, now)), None)
        if item is None: raise HTTPException(404)
        return item if include_corridor_binding else item.model_copy(update={'corridor_binding': None})

    @app.get('/api/v1/public/positions', response_model=PublicPositionsResponse)
    def positions(corridor_id: str = Query(..., min_length=1, max_length=256), include_corridor_binding: bool = False, at: AwareDatetime | None = None, limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        s = read(corridor_id)
        if at is None and cursor:
            try:
                at = datetime.fromisoformat(decode(cursor)['at'])
                if at.tzinfo is None or at.utcoffset() is None: raise ValueError()
            except (ValueError, KeyError, TypeError): raise HTTPException(409) from None
        at = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        items = sorted((j for j in s['journeys'] if j.corridor_id == corridor_id and visible(j, at)), key=lambda j: j.id)
        items, cursor = page(items, s, 'positions', [corridor_id, include_corridor_binding], limit, cursor, at.isoformat())
        return dict(generated_at=at, positions=[estimate_schedule(j, catalog.for_journey(j), at, s.get('journey_received_at', {}).get(j.id, s['received_at']), cancelled=j.id in s.get('cancelled', []), stale=receipt_stale(s.get('journey_received_at', {}).get(j.id, s['received_at'])), include_corridor_binding=include_corridor_binding) for j in items], next_cursor=cursor)

    @app.get('/api/v1/public/search', response_model=JourneysResponse)
    def search(q: str = Query('', max_length=128), corridor_id: str | None = Query(None, max_length=256), stations: str = Query('', max_length=4096), membership: bool = False, limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        s = read()
        term = q.strip().casefold()
        station_ids = set(stations.split(',')) if stations else set()
        items = sorted((j for j in s['journeys'] if (corridor_id is None or (journey_in_corridor(s, j, corridor_id) if membership else j.corridor_id == corridor_id)) and (not term or term in j.train_number.casefold() or any(term in stop.station_id.casefold() or stop.station_id in station_ids for stop in j.stops))), key=lambda j: j.id)
        items, token = page(items, s, 'search', [term, corridor_id, sorted(station_ids), membership], limit, cursor)
        return dict(journeys=items, next_cursor=token)

    @app.get('/api/v1/public/position/{journey_id}', response_model=PublicPositionSnapshot)
    def position_detail(journey_id: str):
        s = read()
        item = next((j for j in s['journeys'] if j.id == journey_id), None)
        if item is None:
            raise HTTPException(404)
        received = s.get('journey_received_at', {}).get(item.id, s['received_at'])
        return estimate_journey(catalog, item, datetime.now(timezone.utc), received, cancelled=item.id in s.get('cancelled', []), stale=receipt_stale(received), corridor_ids=journey_corridors(s, item.id))[1]

    @app.get('/api/v1/public/active-detail/{journey_id}', response_model=ActiveDetail)
    def active_detail(journey_id: str):
        s = read()
        item = next((j for j in s['journeys'] if j.id == journey_id), None)
        if item is None:
            raise HTTPException(404)
        received = s.get('journey_received_at', {}).get(item.id, s['received_at'])
        journey, position = estimate_journey(catalog, item, datetime.now(timezone.utc), received, cancelled=item.id in s.get('cancelled', []), stale=receipt_stale(received), corridor_ids=journey_corridors(s, item.id))
        return dict(journey=journey, position=position)

    @app.get('/api/v1/public/viewport', response_model=ViewportResponse)
    def viewport(west: float = Query(..., ge=-180, le=180), south: float = Query(..., ge=-90, le=90), east: float = Query(..., ge=-180, le=180), north: float = Query(..., ge=-90, le=90), aggregate: bool = False, at: AwareDatetime | None = None, limit: int = Query(100, ge=1, le=100), cursor: str | None = Query(None, max_length=2048)):
        if west > east or south > north:
            raise HTTPException(422)
        s = light()
        if cursor and at is None:
            try:
                at = datetime.fromisoformat(decode(cursor)['at'])
                if at.tzinfo is None or at.utcoffset() is None: raise ValueError()
            except (KeyError, ValueError, TypeError):
                raise HTTPException(409) from None
        if at is None:
            now = datetime.now(timezone.utc)
            at = datetime.fromtimestamp(int(now.timestamp()) // 10 * 10, timezone.utc)
        at = at.astimezone(timezone.utc)
        bbox = [west, south, east, north]
        key = (s['revision'], s.get('failure_reason'))
        with cache_lock:
            index = viewport_indexes.get(key)
            if index is None:
                s = read()
                key = (s['revision'], s.get('failure_reason'))
                index = ViewportIndex(s, catalog)
                viewport_indexes[key] = index
                while len(viewport_indexes) > 2:
                    viewport_indexes.popitem(last=False)
        matches = index.query(bbox, at)
        localized_count = len(matches)
        aggregates = []
        if aggregate:
            if cursor:
                raise HTTPException(409)
            from collections import Counter
            from math import floor
            step = max((east - west) / 30, (north - south) / 20, 0.01)
            bins = Counter((floor((pos.coordinates[0]-west)/step), floor((pos.coordinates[1]-south)/step)) for _, pos in matches)
            aggregates = [dict(coordinates=[min(east, west + (x + 0.5)*step), min(north, south + (y + 0.5)*step)], count=count) for (x, y), count in sorted(bins.items())]
            matches, next_cursor = [], None
        else:
            matches, next_cursor = page(matches, s, 'viewport', [*bbox, index.freshness_generation], limit, cursor, at.isoformat())
        return dict(revision=s['revision'], generated_at=at, coverage='partial', explanation='Only loaded and locatable journeys are shown; unknown positions are excluded', markers=[dict(journey_id=j.id, train_number=j.train_number, category=j.category, coordinates=pos.coordinates, calculated_at=pos.calculated_at, schedule_revision=j.schedule_revision) for j, pos in matches], aggregates=aggregates, localized_count=localized_count, next_cursor=next_cursor)

    @app.get('/api/v1/public/geometries/{geometry_id}', response_model=RouteGeometry)
    def geometry(geometry_id: str, version: str = Query(..., min_length=1, max_length=256)):
        light()
        item = catalog.get(geometry_id, version)
        if item is None: raise HTTPException(404)
        return item

    @app.get('/api/v1/public/status', response_model=StatusResponse)
    def status():
        s = public_store.status_metadata() if isinstance(get_store(), PublicStore) else None
        if s is None:
            s = read()
        elif active_ids is not None:
            s['scopes'] = [x for x in s['scopes'] if x['corridor_id'] in active_ids]
            s['scope_failures'] = [x for x in s['scope_failures'] if x[0] in active_ids]
            s['failure_reason'] = s.get('legacy_failure') or ('source_unavailable' if s['scope_failures'] else None)
            if s['scopes']:
                s['received_at'] = max(x['checked_at'] for x in s['scopes'])
            elif s['scope_failures']:
                s['no_success'] = True
                s['received_at'] = datetime.fromisoformat(max(x[2] for x in s['scope_failures']))
            else:
                raise HTTPException(503)
        coverage = [dict(corridor_id=x['corridor_id'], state='partial' if x['coverage'] == 'complete' else x['coverage'], explanation='Coverage is limited to the loaded snapshot', exclusions=['Transit without station stops is not guaranteed'], categories=sorted(s['categories'].get(x['corridor_id'], set()) if 'categories' in s else {j.category for j in s['journeys'] if j.corridor_id == x['corridor_id']} | {o.category for o in s['observations'] if o.corridor_id == x['corridor_id']}), service_date=x['service_date'], checked_at=x['checked_at']) for x in (s['scopes'] if 'scopes' in s else [dict(corridor_id=c, service_date=d, checked_at=s['received_at'], coverage=s['coverage']) for c, d in sorted({(j.corridor_id, j.service_date) for j in s['journeys']} | {(o.corridor_id, o.query_date) for o in s['observations']})])]
        present = {(x['corridor_id'], str(x['service_date'])) for x in coverage}
        for corridor, day, attempted in s.get('scope_failures', []):
            if (corridor, day) not in present:
                coverage.append(dict(corridor_id=corridor, state='unavailable', explanation='Collection failed', exclusions=[], categories=[], service_date=day, checked_at=datetime.fromisoformat(attempted)))
        return dict(sources=[dict(source='yandex', state='unavailable' if s.get('no_success') else ('stale' if stale(s) else 'ok'), last_success_at=None if s.get('no_success') else s['received_at'], last_event_at=s.get('last_event_at'), failure_reason=s.get('failure_reason'))], coverage=coverage)
    from .public_web import install_web
    install_web(app)
    return app


app = create_app()
