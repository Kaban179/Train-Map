import cartographicStationsJson from "./cartographic-stations.json?raw";
import { useEffect, useRef } from "react";
import maplibregl, { type GeoJSONSource } from "maplibre-gl";
import type {
  Journey,
  PublicPositionSnapshot,
  RouteGeometry,
  Stations,
} from "./api";
import { matchesSnapshot, position, sliceRouteGeometry, effectiveBinding } from "./motion";
import {
  updateFollow,
  frozenPosition,
  verifiedBinding,
  bulkUpdateInterval,
  paddedViewport,
  shouldRefreshOnMove,
} from "./follow";
import "maplibre-gl/dist/maplibre-gl.css";
type Props = {
  dark: boolean;
  stations: Stations;
  journeys: Journey[];
  positions: PublicPositionSnapshot[];
  geometries: Record<string, RouteGeometry>;
  selected: string | null;
  follow: boolean;
  offline: boolean;
  onFollowStop: () => void;
  onTrain: (id: string) => void;
  onStation: (id: string) => void;
};
function getFollowPadding(container: HTMLElement) {
  const bounds = container.getBoundingClientRect();
  const padding = { left: 0, right: 0, top: 0, bottom: 0 };
  const rect = (selector: string) => {
    const element = document.querySelector<HTMLElement>(selector);
    if (!element || !element.getClientRects().length) return null;
    return element.getBoundingClientRect();
  };
  if (bounds.width <= 600) {
    const top = rect(".mobile-top"),
      bottom = rect(".detail");
    if (top) padding.top = Math.max(0, top.bottom - bounds.top + 12);
    if (bottom) padding.bottom = Math.max(0, bounds.bottom - bottom.top + 12);
  } else {
    const panel = rect(".panel"),
      detail = rect(".detail");
    padding.left =
      Math.max(0, (detail || panel)?.right || 0) - bounds.left + 12;
  }
  return padding;
}
const cartographicData = JSON.parse(cartographicStationsJson) as GeoJSON.FeatureCollection<GeoJSON.Point>;
const RAIL_MIN_ZOOM = 9;

function stationLayers(stations: Stations) {
  const old = stations as GeoJSON.FeatureCollection<GeoJSON.Point>;
  const used = new Set<number>();
  const features = old.features.map((feature) => {
    const [lon, lat] = feature.geometry.coordinates;
    const normalize = (value: unknown) => String(value || "").toLowerCase().replace(/ё/g, "е").replace(/[^а-яa-z0-9]/g, "");
    const name = normalize(feature.properties?.name);
    const osmId = feature.properties?.osm_node_id && `node/${feature.properties.osm_node_id}`;
    let best = -1, distance = 0.002;
    cartographicData.features.forEach((candidate, i) => {
      const [x, y] = candidate.geometry.coordinates;
      const d = Math.hypot((x - lon) * Math.cos(lat * Math.PI / 180), y - lat);
      const otherName = normalize(candidate.properties?.name);
      const sameName = (name.includes("ленинградскийвокзал") && otherName === "москвапассажирская") || name === otherName || (Math.min(name.length, otherName.length) >= 5 && (name.includes(otherName) || otherName.includes(name)));
      if (candidate.properties?.osm_id === osmId) { best = i; distance = -1; }
      else if (sameName && d < distance) { distance = d; best = i; }
    });
    if (best >= 0) used.add(best);
    return { ...feature, properties: { ...feature.properties, kind: name.includes("ленинградскийвокзал") ? "terminal" : best >= 0 ? cartographicData.features[best].properties?.kind : "station" } };
  });
  return { old: { type: "FeatureCollection" as const, features }, extra: { type: "FeatureCollection" as const, features: cartographicData.features.filter((_, i) => !used.has(i)) } };
}
export default function MapView(props: Props) {
  const viewportMarkers = useRef<Array<{journey_id: string; coordinates: [number, number]}>>([]);
  const viewportAggregates = useRef<Array<{coordinates: [number, number]; count: number}>>([]);
  const container = useRef<HTMLDivElement>(null),
    map = useRef<maplibregl.Map | null>(null),
    latest = useRef(props),
    markerCount = useRef(0),
    manualStop = useRef(false);
  latest.current = props;
  useEffect(() => {
    const m = new maplibregl.Map({
      container: container.current!,
      style: "/styles/bright.json",
      center: [36.98, 56.05],
      zoom: 8.8,
      maxZoom: 18,
    });
    map.current = m;
    let benchmarking = false;
    const startBenchmark = () => {
      benchmarking = true;
      window.dispatchEvent(
        new CustomEvent("map-benchmark-ready", {
          detail: {
            ready:
              m.loaded() &&
              m.areTilesLoaded() &&
              !!m.getSource("trains") &&
              m.isSourceLoaded("trains"),
            markerCount: markerCount.current,
          },
        }),
      );
      m.triggerRepaint();
    };
    const stopBenchmark = () => {
      benchmarking = false;
    };
    if (import.meta.env.DEV) {
      window.addEventListener("map-benchmark-start", startBenchmark);
      window.addEventListener("map-benchmark-stop", stopBenchmark);
      m.on("render", () => {
        if (benchmarking) {
          window.dispatchEvent(
            new CustomEvent("map-benchmark-frame", {
              detail: markerCount.current,
            }),
          );
          m.triggerRepaint();
        }
      });
    }
    const stopOnInput = () => {
      if (latest.current.follow) {
        manualStop.current = true;
        latest.current.onFollowStop();
      }
    };
    const canvasContainer = m.getContainer();
    canvasContainer.addEventListener("pointerdown", stopOnInput);
    canvasContainer.addEventListener("wheel", stopOnInput, { passive: true });
    m.addControl(
      new maplibregl.NavigationControl({ showCompass: false }),
      "bottom-right",
    );
    m.on("dragstart", (e) => {
      if (e.originalEvent) {
        manualStop.current = true;
        latest.current.onFollowStop();
      }
    });
    m.on("zoomstart", (e) => {
      if (e.originalEvent) {
        manualStop.current = true;
        latest.current.onFollowStop();
      }
    });
    m.on("rotatestart", (e) => {
      if (e.originalEvent) {
        manualStop.current = true;
        latest.current.onFollowStop();
      }
    });
    m.on("style.load", async () => {
      const dark = latest.current.dark;
      for (const id of dark
        ? ["railway_transit", "railway_transit_dashline", "railway_minor", "railway_minor_dashline", "railway", "railway_dashline"]
        : [
            "tunnel-railway",
            "railway-transit",
            "railway-service",
            "railway",
            "bridge-railway",
            "railway-transit-hatching",
            "railway-service-hatching",
            "railway-hatching",
            "bridge-railway-hatching",
          ]) {
        if (m.getLayer(id)) {
          m.setLayerZoomRange(id, RAIL_MIN_ZOOM, 24);
          if (dark && id.includes("dashline")) {
            m.setLayoutProperty(id, "visibility", "none");
            continue;
          }
          if (id.includes("hatching")) continue;
          m.setPaintProperty(id, "line-color", dark ? "#e6b85b" : "#6b7280");
          m.setPaintProperty(id, "line-width", [
            "interpolate",
            ["linear"],
            ["zoom"],
            10,
            1.5,
            13,
            2.5,
            16,
            4,
            20,
            8,
          ]);
        }
      }
      try {
        const r = await fetch("/geometry/corridor.geojson");
        if (r.ok) {
          const data = await r.json();
          if (!m.getSource("corridor")) {
            m.addSource("corridor", { type: "geojson", data, tolerance: 0 });
            m.addLayer({
              id: "corridor",
              type: "line",
              source: "corridor",
              minzoom: RAIL_MIN_ZOOM,
              layout: { "line-cap": "round", "line-join": "round" },
              paint: {
                "line-color": dark ? "#ffe08a" : "#4b5563",
                "line-width": [
                  "interpolate",
                  ["linear"],
                  ["zoom"],
                  8,
                  2,
                  16,
                  4,
                ],
              },
            });
          }
        }
      } catch {
        /* map remains usable */
      }
      if (!m.getSource("cartographic-stations")) {
        m.addSource("cartographic-stations", { type: "geojson", data: stationLayers(latest.current.stations).extra });
        m.addLayer({ id: "cartographic-stations", type: "circle", source: "cartographic-stations", minzoom: RAIL_MIN_ZOOM,
          paint: { "circle-radius": ["case", ["==", ["get", "kind"], "terminal"], 7, ["==", ["get", "kind"], "halt"], 2.5, 4],
            "circle-color": ["case", ["==", ["get", "kind"], "halt"], "#111111", "#d34b3f"],
            "circle-stroke-color": "#fff", "circle-stroke-width": 1 } });
        m.addLayer({ id: "cartographic-station-labels", type: "symbol", source: "cartographic-stations", minzoom: 11,
          layout: { "text-field": ["get", "name"], "text-font": ["Noto Sans Regular"], "text-size": 11, "text-offset": [0, 1.1], "text-anchor": "top", "text-optional": true },
          paint: { "text-color": dark ? "#eee" : "#263943", "text-halo-color": dark ? "#17242b" : "#fff", "text-halo-width": 1 } });
      }
      if (!m.getSource("stations")) {
        m.addSource("stations", {
          type: "geojson",
          data: stationLayers(latest.current.stations).old,
        });
        m.addLayer({
          id: "stations",
          type: "circle",
          source: "stations",
          minzoom: RAIL_MIN_ZOOM,
          paint: {
            "circle-radius": ["case", ["==", ["get", "kind"], "terminal"], 7, ["==", ["get", "kind"], "halt"], 2.5, 4],
            "circle-color": ["case", ["==", ["get", "kind"], "halt"], "#111111", "#d34b3f"],
            "circle-stroke-color": "#fff",
            "circle-stroke-width": 1,
          },
        });
        m.addLayer({
          id: "station-labels",
          type: "symbol",
          source: "stations",
          minzoom: 10,
          layout: {
            "text-field": ["get", "name"],
            "text-font": ["Noto Sans Regular"],
            "text-size": 11,
            "text-offset": [0, 1.1],
            "text-anchor": "top",
            "text-optional": true,
          },
          paint: {
            "text-color": dark ? "#eee" : "#263943",
            "text-halo-color": dark ? "#17242b" : "#fff",
            "text-halo-width": 1,
          },
        });
      }
      if (!m.getSource("selected-route")) {
        m.addSource("selected-route", {
          type: "geojson",
          data: { type: "FeatureCollection", features: [] },
        });
        m.addLayer({
          id: "selected-route",
          type: "line",
          source: "selected-route",
          minzoom: RAIL_MIN_ZOOM,
          layout: { "line-cap": "round", "line-join": "round" },
          paint: {
            "line-color": "#2474e8",
            "line-width": 4,
            "line-opacity": 0.8,
          },
        });
      }
      if (!m.getSource("train-aggregates")) {
        m.addSource("train-aggregates", { type: "geojson", data: {type: "FeatureCollection", features: []} });
        m.addLayer({ id: "train-aggregate-circles", type: "circle", source: "train-aggregates", maxzoom: 9, paint: {"circle-radius": 15, "circle-color": "#2474e8", "circle-stroke-width": 2, "circle-stroke-color": "white"} });
        m.addLayer({ id: "train-aggregate-counts", type: "symbol", source: "train-aggregates", maxzoom: 9, layout: {"text-field": ["to-string", ["get", "count"]], "text-size": 12}, paint: {"text-color": "white"} });
      }
      if (!m.getSource("trains")) {
        m.addSource("trains", {
          type: "geojson",
          data: { type: "FeatureCollection", features: [] },
        });
        m.addLayer({
          id: "train-halo",
          type: "circle",
          source: "trains",
          minzoom: RAIL_MIN_ZOOM,
          filter: ["==", ["get", "selected"], true],
          paint: {
            "circle-radius": 16,
            "circle-color": "#2b75ee",
            "circle-opacity": 0.2,
          },
        });
        m.addLayer({
          id: "trains",
          type: "circle",
          source: "trains",
          minzoom: RAIL_MIN_ZOOM,
          paint: {
            "circle-radius": ["case", ["get", "selected"], 9, 5],
            "circle-color": "#2474e8",
            "circle-stroke-color": "white",
            "circle-stroke-width": ["case", ["get", "selected"], 2, 0],
          },
        });
      }
    });
    m.on("click", "trains", (e) => {
      const id = e.features?.[0]?.properties?.id;
      if (id) latest.current.onTrain(id);
    });
    m.on("click", "cartographic-stations", (e) => {
      if (m.queryRenderedFeatures(e.point, { layers: ["stations", "trains"] }).length) return;
      const name = e.features?.[0]?.properties?.name;
      if (name) {
        const content = document.createElement("div");
        content.textContent = `${name} — расписание недоступно`;
        new maplibregl.Popup().setLngLat(e.lngLat).setDOMContent(content).addTo(m);
      }
    });
    m.on("click", "stations", (e) => {
      const id = e.features?.[0]?.properties?.provider_code;
      if (id) latest.current.onStation(id);
    });
    return () => {
      canvasContainer.removeEventListener("pointerdown", stopOnInput);
      canvasContainer.removeEventListener("wheel", stopOnInput);
      window.removeEventListener("map-benchmark-start", startBenchmark);
      window.removeEventListener("map-benchmark-stop", stopBenchmark);
      map.current = null;
      m.remove();
    };
  }, []);
  useEffect(() => {
    if (props.follow) manualStop.current = false;
  }, [props.follow]);
  useEffect(() => {
    const source = map.current?.getSource("stations") as
      GeoJSONSource | undefined;
    const layers = stationLayers(props.stations);
    source?.setData(layers.old);
    (map.current?.getSource("cartographic-stations") as GeoJSONSource | undefined)?.setData(layers.extra);
  }, [props.stations]);
  useEffect(() => {
    const m = map.current;
    if (m)
      m.setStyle(props.dark ? "/styles/dark.json" : "/styles/bright.json", {
        diff: false,
      });
  }, [props.dark]);
  useEffect(() => {
    const m = map.current;
    if (!m) return;
    let frame = 0,
      lastBulk = 0;
    let previousRoute: GeoJSONSource | undefined;
    let previousGeometry: RouteGeometry | undefined;
    let previousSelected: Journey | undefined;
    let previousPositions: PublicPositionSnapshot[] | undefined;
    let previousJourneys: Journey[] | undefined;
    let byId = new Map<string, PublicPositionSnapshot>();
    let byJourney = new Map<string, Journey>();
    const frozen = new Map<string, [number, number]>();
    let marker: maplibregl.Marker | null = null;
    const updateMarkerVisibility = () => {
      if (marker) marker.getElement().style.display = m.getZoom() < RAIL_MIN_ZOOM ? "none" : "";
    };
    m.on("zoom", updateMarkerVisibility);
    let controller: AbortController | null = null;
    let generation = 0;
    const cache = new Map<string, Array<{journey_id: string; coordinates: [number, number]}>>();
    const refreshViewport = async () => {
      if (import.meta.env.DEV && new URLSearchParams(location.search).get("fixture") === "1") return;
      const bounds = m.getBounds();
      const viewport = paddedViewport(bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth());
      if (!viewport) return;
      const [west, south, east, north] = viewport;
      const aggregate = m.getZoom() < RAIL_MIN_ZOOM;
      const key = [west, south, east, north].map(x => x.toFixed(3)).join(",") + aggregate;
      const id = ++generation;
      controller?.abort();
      controller = new AbortController();
      const signal = controller.signal;
      const markers: Array<{journey_id: string; coordinates: [number, number]}> = [];
      let cursor: string | null = null;
      let aggregates: Array<{coordinates: [number, number]; count: number}> = [];
      try {
        do {
          const q = new URLSearchParams({ west: String(west), south: String(south), east: String(east), north: String(north), limit: "100" });
          if (aggregate) q.set("aggregate", "true");
          if (cursor) q.set("cursor", cursor);
          const response = await fetch(`/api/v1/public/viewport?${q}`, {signal, cache: "no-store"});
          if (!response.ok) throw new Error("viewport unavailable");
          const data = await response.json();
          markers.push(...data.markers);
          aggregates = data.aggregates;
          cursor = data.next_cursor;
        } while (cursor);
        if (id !== generation) return;
        viewportMarkers.current = markers;
        viewportAggregates.current = aggregates;
        cache.delete(key); cache.set(key, markers);
        while (cache.size > 16) cache.delete(cache.keys().next().value!);
        lastBulk = 0;
      } catch (e) {
        if (signal.aborted || id !== generation) return;
        viewportMarkers.current = [];
        viewportAggregates.current = [];
        lastBulk = 0;
      }
    };
    const onViewportMove = (event: { followCamera?: boolean }) => {
      if (shouldRefreshOnMove(event)) refreshViewport();
    };
    m.on("moveend", onViewportMove);
    const viewportTimer = window.setInterval(refreshViewport, 10000);
    refreshViewport();

    const tick = (now: number) => {
      frame = requestAnimationFrame(tick);
      const p = latest.current,
        wall = Date.now();
      if (p.positions !== previousPositions) {
        byId = new Map(p.positions.map((x) => [x.journey_id, x]));
        previousPositions = p.positions;
      }
      if (p.journeys !== previousJourneys) {
        byJourney = new Map(p.journeys.map((x) => [x.id, x]));
        previousJourneys = p.journeys;
      }
      const coordinate = (
        j: Journey,
        snap: PublicPositionSnapshot,
      ): [number, number] | null => {
        if (!matchesSnapshot(j, snap)) {
          frozen.delete(j.id);
          return null;
        }
        const binding = effectiveBinding(j);
        const g = binding.id && binding.version ? p.geometries[binding.id + "@" + binding.version] : undefined;
        const unavailable =
          p.offline ||
          snap.stale ||
          wall - Date.parse(snap.calculated_at) > 120000;
        const coord = j.corridor_binding && unavailable ? null : frozenPosition(
          frozen.get(j.id),
          snap.coordinates,
          unavailable,
          unavailable ? null : position(j, snap, g, wall),
        );
        if (coord) frozen.set(j.id, coord);
        else frozen.delete(j.id);
        return coord;
      };
      const selected = p.selected ? byJourney.get(p.selected) : undefined;
      const snap = selected ? byId.get(selected.id) : undefined;
      const selectedCoord =
        selected && snap ? coordinate(selected, snap) : null;
      const unavailable =
        !snap ||
        p.offline ||
        snap.stale ||
        wall - Date.parse(snap.calculated_at) > 120000;
      const selectedBinding = selected ? effectiveBinding(selected) : undefined;
      const selectedGeometry = selectedBinding?.id && selectedBinding.version
        ? p.geometries[selectedBinding.id + "@" + selectedBinding.version] : undefined;
      const route = m.getSource("selected-route") as GeoJSONSource | undefined;
      if (
        route &&
        (route !== previousRoute ||
          selectedGeometry !== previousGeometry ||
          selected !== previousSelected)
      ) {
        const stops = selected ? effectiveBinding(selected, selectedGeometry).stops : [];
        const valid =
          selected &&
          selectedGeometry &&
          selectedGeometry.id === selectedBinding?.id &&
          selectedGeometry.version === selectedBinding?.version &&
          stops.length >= 2 &&
          stops.every(
            (stop, i) =>
              stop.chainage_m !== null &&
              Number.isFinite(stop.chainage_m) &&
              stop.chainage_m >= 0 &&
              stop.chainage_m <= selectedGeometry.length_m &&
              (i === 0 || stop.chainage_m >= stops[i - 1].chainage_m!),
          );
        const clipped = valid
          ? sliceRouteGeometry(
              selectedGeometry,
              stops[0].chainage_m,
              stops.at(-1)!.chainage_m,
            )
          : [];
        route.setData(
          clipped.length >= 2
            ? {
                type: "Feature",
                properties: {},
                geometry: {
                  type: "LineString",
                  coordinates: clipped,
                },
              }
            : { type: "FeatureCollection", features: [] },
        );
        previousRoute = route;
        previousGeometry = selectedGeometry;
        previousSelected = selected;
      }
      if (selectedCoord && selected) {
        if (!marker) {
          const element = document.createElement("div");
          element.className = "selected-train-marker";
          const dot = document.createElement("span");
          dot.className = "selected-train-dot";
          const pill = document.createElement("span");
          pill.className = "train-pill";
          element.append(dot, pill);
          marker = new maplibregl.Marker({
            element,
            anchor: "center",
            subpixelPositioning: true,
          })
            .setLngLat(selectedCoord)
            .addTo(m);
          updateMarkerVisibility();
        }
        marker.getElement().lastElementChild!.textContent =
          selected.train_number;
        marker.setLngLat(selectedCoord);
        updateFollow(
          m,
          selectedCoord,
          p.follow,
          manualStop.current,
          unavailable || !verifiedBinding(selectedBinding ? { geometry_id: selectedBinding.id, geometry_version: selectedBinding.version } : undefined, snap, selectedGeometry) || !selected || !snap || !matchesSnapshot(selected, snap),
          getFollowPadding(m.getContainer()),
          {
            width: m.getContainer().clientWidth,
            height: m.getContainer().clientHeight,
          },
        );
      } else if (marker) {
        marker.remove();
        marker = null;
      }
      if (
        now - lastBulk >=
        bulkUpdateInterval(markerCount.current || p.journeys.length)
      ) {
        lastBulk = now;
        const features: GeoJSON.Feature<GeoJSON.Point>[] = [];
        if (import.meta.env.DEV && new URLSearchParams(location.search).get("fixture") === "1") {
          for (const j of p.journeys) {
            if (j.id === p.selected) continue;
            const snap = byId.get(j.id), coord = snap && coordinate(j, snap);
            if (coord) features.push({type: "Feature", properties: {id: j.id, selected: false}, geometry: {type: "Point", coordinates: coord}});
          }
        }
        for (const marker of viewportMarkers.current) {
          if (marker.journey_id === p.selected) continue;
          features.push({ type: "Feature", properties: { id: marker.journey_id, selected: false }, geometry: { type: "Point", coordinates: marker.coordinates } });
        }
        const aggregateSource = m.getSource("train-aggregates") as GeoJSONSource | undefined;
        aggregateSource?.setData({type: "FeatureCollection", features: viewportAggregates.current.map(item => ({type: "Feature", properties: {count: item.count}, geometry: {type: "Point", coordinates: item.coordinates}}))});
        const source = m.getSource("trains") as GeoJSONSource | undefined;
        if (source) {
          markerCount.current = features.length + (selectedCoord ? 1 : 0);
          source.setData({ type: "FeatureCollection", features });
        }
      }
    };
    frame = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(frame);
      m.off("zoom", updateMarkerVisibility);
      m.off("moveend", onViewportMove);
      clearInterval(viewportTimer);
      controller?.abort();
      marker?.remove();
    };
  }, []);
  return (
    <div
      className="map"
      ref={container}
      aria-label="Карта железнодорожного коридора"
    />
  );
}
