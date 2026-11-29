import { test } from "node:test";
import assert from "node:assert/strict";
import { fixture, renewFixture } from "../src/fixture.ts";
test("fixture refresh keeps schedule and route, refreshing only snapshot freshness", () => {
  const f = fixture({ type: "FeatureCollection", features: [] }, [
    [0, 0],
    [1, 0],
  ]);
  const updated = renewFixture(f.data, "2026-01-01T00:00:00Z");
  assert.strictEqual(updated.journeys, f.data.journeys);
  assert.strictEqual(updated.journeys[0].stops, f.data.journeys[0].stops);
  assert.strictEqual(
    updated.positions[0].calculated_at,
    "2026-01-01T00:00:00Z",
  );
  assert.strictEqual(f.geometry.coordinates[1][0], 1);
});
