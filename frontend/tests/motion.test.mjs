import { test } from "node:test";
import assert from "node:assert/strict";
import { position, sliceRouteGeometry } from "../src/motion.ts";
const t = "2026-01-01T10:";
const stop = (n, c, a, d) => ({
  station_id: String(n),
  sequence: n,
  timezone: "UTC",
  kind: "stop",
  chainage_m: c,
  arrival_utc: a,
  departure_utc: d,
});
const j = {
  id: "j",
  geometry_id: "g",
  geometry_version: "v",
  stops: [
    stop(0, 0, null, t + "00:00Z"),
    stop(1, 500, t + "10:00Z", t + "15:00Z"),
    stop(2, 1000, t + "25:00Z", null),
  ],
};
const g = {
  id: "g",
  version: "v",
  verified: true,
  length_m: 1000,
  coordinates: [
    [0, 0],
    [1, 0],
    [2, 0],
  ],
};
const p = {
  journey_id: "j",
  coordinates: [0, 0],
  geometry_id: "g",
  geometry_version: "v",
  stale: false,
};
const at = (s) => Date.parse(t + s + ":00Z");
test("movement follows verified geometry and holds during stops", () => {
  assert.deepEqual(position(j, p, g, at("05")), [0.5, 0]);
  assert.deepEqual(position(j, p, g, at("12")), [1, 0]);
  assert.deepEqual(position(j, p, g, at("20")), [1.5, 0]);
  assert.deepEqual(position(j, p, g, at("26")), [2, 0]);
});
test("unverified, mismatched, stale and absent positions cannot invent a location", () => {
  assert.deepEqual(position(j, p, { ...g, verified: false }, at("05")), [0, 0]);
  assert.deepEqual(
    position(j, p, { ...g, version: "wrong" }, at("05")),
    [0, 0],
  );
  assert.deepEqual(position(j, { ...p, stale: true }, g, at("05")), [0, 0]);
  assert.equal(position(j, { ...p, coordinates: null }, g, at("05")), null);
});
test("short routes retain bends and clip endpoints on forward and reverse geometry", () => {
  const bend = {
    ...g,
    coordinates: [
      [0, 0],
      [1, 0],
      [1, 1],
    ],
    length_m: 1000,
  };
  for (const route of [
    bend,
    { ...bend, coordinates: [...bend.coordinates].reverse() },
  ]) {
    const clipped = sliceRouteGeometry(route, 250, 750);
    assert.equal(clipped.length, 3);
    assert.deepEqual(clipped[1], route.coordinates[1]);
    assert.ok(Math.abs(clipped[0][0] - route.coordinates[0][0]) < 0.51);
    assert.ok(Math.abs(clipped[2][1] - route.coordinates[2][1]) < 0.51);
  }
  assert.deepEqual(sliceRouteGeometry(bend, 750, 250), []);
  assert.deepEqual(sliceRouteGeometry(bend, null, 500), []);
  assert.deepEqual(
    sliceRouteGeometry({ ...bend, verified: false }, 0, 500),
    [],
  );
});

test("snapshot must match journey and geometry before drawing", async () => {
  const { matchesSnapshot } = await import("../src/motion.ts");
  const snapshot = { ...p, journey_id: "j" };
  assert.equal(matchesSnapshot(j, snapshot), true);
  assert.equal(matchesSnapshot(j, { ...snapshot, geometry_version: "new" }), false);
  assert.equal(matchesSnapshot(j, { ...snapshot, journey_id: "other" }), false);
});

test("partial corridor rejects outside span, bad binding and revision mismatch", () => {
  const partial = { ...j, schedule_revision: "r", geometry_id: null, geometry_version: null, corridor_binding: { geometry_id: "g", geometry_version: "v", start_sequence: 0, end_sequence: 1, chainages_m: [0, 500] } };
  const snap = { ...p, schedule_revision: "r" };
  assert.deepEqual(position(partial, snap, g, at("05")), [0.5, 0]);
  assert.equal(position(partial, snap, g, at("20")), null);
  assert.equal(position(partial, { ...snap, schedule_revision: "old" }, g, at("05")), null);
  assert.equal(position({ ...partial, corridor_binding: { ...partial.corridor_binding, chainages_m: [500, 0] } }, snap, g, at("05")), null);
});
