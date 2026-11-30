import type { Journey, PublicPositionSnapshot, RouteGeometry } from "./api";
const radians = (x: number) => (x * Math.PI) / 180;
function distance(a: [number, number], b: [number, number]) {
  const dlat = radians(b[1] - a[1]),
    dlon = radians(b[0] - a[0]);
  const h =
    Math.sin(dlat / 2) ** 2 +
    Math.cos(radians(a[1])) * Math.cos(radians(b[1])) * Math.sin(dlon / 2) ** 2;
  return 12742000 * Math.asin(Math.min(1, Math.sqrt(h)));
}
const cache = new WeakMap<
  RouteGeometry,
  { lengths: number[]; cumulative: number[]; total: number }
>();
function lengthsFor(g: RouteGeometry) {
  let result = cache.get(g);
  if (!result) {
    const lengths = g.coordinates
      .slice(1)
      .map((b, i) => distance(g.coordinates[i], b));
    const cumulative = [0];
    for (const value of lengths) cumulative.push(cumulative.at(-1)! + value);
    result = { lengths, cumulative, total: cumulative.at(-1)! };
    cache.set(g, result);
  }
  return result;
}
export function matchesSnapshot(j: Journey, p: PublicPositionSnapshot): boolean {
  return p.journey_id === j.id && p.geometry_id === j.geometry_id && p.geometry_version === j.geometry_version;
}
export function position(
  j: Journey,
  p: PublicPositionSnapshot,
  g: RouteGeometry | undefined,
  now: number,
): [number, number] | null {
  if (!p.coordinates) return null;
  if (
    p.stale ||
    !g ||
    !g.verified ||
    g.id !== j.geometry_id ||
    g.version !== j.geometry_version ||
    p.geometry_id !== g.id ||
    p.geometry_version !== g.version
  )
    return p.coordinates;
  const s = j.stops;
  if (
    s.length < 2 ||
    g.length_m <= 0 ||
    s.some((x) => x.chainage_m === null || x.chainage_m > g.length_m)
  )
    return p.coordinates;
  let chain: number | undefined;
  for (const stop of s) {
    const arrival = stop.arrival_utc ? Date.parse(stop.arrival_utc) : null;
    const departure = stop.departure_utc
      ? Date.parse(stop.departure_utc)
      : null;
    if (
      arrival !== null &&
      departure !== null &&
      now >= arrival &&
      now <= departure
    ) {
      chain = stop.chainage_m!;
      break;
    }
  }
  if (chain === undefined)
    for (let i = 0; i < s.length - 1; i++) {
      const a = s[i],
        b = s[i + 1];
      if (!a.departure_utc || !b.arrival_utc) continue;
      const start = Date.parse(a.departure_utc),
        end = Date.parse(b.arrival_utc);
      if (now >= start && now <= end && end > start) {
        chain =
          a.chainage_m! +
          ((b.chainage_m! - a.chainage_m!) * (now - start)) / (end - start);
        break;
      }
    }
  const first = s[0].departure_utc || s[0].arrival_utc,
    last = s.at(-1)!.arrival_utc || s.at(-1)!.departure_utc;
  if (chain === undefined && first && now <= Date.parse(first))
    chain = s[0].chainage_m!;
  if (chain === undefined && last && now >= Date.parse(last))
    chain = s.at(-1)!.chainage_m!;
  if (chain === undefined || g.coordinates.length < 2) return p.coordinates;
  const { lengths, cumulative, total } = lengthsFor(g);
  if (total <= 0) return p.coordinates;
  const target = (chain / g.length_m) * total;
  let low = 0,
    high = lengths.length - 1;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (cumulative[mid + 1] < target) low = mid + 1;
    else high = mid;
  }
  const t = lengths[low] ? (target - cumulative[low]) / lengths[low] : 0;
  return [
    g.coordinates[low][0] +
      (g.coordinates[low + 1][0] - g.coordinates[low][0]) * t,
    g.coordinates[low][1] +
      (g.coordinates[low + 1][1] - g.coordinates[low][1]) * t,
  ];
}
export function sliceRouteGeometry(
  g: RouteGeometry,
  first: number | null,
  last: number | null,
): [number, number][] {
  if (
    !g.verified ||
    first === null ||
    last === null ||
    !Number.isFinite(first) ||
    !Number.isFinite(last) ||
    !Number.isFinite(g.length_m) ||
    g.length_m <= 0 ||
    first < 0 ||
    last > g.length_m ||
    first >= last ||
    g.coordinates.length < 2
  )
    return [];
  const { lengths, cumulative, total } = lengthsFor(g);
  if (!Number.isFinite(total) || total <= 0) return [];
  const a = (first / g.length_m) * total,
    b = (last / g.length_m) * total;
  const point = (target: number): [number, number] => {
    let i = 0;
    while (i < lengths.length - 1 && cumulative[i + 1] < target) i++;
    const t = lengths[i] ? (target - cumulative[i]) / lengths[i] : 0;
    return [
      g.coordinates[i][0] + (g.coordinates[i + 1][0] - g.coordinates[i][0]) * t,
      g.coordinates[i][1] + (g.coordinates[i + 1][1] - g.coordinates[i][1]) * t,
    ];
  };
  return [
    point(a),
    ...g.coordinates.filter((_, i) => cumulative[i] > a && cumulative[i] < b),
    point(b),
  ];
}
