import type {
  Journey as BaseJourney,
  PublicPositionSnapshot as BasePosition,
  RouteGeometry,
  StatusResponse,
  CorridorsResponse,
  JourneysResponse,
  PublicPositionsResponse,
  ScheduleObservation,
} from "../../contracts/api";
export type { RouteGeometry, StatusResponse };
export type Journey = BaseJourney & { corridor_binding?: { geometry_id: string; geometry_version: string; start_sequence: number; end_sequence: number; chainages_m: number[] } | null };
export type PublicPositionSnapshot = BasePosition & { schedule_revision?: string };
export type Station = {
  type: "Feature";
  geometry: { type: "Point"; coordinates: [number, number] };
  properties: {
    provider_code: string;
    name: string;
    coordinate_source: string;
  };
};
export type Stations = { type: "FeatureCollection"; features: Station[] };
class HttpError extends Error {
  status: number;
  constructor(status: number) {
    super(`Ошибка загрузки (${status})`);
    this.status = status;
  }
}
async function get<T>(url: string): Promise<T> {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new HttpError(r.status);
  return r.json();
}
async function pages<T>(
  url: string,
  key: string,
  optionalFirst404 = false,
  onPage?: (items: T[]) => void,
): Promise<T[]> {
  let cursor: string | null = null;
  const all: T[] = [];
  let restarts = 0;
  while (true) {
    let page: Record<string, unknown>;
    try {
      page = await get(
        url +
          (url.includes("?") ? "&" : "?") +
          "limit=100" +
          (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
      );
    } catch (e) {
      if (cursor && e instanceof HttpError && e.status === 409 && restarts++ < 2) {
        cursor = null;
        all.length = 0;
        onPage?.([]);
        continue;
      }
      if (
        optionalFirst404 &&
        !cursor &&
        e instanceof HttpError &&
        e.status === 404
      )
        return [];
      throw e;
    }
    all.push(...(page[key] as T[]));
    onPage?.([...all]);
    cursor = page.next_cursor as string | null;
    if (!cursor) break;
  }
  return all;
}
export async function load(corridorId?: string) {
  const [corridors, stations, status] = await Promise.all([
    pages<CorridorsResponse["corridors"][number]>(
      "/api/v1/public/corridors",
      "corridors",
    ),
    get<Stations>("/geometry/stations.geojson"),
    get<StatusResponse>("/api/v1/public/status"),
  ]);
  const corridor = corridors.find((item) => item.id === corridorId) || corridors[0];
  if (!corridor) throw Error("Нет доступного коридора");
  const q = "?include_corridor_binding=true&corridor_id=" + encodeURIComponent(corridor.id);
  const [journeys, positions] = await Promise.all([
    pages<Journey>(
      "/api/v1/public/journeys" + q,
      "journeys",
    ),
    pages<PublicPositionSnapshot>(
      "/api/v1/public/positions" + q,
      "positions",
    ),
  ]);
  return {
    corridor,
    corridors,
    stations,
    status,
    journeys,
    positions: positions.filter((position) => {
      const journey = journeys.find((item) => item.id === position.journey_id);
      const binding = journey?.corridor_binding;
      return journey && (!binding && position.schedule_revision === undefined || typeof position.schedule_revision === "string" && position.schedule_revision === journey.schedule_revision) && (binding?.geometry_id ?? journey.geometry_id) === position.geometry_id && (binding?.geometry_version ?? journey.geometry_version) === position.geometry_version;
    }),
    observations: [] as ScheduleObservation[],
  };
}
export function geometry(id: string, version: string) {
  return get<RouteGeometry>(
    "/api/v1/public/geometries/" +
      encodeURIComponent(id) +
      "?version=" +
      encodeURIComponent(version),
  );
}

export function loadObservations(
  query: string,
  onPage?: (items: ScheduleObservation[]) => void,
) {
  return pages<ScheduleObservation>(
    "/api/v1/public/schedule-observations" + query,
    "observations",
    true,
    onPage,
  );
}
