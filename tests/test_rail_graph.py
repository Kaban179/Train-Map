"""Graph tests use invented OSM-shaped fixtures, not real train routes."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("build_rail_route", Path(__file__).parents[1] / "tools/build_rail_route.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def export(ways):
    return {"elements": [
        {"type": "node", "id": i, "lon": lon, "lat": lat}
        for i, lon, lat in [(1, 30, 55), (2, 30, 55.01), (3, 30.01, 55.01), (4, 30, 55.01)]
    ] + ways}


def way(identity, nodes, service=None):
    tags = {"railway": "rail"}
    if service:
        tags["service"] = service
    return {"type": "way", "id": identity, "nodes": nodes, "tags": tags}


def test_follows_connected_bend_and_records_chainage():
    result = module.build_route(export([way(10, [1, 2, 3])]), [1, 2, 3])
    assert len(result["geometry"]["coordinates"]) == 3
    assert result["properties"]["checkpoint_fractions"][1] > 0
    assert result["properties"]["checkpoint_fractions"][-1] == 1
    assert result["properties"]["reviewed"] is False


def test_equal_coordinates_do_not_join_separate_osm_nodes():
    with pytest.raises(ValueError, match="disconnected"):
        module.build_route(export([way(10, [1, 2]), way(11, [4, 3])]), [1, 3])


def test_yard_track_does_not_create_shortcut():
    with pytest.raises(ValueError, match="outside"):
        module.build_route(export([way(10, [1, 2]), way(11, [2, 3], "yard")]), [1, 3])
