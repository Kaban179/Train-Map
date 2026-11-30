import type {
  Journey,
  PublicPositionSnapshot,
  RouteGeometry,
  Stations,
  StatusResponse,
} from "./api";
export function fixture(stations: Stations, coordinates: [number, number][]) {
  const rad = (x: number) => (x * Math.PI) / 180;
  const length = coordinates.slice(1).reduce((sum, b, i) => {
    const a = coordinates[i],
      dlat = rad(b[1] - a[1]),
      dlon = rad(b[0] - a[0]);
    const h =
      Math.sin(dlat / 2) ** 2 +
      Math.cos(rad(a[1])) * Math.cos(rad(b[1])) * Math.sin(dlon / 2) ** 2;
    return sum + 12742000 * Math.asin(Math.min(1, Math.sqrt(h)));
  }, 0);
  const now = Date.now(),
    start = new Date(now - 300000).toISOString(),
    end = new Date(now + 300000).toISOString();
  const g: RouteGeometry = {
    id: "synthetic",
    version: "test",
    verified: true,
    coordinates,
    length_m: length,
    provenance: "osm",
    license: "TEST ONLY",
    imported_at: start,
    checksum: "test",
  };
  const journeys: Journey[] = Array.from({ length: 1000 }, (_, i) => {
    const a = new Date(now - (360 + i * 2.88) * 1000).toISOString(),
      b = new Date(now + (3240 - i * 2.88) * 1000).toISOString();
    return {
      id: `synthetic-${i}`,
      corridor_id: "test",
      service_date: start.slice(0, 10),
      origin_timezone: "Europe/Moscow",
      train_number: String(6000 + i),
      category: i % 2 ? "suburban" : "train",
      schedule_revision: "test",
      geometry_id: "synthetic",
      geometry_version: "test",
      stops: [
        {
          station_id:
            stations.features[0]?.properties.provider_code || "test-a",
          sequence: 0,
          timezone: "Europe/Moscow",
          kind: "stop",
          chainage_m: 0,
          arrival_utc: a,
          departure_utc: a,
        },
        {
          station_id:
            stations.features.at(-1)?.properties.provider_code || "test-b",
          sequence: 1,
          timezone: "Europe/Moscow",
          kind: "stop",
          chainage_m: length,
          arrival_utc: b,
          departure_utc: b,
        },
      ],
    };
  });
  const positions: PublicPositionSnapshot[] = journeys.map((j) => ({
    journey_id: j.id,
    geometry_id: "synthetic",
    geometry_version: "test",
    calculated_at: new Date(now).toISOString(),
    coordinates: coordinates[0],
    missing_reason: null,
    method: "schedule_estimate",
    source: "yandex",
    source_observed_at: null,
    source_received_at: new Date(now).toISOString(),
    stale: false,
  }));
  const status: StatusResponse = {
    sources: [
      {
        source: "yandex",
        state: "ok",
        last_success_at: start,
        last_event_at: null,
        failure_reason: null,
      },
    ],
    coverage: [],
  };
  return {
    data: {
      corridors: [],
      corridor: {
        id: "test",
        name: "Тест",
        station_ids: [],
        coverage_version: "test",
      },
      stations,
      status,
      journeys,
      positions,
      observations: [],
    },
    geometry: g,
  };
}

export function renewFixture<T extends { positions: PublicPositionSnapshot[] }>(
  data: T,
  at: string,
): T {
  return {
    ...data,
    positions: data.positions.map((p) => ({
      ...p,
      calculated_at: at,
      source_received_at: at,
    })),
  };
}
