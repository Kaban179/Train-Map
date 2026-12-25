export type Coord = [number, number];
export function paddedViewport(west: number, south: number, east: number, north: number): [number, number, number, number] | null {
  if (![west, south, east, north].every(Number.isFinite) || west >= east || south >= north) return null;
  const dx = (east - west) * 0.1, dy = (north - south) * 0.1;
  const result: [number, number, number, number] = [Math.max(-180, west - dx), Math.max(-90, south - dy), Math.min(180, east + dx), Math.min(90, north + dy)];
  return result[0] < result[2] && result[1] < result[3] ? result : null;
}
export type Padding = {
  left: number;
  right: number;
  top: number;
  bottom: number;
};
export type Camera = {
  getZoom(): number;
  project(coord: Coord): { x: number; y: number };
  unproject(point: [number, number]): { lng: number; lat: number };
  jumpTo(options: { center: Coord; zoom: number }, eventData?: { followCamera: boolean }): unknown;
};
export function shouldRefreshOnMove(event: { followCamera?: boolean }): boolean {
  return event.followCamera !== true;
}
export function verifiedBinding(
  j:
    { geometry_id: string | null; geometry_version: string | null } | undefined,
  p:
    { geometry_id: string | null; geometry_version: string | null } | undefined,
  g: { id: string; version: string; verified: boolean } | undefined,
): boolean {
  return !!(
    j &&
    p &&
    g?.verified &&
    j.geometry_id === g.id &&
    j.geometry_version === g.version &&
    p.geometry_id === g.id &&
    p.geometry_version === g.version
  );
}
export function updateFollow(
  camera: Camera,
  coord: Coord | null,
  follow: boolean,
  manual: boolean,
  unavailable: boolean,
  padding: Padding,
  size: { width: number; height: number },
): boolean {
  if (!follow || manual || unavailable || !coord) return false;
  const pt = camera.project(coord),
    targetX = (padding.left + size.width - padding.right) / 2,
    targetY = (padding.top + size.height - padding.bottom) / 2;
  const zoom = Math.min(camera.getZoom(), 16);
  if (
    Math.abs(pt.x - targetX) < 0.1 &&
    Math.abs(pt.y - targetY) < 0.1 &&
    zoom === camera.getZoom()
  )
    return false;
  const center = camera.unproject([
    pt.x + size.width / 2 - targetX,
    pt.y + size.height / 2 - targetY,
  ]);
  camera.jumpTo({ center: [center.lng, center.lat], zoom }, { followCamera: true });
  return true;
}
export function frozenPosition(
  previous: Coord | undefined,
  snapshot: Coord | null,
  unavailable: boolean,
  current: Coord | null,
): Coord | null {
  if (!snapshot) return null;
  return unavailable ? previous || snapshot : current;
}

export function bulkUpdateInterval(positionedCount: number): number {
  return positionedCount <= 100 ? 33 : 125;
}
