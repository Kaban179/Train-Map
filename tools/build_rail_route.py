"""Build a candidate railway route from a local Overpass JSON export.

No network access. Node IDs must be selected and reviewed by the operator.
This proves graph connectivity, not that a particular train uses this track.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import math
from pathlib import Path
from typing import Any

MAX_INPUT_BYTES = 100 * 1024 * 1024
EXCLUDED_SERVICE = {"yard", "siding", "spur"}


def metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Spherical distance, suitable for selecting a candidate track path."""
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    hav = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12_742_000 * math.asin(min(1.0, math.sqrt(hav)))


def build_route(document: dict[str, Any], checkpoints: list[int]) -> dict[str, Any]:
    """Dijkstra through explicit checkpoints; never bridge missing OSM nodes."""
    if len(checkpoints) < 2 or len(set(checkpoints)) != len(checkpoints):
        raise ValueError("provide at least two distinct ordered checkpoints")
    nodes: dict[int, tuple[float, float]] = {}
    graph: dict[int, list[tuple[int, float, int]]] = {}
    for element in document["elements"]:
        if element.get("type") == "node":
            point = (float(element["lon"]), float(element["lat"]))
            if not all(math.isfinite(v) for v in point) or not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90):
                raise ValueError("invalid OSM node coordinates")
            nodes[int(element["id"])] = point
    for element in document["elements"]:
        tags = element.get("tags", {})
        if element.get("type") != "way" or tags.get("railway") != "rail":
            continue
        if tags.get("service") in EXCLUDED_SERVICE or tags.get("access") == "no":
            continue
        if any(key in tags for key in ("construction", "disused:railway", "abandoned:railway")):
            continue
        ids = element["nodes"]
        for start, end in zip(ids, ids[1:]):
            if start not in nodes or end not in nodes:
                raise ValueError(f"incomplete export: way {element['id']} references missing nodes")
            length = metres(nodes[start], nodes[end])
            if length == 0:
                continue
            # Bidirectional topology: not a signalling or dispatch routing engine.
            graph.setdefault(start, []).append((end, length, element["id"]))
            graph.setdefault(end, []).append((start, length, element["id"]))
    route_nodes = [checkpoints[0]]
    way_ids: set[int] = set()
    chainages = [0.0]
    total = 0.0
    for origin, destination in zip(checkpoints, checkpoints[1:]):
        if origin not in graph or destination not in graph:
            raise ValueError("checkpoint is outside the eligible railway graph")
        queue = [(0.0, origin)]
        best = {origin: 0.0}
        previous: dict[int, tuple[int, int]] = {}
        while queue:
            distance, node = heapq.heappop(queue)
            if distance != best[node]:
                continue
            if node == destination:
                break
            for neighbour, length, way_id in graph[node]:
                proposed = distance + length
                if proposed < best.get(neighbour, math.inf):
                    best[neighbour] = proposed
                    previous[neighbour] = (node, way_id)
                    heapq.heappush(queue, (proposed, neighbour))
        if destination not in best:
            raise ValueError(f"disconnected checkpoints {origin} -> {destination}; no straight-line fallback")
        path = [destination]
        while path[-1] != origin:
            parent, way_id = previous[path[-1]]
            way_ids.add(way_id)
            path.append(parent)
        route_nodes.extend(reversed(path[:-1]))
        total += best[destination]
        chainages.append(total)
    coordinates = [nodes[node] for node in route_nodes]
    checksum = hashlib.sha256(json.dumps(coordinates, separators=(",", ":")).encode()).hexdigest()
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": coordinates},
        "properties": {
            "geometry_source": "OpenStreetMap (candidate route; manual QA required)",
            "license": "ODbL-1.0", "attribution": "© OpenStreetMap contributors",
            "license_url": "https://www.openstreetmap.org/copyright",
            "osm_timestamp": document.get("osm3s", {}).get("timestamp_osm_base"),
            "osm_node_ids": route_nodes, "osm_way_ids": sorted(way_ids),
            "checkpoints": checkpoints, "checkpoint_metres": chainages,
            "checkpoint_fractions": [value / total for value in chainages],
            "length_metres": total, "sha256": checksum, "reviewed": False,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--via", required=True, help="comma-separated OSM node IDs in route order")
    args = parser.parse_args()
    with args.input.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        parser.error("input exceeds 100 MiB; filter the extract first")
    try:
        route = build_route(json.loads(raw), [int(value) for value in args.via.split(",")])
    except (ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    route["properties"]["input_sha256"] = hashlib.sha256(raw).hexdigest()
    args.output.write_text(json.dumps(route, ensure_ascii=False), encoding="utf-8")
    print(f"Candidate: {route['properties']['length_metres'] / 1000:.1f} km; manual QA required")


if __name__ == "__main__":
    main()
