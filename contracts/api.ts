// Generated from openapi.json; do not edit.
export type ActiveDetail = { "journey": Journey; "position": PublicPositionSnapshot; };
export type Corridor = { "id": string; "name": string; "station_ids": Array<string>; "coverage_version": string; };
export type CorridorBinding = { "geometry_id": string; "geometry_version": string; "start_sequence": number; "end_sequence": number; "chainages_m": Array<number>; };
export type CorridorsResponse = { "corridors": Array<Corridor>; "next_cursor": string | null; };
export type CoverageStatus = { "corridor_id": string; "state": "complete" | "partial" | "unknown" | "unavailable"; "explanation": string | null; "exclusions": Array<string>; "categories": Array<string>; "service_date": string; "checked_at": string; };
export type ErrorResponse = { "code": string; "message": string; "request_id": string; };
export type Journey = { "id": string; "corridor_id": string; "service_date": string; "origin_timezone": string; "train_number": string; "category": string; "schedule_revision": string; "geometry_id": string | null; "geometry_version": string | null; "stops": Array<StopCall>; "corridor_binding"?: CorridorBinding | null; };
export type JourneysResponse = { "journeys": Array<Journey>; "next_cursor": string | null; };
export type OwnerSourceStatus = { "source": "yandex" | "rzd"; "state": "ok" | "stale" | "unavailable" | "unknown" | "policy_blocked"; "last_success_at": string | null; "last_event_at": string | null; "failure_reason": string | null; };
export type OwnerStatusResponse = { "sources": Array<OwnerSourceStatus>; "coverage": Array<CoverageStatus>; };
export type PositionSnapshot = { "journey_id": string; "geometry_id": string | null; "geometry_version": string | null; "calculated_at": string; "coordinates": [number, number] | null; "missing_reason": "no_data" | "no_schedule" | "unresolved_match" | "stale" | "outside_coverage" | "cancelled" | "insufficient_geometry" | "source_unavailable" | null; "method": "schedule_estimate" | "event_estimate" | null; "source_observed_at": string | null; "source_received_at": string | null; "source": "yandex" | "rzd"; "stale": boolean; };
export type PositionsResponse = { "generated_at": string; "positions": Array<PositionSnapshot>; "next_cursor": string | null; };
export type PublicPositionSnapshot = { "journey_id": string; "geometry_id": string | null; "geometry_version": string | null; "calculated_at": string; "coordinates": [number, number] | null; "missing_reason": "no_data" | "no_schedule" | "unresolved_match" | "stale" | "outside_coverage" | "cancelled" | "insufficient_geometry" | "source_unavailable" | null; "method": "schedule_estimate" | null; "source_observed_at": string | null; "source_received_at": string | null; "source": "yandex"; "stale": boolean; "schedule_revision"?: string | null; };
export type PublicPositionsResponse = { "generated_at": string; "positions": Array<PublicPositionSnapshot>; "next_cursor": string | null; };
export type RouteGeometry = { "id": string; "version": string; "coordinates": Array<[number, number]>; "length_m": number; "provenance": "osm"; "license": string; "imported_at": string; "checksum": string; "verified": boolean; };
export type ScheduleObservation = { "id": string; "corridor_id": string; "source": "yandex"; "train_number": string; "category": string; "station_id": string; "arrival_utc": string | null; "departure_utc": string | null; "query_date": string; "query_event": "arrival" | "departure"; "received_at": string; "linked_journey_id": string | null; "missing_reason": "unresolved_match" | null; };
export type ScheduleObservationsResponse = { "observations": Array<ScheduleObservation>; "unresolved_count": number; "rejected_threads_count": number; "next_cursor": string | null; };
export type Selection = { "journey_ids": Array<string>; "polling_interval_seconds"?: 300; };
export type SessionCredentials = { "password": string; };
export type SourceStatus = { "source": "yandex"; "state": "ok" | "stale" | "unavailable" | "unknown" | "policy_blocked"; "last_success_at": string | null; "last_event_at": string | null; "failure_reason": string | null; };
export type StationMetadata = { "id": string; "name"?: string | null; "codes": Array<string>; "provenance": string; };
export type StationsMetadataResponse = { "stations": Array<StationMetadata>; "next_cursor": string | null; };
export type StatusResponse = { "sources": Array<SourceStatus>; "coverage": Array<CoverageStatus>; };
export type StopCall = { "station_id": string; "sequence": number; "timezone": string; "kind": "stop" | "pass"; "chainage_m": number | null; "arrival_utc": string | null; "departure_utc": string | null; };
export type ViewportAggregate = { "coordinates": [number, number]; "count": number; };
export type ViewportMarker = { "journey_id": string; "train_number": string; "category": string; "coordinates": [number, number]; "calculated_at": string; "schedule_revision": string; };
export type ViewportResponse = { "revision": string; "generated_at": string; "coverage": "partial" | "unknown"; "explanation": string; "markers": Array<ViewportMarker>; "aggregates": Array<ViewportAggregate>; "localized_count": number; "next_cursor": string | null; };

export interface Paths {
  "/api/v1/owner/geometries/{geometry_id}": {
    get: { parameters: { "geometry_id": string; "version": string; }; body: never; responses: { "200": RouteGeometry; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/owner/positions": {
    get: { parameters: { "corridor_id": string; "at"?: string | null; "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": PositionsResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/owner/selection": {
    put: { parameters: { "origin": string; "x-csrf-token": string; }; body: Selection; responses: { "200": Selection; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/owner/session": {
    delete: { parameters: { "origin": string; "x-csrf-token": string; }; body: never; responses: { "204": void; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
    post: { parameters: { "origin": string; }; body: SessionCredentials; responses: { "204": void; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/owner/status": {
    get: { parameters: {  }; body: never; responses: { "200": OwnerStatusResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/active-detail/{journey_id}": {
    get: { parameters: { "journey_id": string; }; body: never; responses: { "200": ActiveDetail; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/corridors": {
    get: { parameters: { "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": CorridorsResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/geometries/{geometry_id}": {
    get: { parameters: { "geometry_id": string; "version": string; }; body: never; responses: { "200": RouteGeometry; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/journeys": {
    get: { parameters: { "corridor_id": string; "include_corridor_binding"?: boolean; "membership"?: boolean; "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": JourneysResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/journeys/{journey_id}": {
    get: { parameters: { "journey_id": string; "include_corridor_binding"?: boolean; }; body: never; responses: { "200": Journey; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/position/{journey_id}": {
    get: { parameters: { "journey_id": string; }; body: never; responses: { "200": PublicPositionSnapshot; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/positions": {
    get: { parameters: { "corridor_id": string; "include_corridor_binding"?: boolean; "at"?: string | null; "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": PublicPositionsResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/schedule-observations": {
    get: { parameters: { "corridor_id": string; "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": ScheduleObservationsResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/search": {
    get: { parameters: { "q"?: string; "corridor_id"?: string | null; "stations"?: string; "membership"?: boolean; "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": JourneysResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/stations": {
    get: { parameters: { "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": StationsMetadataResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/status": {
    get: { parameters: {  }; body: never; responses: { "200": StatusResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
  "/api/v1/public/viewport": {
    get: { parameters: { "west": number; "south": number; "east": number; "north": number; "aggregate"?: boolean; "at"?: string | null; "limit"?: number; "cursor"?: string | null; }; body: never; responses: { "200": ViewportResponse; "400": ErrorResponse; "401": ErrorResponse; "403": ErrorResponse; "404": ErrorResponse; "409": ErrorResponse; "422": ErrorResponse; "429": ErrorResponse; "500": ErrorResponse; "503": ErrorResponse; } };
  };
}
