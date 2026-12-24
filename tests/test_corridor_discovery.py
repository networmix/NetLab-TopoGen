"""Corridor pairs: nearest metros, then joins, then bypasses of cut corridors.

Each fixture places metros on road nodes unless it says otherwise. Positions
and road lengths are in kilometres; a road's length is independent of the
straight line between its ends.
"""

from pathlib import Path

import networkx as nx
import pytest
from shapely.geometry import LineString

from netlab_topogen import _integrated_graph as pipeline
from netlab_topogen._config import (
    ClusteringConfig,
    CorridorsConfig,
    DataSources,
    HighwayProcessingConfig,
    ProjectionConfig,
    ValidationConfig,
)
from netlab_topogen._corridors import _road_distances
from netlab_topogen._highway_graph import _build_intersection_graph
from netlab_topogen._metro_clusters import MetroCluster


@pytest.fixture
def discover(monkeypatch):
    """Run corridor discovery for the given metros and roads."""

    def run(places, roads, **corridor_settings):
        def point(name):
            x, y = places.get(name, name)
            return (x * 1000.0, y * 1000.0)

        metros = [MetroCluster(name, name, name, point(name), 1.0) for name in places]
        graph = nx.Graph()
        for a, b, length in roads:
            graph.add_edge(
                point(a),
                point(b),
                length=float(length),
                road_weight=round(length * 1_000_000),
            )
        monkeypatch.setattr(pipeline, "load_metro_clusters", lambda **_: metros)
        monkeypatch.setattr(pipeline, "build_highway_graph", lambda **_: graph)
        graph, _ = pipeline._build_corridor_routes(
            data_sources=DataSources(
                *map(Path, ("uac.zip", "roads.zip", "boundary.zip"))
            ),
            projection=ProjectionConfig(),
            clustering=ClusteringConfig(),
            highway_processing=HighwayProcessingConfig(),
            corridors=CorridorsConfig(**corridor_settings),
            validation=ValidationConfig(max_metro_highway_distance=50),
        )
        return graph

    return run


def pairs(graph):
    return {a + b for a, b, _ in graph.graph["corridor_paths"]}


def lengths(graph):
    return {
        name: sum(graph.edges[edge]["length"] for edge in path)
        for name, path in graph.graph["corridor_paths"].items()
    }


def test_line_is_joined_then_bypassed(discover):
    places = {"A": (0, 0), "B": (10, 0), "C": (30, 0), "D": (35, 0)}
    roads = [("A", "B", 10), ("B", "C", 20), ("C", "D", 5)]
    # Nearest: A-B and C-D. Road order: CD 5, AB 10, BC 20, BD 25, AC 30, AD 35.
    # BC joins the two parts. Every corridor of the path is then a cut: BD
    # bypasses BC and CD, AC bypasses AB, and AD finds no cut left.
    graph = discover(places, roads, k_nearest=1)
    assert pairs(graph) == {"AB", "CD", "BC", "BD", "AC"}
    assert lengths(graph) == {
        ("A", "B", 0): 10,
        ("A", "C", 0): 30,
        ("B", "C", 0): 20,
        ("B", "D", 0): 25,
        ("C", "D", 0): 5,
    }


def test_square_closes_into_its_ring(discover):
    places = {"A": (0, 0), "B": (10, 0), "C": (10, 10), "D": (0, 10)}
    roads = [("A", "B", 10), ("B", "C", 10), ("C", "D", 10), ("D", "A", 10)]
    # Each corner has two neighbours at 10 km; the one with the smaller
    # coordinates wins, giving A-D, A-B and C-D. B-C (10 km by road) comes
    # before both diagonals (20 km) and leaves no cut corridor.
    assert pairs(discover(places, roads, k_nearest=1)) == {"AB", "AD", "BC", "CD"}
    assert pairs(discover(places, roads, k_nearest=2)) == {"AB", "AD", "BC", "CD"}


def test_two_clusters_are_joined_and_bypassed_by_road_distance(discover):
    places = {
        "W1": (0, 0),
        "W2": (10, 0),
        "W3": (0, 10),
        "E1": (100, 0),
        "E2": (110, 0),
        "E3": (100, 10),
    }
    roads = [
        ("W1", "W2", 10),
        ("W1", "W3", 12),
        ("W2", "W3", 15),
        ("E1", "E2", 10),
        ("E1", "E3", 10),
        ("E2", "E3", 15),
        ("W2", "E1", 200),  # the closest pair across, 90 km apart, by a long road
        ("W3", "E3", 100),
    ]
    # Two nearest give each cluster its triangle. Across, by road: E3-W3 100,
    # E1-W3 110, E3-W1 112, then longer. The first joins the clusters and the
    # second bypasses it; W2-E1 stays out at 125 km by its shortest route.
    graph = discover(places, roads, k_nearest=2)
    inner = {"W1W2", "W1W3", "W2W3", "E1E2", "E1E3", "E2E3"}
    assert pairs(graph) == inner | {"E3W3", "E1W3"}
    # Both corridors across share the one 100 km road.
    shared = ((0.0, 10000.0), (100000.0, 10000.0))
    for name, length in [(("E3", "W3", 0), 100), (("E1", "W3", 0), 110)]:
        assert lengths(graph)[name] == length
        route = graph.graph["corridor_paths"][name]
        assert shared in route or shared[::-1] in route


def test_equal_road_distances_are_ordered_by_metro_id(discover):
    hub = (0, 0)
    places = {"D": (0, -10), "C": (-10, 0), "B": (0, 10), "A": (10, 0)}
    roads = [(hub, name, 10) for name in places]
    # Every pair is 20 km apart by road, so the order is AB, AC, AD, BC, BD, CD.
    # The join takes the first three; B-C and B-D bypass the cuts; C-D finds none.
    graph = discover(places, roads, max_edge=0)
    assert pairs(graph) == {"AB", "AC", "AD", "BC", "BD"}


@pytest.mark.parametrize("settings", [{}, {"max_edge": 0}])
def test_two_metros_get_one_corridor(discover, settings):
    graph = discover({"A": (0, 0), "B": (10, 0)}, [("A", "B", 10)], **settings)
    assert lengths(graph) == {("A", "B", 0): 10}


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        # All three others are each metro's nearest.
        ({}, {"AB", "BC", "CD", "AC", "BD", "AD"}),
        # Straight lines up to 9 km: A-D and B-C. A-B (10 km by road) joins
        # them and C-D bypasses the cuts, both longer than the limit.
        ({"max_edge": 9}, {"AD", "BC", "AB", "CD"}),
        # Roads up to 25 km: all but A-D, the closest pair in a straight line.
        ({"max_corridor_distance": 25}, {"AB", "BC", "CD", "AC", "BD"}),
        # Both: only B-C is nearest. A-B and C-D join; A-C and B-D bypass.
        (
            {"max_edge": 9, "max_corridor_distance": 25},
            {"AB", "BC", "CD", "AC", "BD"},
        ),
        # Roads up to 15 km leave the chain; the bypasses are 20 km long.
        ({"max_corridor_distance": 15}, {"AB", "BC", "CD", "AC", "BD"}),
        # No nearest pair at all.
        ({"max_edge": 0}, {"AB", "BC", "CD", "AC", "BD"}),
    ],
)
def test_limits_only_exclude_nearest_pairs(discover, limits, expected):
    # A chain bent so that its ends are 8 km apart but 30 km by road.
    places = {"A": (0, 0), "B": (0, 10), "C": (8, 10), "D": (8, 0)}
    roads = [("A", "B", 10), ("B", "C", 10), ("C", "D", 10)]
    assert pairs(discover(places, roads, k_nearest=3, **limits)) == expected


@pytest.mark.parametrize("limit", [5.5, 1])
def test_limits_do_not_filter_routes(discover, limit):
    places = {"A": (0, 0), "B": (4, 0)}
    roads = [("A", (2, 1), 2.5), ((2, 1), "B", 2.5), ("A", (2, 2), 3), ((2, 2), "B", 3)]
    graph = discover(places, roads, k_paths=2, max_corridor_distance=limit)
    assert lengths(graph) == {
        ("A", "B", 0): 5,
        ("A", "B", 1): 6,
    }


def test_road_distance_is_measured_between_anchors(discover):
    # B is 30 km from its road node (10, 0). Between anchors the order is
    # AB 10, BC 15, CD 20, AC 25, BD 35, AD 45: the chain joins, then A-C and
    # B-D bypass. Counting B's access link would put A-D (45) before B-D (65).
    places = {"A": (0, 0), "B": (10, 30), "C": (25, 0), "D": (45, 0)}
    roads = [("A", (10, 0), 10), ((10, 0), "C", 15), ("C", "D", 20)]
    graph = discover(places, roads, max_edge=0)
    assert pairs(graph) == {"AB", "BC", "CD", "AC", "BD"}
    assert lengths(graph)["A", "B", 0] == 40
    assert lengths(graph)["B", "D", 0] == 65


def test_road_distance_of_a_divided_road_is_exact():
    # 100 m and 200 m of one chain are 300,000 mm, although the chain's two
    # lengths in kilometres add up to 0.30000000000000004.
    road = LineString([(0, 0), (100, 0), (300, 0)])
    graph = pipeline._contract_degree2_chains(
        _build_intersection_graph([road], 10.0), set()
    )
    ((_, _, chain),) = graph.edges(data=True)
    assert chain["length"] > 0.3
    ends = {"a": (0.0, 0.0), "b": (300.0, 0.0)}
    assert _road_distances(graph, ends) == {("a", "b"): 300_000}
