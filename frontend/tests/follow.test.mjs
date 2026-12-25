import { test } from "node:test";
import assert from "node:assert/strict";
import {
  updateFollow,
  frozenPosition,
  verifiedBinding,
  bulkUpdateInterval,
  paddedViewport,
  shouldRefreshOnMove,
} from "../src/follow.ts";
test("following does not interrupt viewport pagination; manual and timer refresh remain available", async () => {
  let controller, starts = 0;
  const refresh = () => { controller?.abort(); controller = new AbortController(); starts++; return controller.signal; };
  const first = refresh();
  const camera = { getZoom: () => 10, project: () => ({x: 100, y: 100}), unproject: () => ({lng: 1, lat: 2}), jumpTo: (_options, event) => { if (shouldRefreshOnMove(event)) refresh(); } };
  for (let i = 0; i < 20; i++) updateFollow(camera, [1, 2], true, false, false, {left: 0, right: 0, top: 0, bottom: 0}, {width: 100, height: 100});
  assert.equal(first.aborted, false); // both pages can finish on the same signal
  await Promise.resolve();
  assert.equal(first.aborted, false);
  assert.equal(starts, 1);
  if (shouldRefreshOnMove({})) refresh();
  assert.equal(first.aborted, true);
  const manual = controller.signal;
  refresh(); // timer invokes refresh directly
  assert.equal(manual.aborted, true);
  assert.equal(starts, 3);
});
test("viewport includes a margin while respecting geographic limits", () => {
  assert.deepEqual(paddedViewport(30, 50, 40, 60), [29, 49, 41, 61]);
  assert.deepEqual(paddedViewport(-179, -89, 179, 89), [-180, -90, 180, 90]);
  assert.equal(paddedViewport(NaN, 0, 1, 1), null);
  assert.equal(paddedViewport(10, 0, 9, 1), null);
  assert.equal(paddedViewport(200, 0, 210, 1), null);
});
test("camera uses unobscured frame and never follows manual or unavailable positions", () => {
  const calls = [];
  const map = {
    getZoom: () => 18,
    project: () => ({ x: 720, y: 450 }),
    unproject: ([x, y]) => ({ lng: x, lat: y }),
    jumpTo: (o) => calls.push(o),
  };
  const pad = { left: 765, right: 0, top: 0, bottom: 0 },
    size = { width: 1440, height: 900 };
  assert.equal(updateFollow(map, [1, 2], true, false, false, pad, size), true);
  assert.deepEqual(calls[0], { center: [337.5, 450], zoom: 16 });
  assert.equal(updateFollow(map, [1, 2], true, true, false, pad, size), false);
  assert.equal(updateFollow(map, [1, 2], true, false, true, pad, size), false);
  assert.equal(calls.length, 1);
});
test("only matching verified geometry enables follow", () => {
  const j = { geometry_id: "g", geometry_version: "v" },
    g = { id: "g", version: "v", verified: true };
  assert.equal(verifiedBinding(j, j, g), true);
  assert.equal(verifiedBinding(j, j, { ...g, verified: false }), false);
  assert.equal(
    verifiedBinding(j, { ...j, geometry_version: "other" }, g),
    false,
  );
  assert.equal(verifiedBinding(j, j, undefined), false);
});
test("missing positions never return stale previous coordinates", () => {
  assert.deepEqual(frozenPosition([1, 2], [3, 4], true, null), [1, 2]);
  assert.equal(frozenPosition([1, 2], null, true, null), null);
});

test("ordinary scenes update more often than the 1000-train stress scene", () => {
  assert.ok(bulkUpdateInterval(100) < bulkUpdateInterval(1000));
  assert.equal(bulkUpdateInterval(1000), 125);
});
