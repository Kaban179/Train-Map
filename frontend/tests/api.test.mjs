import { test } from "node:test";
import assert from "node:assert/strict";
import { loadObservations, loadObservationPage } from "../src/api.ts";
test("observation pages are fetched only on demand", async () => {
  const original = globalThis.fetch;
  const urls = [];
  try {
    globalThis.fetch = async url => { urls.push(String(url)); return {ok: true, json: async () => ({observations: [], next_cursor: "next"})}; };
    await loadObservationPage("c");
    assert.equal(urls.length, 1);
    await loadObservationPage("c", "next");
    assert.equal(urls.length, 2);
    assert.match(urls[1], /cursor=next/);
  } finally { globalThis.fetch = original; }
});
test("observations paginate and only an absent endpoint is optional", async () => {
  const original = globalThis.fetch;
  try {
    let count = 0;
    globalThis.fetch = async () => ({
      ok: true,
      json: async () =>
        ++count === 1
          ? { observations: [{ id: "a" }], next_cursor: "next" }
          : { observations: [{ id: "b" }], next_cursor: null },
    });
    const progress = [];
    assert.deepEqual(
      (
        await loadObservations("?corridor_id=x", (rows) =>
          progress.push(rows.length),
        )
      ).map((x) => x.id),
      ["a", "b"],
    );
    assert.deepEqual(progress, [1, 2]);
    globalThis.fetch = async () => ({ ok: false, status: 404 });
    assert.deepEqual(await loadObservations("?corridor_id=x"), []);
    globalThis.fetch = async () => ({ ok: false, status: 503 });
    await assert.rejects(loadObservations("?corridor_id=x"), /503/);
    count = 0;
    globalThis.fetch = async () =>
      ++count === 1
        ? {
            ok: true,
            json: async () => ({ observations: [], next_cursor: "next" }),
          }
        : { ok: false, status: 404 };
    await assert.rejects(loadObservations("?corridor_id=x"), /404/);
  } finally {
    globalThis.fetch = original;
  }
});
test("main load does not wait for station observation pages", async () => {
  const original = globalThis.fetch;
  const requested = [];
  try {
    globalThis.fetch = async (url) => {
      requested.push(url);
      const data = url.includes("/corridors")
        ? { corridors: [{ id: "c" }], next_cursor: null }
        : url.includes("/journeys")
          ? { journeys: [{ id: "j" }], next_cursor: null }
          : url.includes("/positions")
            ? { positions: [], next_cursor: null }
            : {};
      return { ok: true, json: async () => data };
    };
    const { load } = await import("../src/api.ts");
    const result = await load();
    assert.equal(result.journeys.length, 1);
    assert.equal(
      requested.some((url) => url.includes("schedule-observations")),
      false,
    );
  } finally {
    globalThis.fetch = original;
  }
});

test("cursor conflict restarts from the new revision without mixing pages", async () => {
  const original = globalThis.fetch;
  let count = 0;
  try {
    globalThis.fetch = async () => {
      count++;
      if (count === 2) return { ok: false, status: 409 };
      const data = count === 1
        ? { observations: [{ id: "old-2026-11-29" }], next_cursor: "old" }
        : count === 3
          ? { observations: [{ id: "new-2026-11-30" }], next_cursor: "new" }
          : { observations: [{ id: "new-second" }], next_cursor: null };
      return { ok: true, json: async () => data };
    };
    const progress = [];
    const rows = await loadObservations("?corridor_id=x", (items) => progress.push(items.map((x) => x.id)));
    assert.deepEqual(rows.map((x) => x.id), ["new-2026-11-30", "new-second"]);
    assert.deepEqual(progress[1], []);
  } finally { globalThis.fetch = original; }
});

test("search requests confirmed corridor membership and preserves paging", async () => {
  const original = globalThis.fetch;
  let requested;
  try {
    globalThis.fetch = async (url) => {
      requested = new URL(url, "http://test");
      return {ok: true, json: async () => ({journeys: [], next_cursor: null})};
    };
    const {searchJourneys} = await import("../src/api.ts");
    await searchJourneys("a", "123", "next", "far");
    assert.equal(requested.searchParams.get("membership"), "true");
    assert.equal(requested.searchParams.get("corridor_id"), "a");
    assert.equal(requested.searchParams.get("cursor"), "next");
    assert.equal(requested.searchParams.get("stations"), "far");
  } finally { globalThis.fetch = original; }
});
