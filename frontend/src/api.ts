import type {
  Journey,
  PublicPositionSnapshot,
  RouteGeometry,
  StatusResponse,
  CorridorsResponse,
  JourneysResponse,
  PublicPositionsResponse,
} from "../../contracts/api";
export type { Journey, PublicPositionSnapshot, RouteGeometry, StatusResponse };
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
async function get<T>(url: string): Promise<T> {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw Error(`Ошибка загрузки (${r.status})`);
  return r.json();
}
async function pages<T>(url: string, key: string): Promise<T[]> {
  let cursor: string | null = null;
  const all: T[] = [];
  do {
    const page: Record<string, unknown> = await get(
      url +
        (url.includes("?") ? "&" : "?") +
        "limit=100" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
    );
    all.push(...(page[key] as T[]));
    cursor = page.next_cursor as string | null;
  } while (cursor);
  return all;
}
export async function load() {
  const [corridors, stations, status] = await Promise.all([
    pages<CorridorsResponse["corridors"][number]>(
      "/api/v1/public/corridors",
      "corridors",
    ),
    get<Stations>("/geometry/stations.geojson"),
    get<StatusResponse>("/api/v1/public/status"),
  ]);
  const corridor = corridors[0];
  if (!corridor) throw Error("Нет доступного коридора");
  const q = "?corridor_id=" + encodeURIComponent(corridor.id);
  const [journeys, positions] = await Promise.all([
    pages<JourneysResponse["journeys"][number]>(
      "/api/v1/public/journeys" + q,
      "journeys",
    ),
    pages<PublicPositionsResponse["positions"][number]>(
      "/api/v1/public/positions" + q,
      "positions",
    ),
  ]);
  return { corridor, stations, status, journeys, positions };
}
export function geometry(id: string, version: string) {
  return get<RouteGeometry>(
    "/api/v1/public/geometries/" +
      encodeURIComponent(id) +
      "?version=" +
      encodeURIComponent(version),
  );
}
