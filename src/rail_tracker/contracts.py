from datetime import date, datetime, timezone
from math import isfinite
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime, field_validator, model_validator
from fastapi import FastAPI, Security, Header, Query
from fastapi.security import APIKeyCookie

class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    @field_validator('*')
    @classmethod
    def utc_times(cls, value):
        if isinstance(value, datetime): return value.astimezone(timezone.utc)
        return value

Lon = Annotated[float, Field(ge=-180, le=180)]
Lat = Annotated[float, Field(ge=-90, le=90)]
Coordinate = tuple[Lon, Lat]

class Corridor(Model):
    id: str
    name: str
    station_ids: list[str]
    coverage_version: str

def validate_zone(value: str) -> str:
    try: ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError): raise ValueError('expected IANA timezone')
    return value

class StopCall(Model):
    station_id: str
    sequence: int = Field(ge=0)
    timezone: str
    kind: Literal["stop", "pass"]
    chainage_m: float | None = Field(ge=0)
    _zone = field_validator('timezone')(validate_zone)
    arrival_utc: AwareDatetime | None
    departure_utc: AwareDatetime | None

class CorridorBinding(Model):
    geometry_id: str
    geometry_version: str
    start_sequence: int = Field(ge=0)
    end_sequence: int = Field(ge=0)
    chainages_m: list[float]

    @model_validator(mode='after')
    def valid_span(self):
        if not self.geometry_id or not self.geometry_version or self.end_sequence <= self.start_sequence:
            raise ValueError('invalid binding span')
        if len(self.chainages_m) < 2 or any(not isfinite(x) or x < 0 for x in self.chainages_m) or any(a >= b for a, b in zip(self.chainages_m, self.chainages_m[1:])):
            raise ValueError('invalid binding chainages')
        return self

class Journey(Model):
    id: str = Field(description='Stable internal identity; never derived solely from upstream UID')
    corridor_id: str
    service_date: date = Field(description='Origin local service date, YYYY-MM-DD')
    origin_timezone: str
    _zone = field_validator('origin_timezone')(validate_zone)
    train_number: str
    category: str
    schedule_revision: str
    geometry_id: str | None
    geometry_version: str | None
    stops: list[StopCall]
    corridor_binding: CorridorBinding | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def ordered_stops(self):
        if (self.geometry_id is None) != (self.geometry_version is None): raise ValueError('geometry id and version must be paired')
        if self.corridor_binding is not None:
            if self.geometry_id is not None:
                raise ValueError('partial binding cannot have legacy geometry')
            indexes = [i for i, stop in enumerate(self.stops) if stop.sequence in (self.corridor_binding.start_sequence, self.corridor_binding.end_sequence)]
            if len(indexes) != 2 or indexes[0] >= indexes[1] or indexes[1] - indexes[0] + 1 != len(self.corridor_binding.chainages_m):
                raise ValueError('binding span does not match stops')
        previous = None
        previous_chainage = -1.0
        previous_sequence = -1
        for stop in self.stops:
            if stop.sequence <= previous_sequence: raise ValueError('stop sequence must increase')
            previous_sequence = stop.sequence
            if stop.chainage_m is None:
                if self.geometry_id is not None: raise ValueError('bound geometry requires known chainages')
            else:
                if self.geometry_id is None: raise ValueError('unbound journey requires unknown chainages')
                if stop.chainage_m < previous_chainage: raise ValueError('chainage must not decrease')
                previous_chainage = stop.chainage_m
            for moment in (stop.arrival_utc, stop.departure_utc):
                if moment is not None:
                    if previous is not None and moment < previous: raise ValueError('stop times must increase')
                    previous = moment
        return self

class JourneysResponse(Model):
    journeys: list[Journey]
    next_cursor: str | None

class ScheduleObservation(Model):
    id: str
    corridor_id: str
    source: Literal['yandex']
    train_number: str
    category: str
    station_id: str
    arrival_utc: AwareDatetime | None
    departure_utc: AwareDatetime | None
    query_date: date
    query_event: Literal['arrival', 'departure']
    received_at: AwareDatetime
    linked_journey_id: str | None
    missing_reason: Literal['unresolved_match'] | None

    @model_validator(mode='after')
    def valid_event(self):
        if getattr(self, self.query_event + '_utc') is None:
            raise ValueError('queried event time required')
        if (self.linked_journey_id is None) != (self.missing_reason is not None):
            raise ValueError('unlinked observation requires reason')
        return self

class ScheduleObservationsResponse(Model):
    observations: list[ScheduleObservation]
    unresolved_count: int = Field(ge=0)
    rejected_threads_count: int = Field(ge=0)
    next_cursor: str | None

class RouteGeometry(Model):
    id: str
    version: str
    coordinates: list[Coordinate] = Field(min_length=2, description='Ordered [longitude, latitude]')
    length_m: float = Field(gt=0)
    provenance: Literal["osm"]
    license: str
    imported_at: AwareDatetime
    checksum: str
    verified: bool

class PositionSnapshot(Model):
    journey_id: str
    geometry_id: str | None
    geometry_version: str | None
    calculated_at: AwareDatetime
    coordinates: Coordinate | None
    missing_reason: Literal['no_data', 'no_schedule', 'unresolved_match', 'stale', 'outside_coverage', 'cancelled', 'insufficient_geometry', 'source_unavailable'] | None
    method: Literal['schedule_estimate', 'event_estimate'] | None
    source_observed_at: AwareDatetime | None
    source_received_at: AwareDatetime | None
    source: Literal["yandex", "rzd"]
    stale: bool
    @model_validator(mode='after')
    def position_consistency(self):
        if (self.geometry_id is None) != (self.geometry_version is None): raise ValueError('geometry id and version must be paired')
        if self.coordinates is not None and self.geometry_id is None: raise ValueError('position requires geometry version')
        if self.coordinates is None:
            if self.missing_reason is None or self.method is not None:
                raise ValueError('missing position needs reason and no method')
        elif self.missing_reason is not None or self.method is None:
            raise ValueError('position needs method and no missing reason')
        return self

class SourceStatus(Model):
    source: Literal['yandex']
    state: Literal['ok', 'stale', 'unavailable', 'unknown', 'policy_blocked']
    last_success_at: AwareDatetime | None
    last_event_at: AwareDatetime | None
    failure_reason: str | None

class OwnerSourceStatus(SourceStatus):
    source: Literal["yandex", "rzd"]

class CoverageStatus(Model):
    corridor_id: str
    state: Literal['complete', 'partial', 'unknown', 'unavailable']
    explanation: str | None
    exclusions: list[str]
    categories: list[str]
    service_date: date
    checked_at: AwareDatetime

class StatusResponse(Model):
    sources: list[SourceStatus]
    coverage: list[CoverageStatus]

class PublicPositionSnapshot(PositionSnapshot):
    schedule_revision: str | None = Field(default=None, exclude_if=lambda value: value is None)
    source: Literal["yandex"]
    method: Literal["schedule_estimate"] | None

class OwnerStatusResponse(Model):
    sources: list[OwnerSourceStatus]
    coverage: list[CoverageStatus]

class PositionsResponse(Model):
    generated_at: AwareDatetime
    positions: list[PositionSnapshot]
    next_cursor: str | None

class PublicPositionsResponse(Model):
    generated_at: AwareDatetime
    positions: list[PublicPositionSnapshot]
    next_cursor: str | None

class ActiveDetail(Model):
    journey: Journey
    position: PublicPositionSnapshot

class ViewportMarker(Model):
    journey_id: str
    train_number: str
    category: str
    coordinates: Coordinate
    calculated_at: AwareDatetime
    schedule_revision: str

class ViewportAggregate(Model):
    coordinates: Coordinate
    count: int = Field(ge=1)

class ViewportResponse(Model):
    revision: str
    generated_at: AwareDatetime
    coverage: Literal['partial', 'unknown']
    explanation: str
    markers: list[ViewportMarker]
    aggregates: list[ViewportAggregate]
    localized_count: int = Field(ge=0)
    next_cursor: str | None

class CorridorsResponse(Model):
    corridors: list[Corridor]
    next_cursor: str | None

class StationMetadata(Model):
    id: str
    name: str | None = None
    codes: list[str]
    provenance: str

class StationsMetadataResponse(Model):
    stations: list[StationMetadata]
    next_cursor: str | None

class ErrorResponse(Model):
    code: str
    message: str
    request_id: str

class SessionCredentials(Model):
    password: str

class Selection(Model):
    journey_ids: list[str] = Field(max_length=10)
    polling_interval_seconds: Literal[300] = 300
    @field_validator('journey_ids')
    @classmethod
    def unique(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('duplicate journey IDs')
        return value

app = FastAPI(title='Target train API', version='1.0.0')
cookie = APIKeyCookie(name='__Host-owner_session', auto_error=True)
errors = {400: {'model': ErrorResponse}, 409: {'model': ErrorResponse}, 429: {'model': ErrorResponse}, 503: {'model': ErrorResponse}, 401: {'model': ErrorResponse}, 403: {'model': ErrorResponse}, 404: {'model': ErrorResponse}, 422: {'model': ErrorResponse}, 500: {'model': ErrorResponse}}

@app.get('/api/v1/public/corridors', response_model=CorridorsResponse, responses=errors)
def corridors(limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/stations', response_model=StationsMetadataResponse, responses=errors)
def station_metadata(limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/journeys', response_model=JourneysResponse, responses=errors)
def journeys(corridor_id: str, include_corridor_binding: bool = False, membership: bool = False, limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/schedule-observations', response_model=ScheduleObservationsResponse, responses=errors)
def schedule_observations(corridor_id: str, limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/journeys/{journey_id}', response_model=Journey, responses=errors)
def journey(journey_id: str, include_corridor_binding: bool = False): raise NotImplementedError
@app.get('/api/v1/public/positions', response_model=PublicPositionsResponse, responses=errors)
def public_positions(corridor_id: str, include_corridor_binding: bool = False, at: AwareDatetime | None = None, limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/search', response_model=JourneysResponse, responses=errors)
def search(q: str = '', corridor_id: str | None = None, stations: str = '', membership: bool = False, limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/position/{journey_id}', response_model=PublicPositionSnapshot, responses=errors)
def position_detail(journey_id: str): raise NotImplementedError
@app.get('/api/v1/public/active-detail/{journey_id}', response_model=ActiveDetail, responses=errors)
def active_detail(journey_id: str): raise NotImplementedError
@app.get('/api/v1/public/viewport', response_model=ViewportResponse, responses=errors)
def viewport(west: float, south: float, east: float, north: float, aggregate: bool = False, at: AwareDatetime | None = None, limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/public/geometries/{geometry_id}', response_model=RouteGeometry, responses=errors)
def geometry(geometry_id: str, version: str): raise NotImplementedError
@app.get('/api/v1/public/status', response_model=StatusResponse, responses=errors)
def public_status(): raise NotImplementedError
@app.get('/api/v1/owner/positions', response_model=PositionsResponse, responses=errors, dependencies=[Security(cookie)])
def owner_positions(corridor_id: str, at: AwareDatetime | None = None, limit: int = Query(100, ge=1, le=100), cursor: str | None = None): raise NotImplementedError
@app.get('/api/v1/owner/geometries/{geometry_id}', response_model=RouteGeometry, responses=errors, dependencies=[Security(cookie)])
def owner_geometry(geometry_id: str, version: str): raise NotImplementedError
@app.get('/api/v1/owner/status', response_model=OwnerStatusResponse, responses=errors, dependencies=[Security(cookie)])
def owner_status(): raise NotImplementedError
@app.post('/api/v1/owner/session', status_code=204, responses=errors)
def login(credentials: SessionCredentials, origin: str = Header()): raise NotImplementedError
@app.delete('/api/v1/owner/session', status_code=204, responses=errors, dependencies=[Security(cookie)])
def logout(origin: str = Header(), x_csrf_token: str = Header()): raise NotImplementedError
@app.put('/api/v1/owner/selection', response_model=Selection, responses=errors, dependencies=[Security(cookie)])
def selection(selection: Selection, origin: str = Header(), x_csrf_token: str = Header()): raise NotImplementedError

# The generated document specifies security metadata; this app is never served.
_original_openapi = app.openapi
def contract_openapi():
    spec = _original_openapi()
    for path, operations in spec['paths'].items():
        if '/owner/' not in path: continue
        for operation in operations.values():
            for response in operation['responses'].values():
                response.setdefault('headers', {})['Cache-Control'] = {'description': 'Always private, no-store', 'schema': {'type': 'string', 'const': 'private, no-store'}}
    for operations in spec['paths'].values():
        for operation in operations.values():
            operation['responses']['429'].setdefault('headers', {})['Retry-After'] = {'description': 'Delay in seconds or HTTP date', 'schema': {'type': 'string'}}
    login_response = spec['paths']['/api/v1/owner/session']['post']['responses']['204']
    login_response['headers']['Set-Cookie'] = {'description': '__Host-owner_session; Secure; HttpOnly; SameSite=Strict; Path=/; no Domain', 'schema': {'type': 'string'}}
    login_response['headers']['X-CSRF-Token'] = {'description': 'Session-bound CSRF token', 'schema': {'type': 'string'}}
    return spec
app.openapi = contract_openapi
