"""Tests for integrated graph construction and chain contraction."""

from pathlib import Path

import networkx as nx
import pytest
from shapely.geometry import LineString

from netlab_topogen._config import (
    ClusteringConfig,
    CorridorsConfig,
    DataSources,
    HighwayProcessingConfig,
    ProjectionConfig,
    ValidationConfig,
)
from netlab_topogen._highway_graph import _build_intersection_graph
from netlab_topogen._integrated_graph import (
    _contract_degree2_chains,
    _keep_largest_road_piece,
    anchor_metros,
)
from netlab_topogen._metro_clusters import MetroCluster

# A closed square of eight vertices, in units of the caller's choosing.
SQUARE_RING = [(0, 0), (1, 0), (2, 0), (2, 1), (2, 2), (1, 2), (0, 2), (0, 1), (0, 0)]


def test_ambiguous_nearest_road_vertices_are_refused_in_either_order():
    metro = MetroCluster("0001", "central", "Central", 1, (0.0, 0.0), 1)
    a, b = (-5.0, 0.0), (5.0, 0.0)
    for ends in ((a, b), (b, a)):
        graph = nx.Graph()
        graph.add_edge(*ends)
        with pytest.raises(ValueError) as error:
            anchor_metros([metro], graph, ValidationConfig())
        assert str(error.value) == (
            "Metro central (ID 0001) has equally near road vertices "
            "(-5.0, 0.0) and (5.0, 0.0)"
        )


def add_road(G, u, v, km):
    """Add a road edge with both lengths, as the snapped-edge constructor does."""
    G.add_edge(u, v, length=km, road_weight=round(km * 1_000_000))


def roads(*lines):
    """Build the road graph of the given polylines on the default 10 m grid."""
    return _build_intersection_graph([LineString(line) for line in lines], 10.0)


class TestDegree2Contraction:
    def test_contract_simple_chain(self):
        G = nx.Graph()
        add_road(G, (0.0, 0.0), (50.0, 0.0), 50.0)
        add_road(G, (50.0, 0.0), (100.0, 0.0), 50.0)
        add_road(G, (100.0, 0.0), (150.0, 0.0), 50.0)

        contracted = _contract_degree2_chains(G)

        assert len(contracted.nodes) == 2
        assert len(contracted.edges) == 1

        edge_data = list(contracted.edges(data=True))[0][2]
        assert "length" in edge_data
        assert edge_data["length"] == 150.0  # Sum of original lengths
        assert edge_data["road_weight"] == 150_000_000

        assert "geometry" in edge_data
        geometry = edge_data["geometry"]
        assert (
            len(geometry) == 4
        )  # All points in the path: start, middle1, middle2, end
        assert geometry == [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0), (150.0, 0.0)]

    def test_contract_isolated_cycle(self):
        G = nx.Graph()
        add_road(G, (0.0, 0.0), (100.0, 0.0), 100.0)
        add_road(G, (100.0, 0.0), (100.0, 100.0), 100.0)
        add_road(G, (100.0, 100.0), (0.0, 100.0), 100.0)
        add_road(G, (0.0, 100.0), (0.0, 0.0), 100.0)

        contracted = _contract_degree2_chains(G)

        assert nx.is_isomorphic(contracted, G)
        assert sum(d["length"] for _, _, d in contracted.edges(data=True)) == 400.0
        assert (
            nx.shortest_path_length(
                contracted, (0.0, 0.0), (100.0, 100.0), weight="length"
            )
            == 200.0
        )

    def test_contract_mixed_topology(self):
        G = nx.Graph()
        # Junction with 3 branches
        add_road(G, (0.0, 0.0), (50.0, 0.0), 50.0)  # Branch 1 (part of chain)
        add_road(G, (0.0, 0.0), (0.0, 50.0), 50.0)  # Branch 2 (stub)
        add_road(G, (0.0, 0.0), (0.0, -50.0), 50.0)  # Branch 3 (stub)

        add_road(G, (50.0, 0.0), (100.0, 0.0), 50.0)
        add_road(G, (100.0, 0.0), (150.0, 0.0), 50.0)

        contracted = _contract_degree2_chains(G)

        junction = (0.0, 0.0)
        assert junction in contracted.nodes
        assert len(list(contracted.neighbors(junction))) == 3

        edge_lengths = [data["length"] for _, _, data in contracted.edges(data=True)]
        assert 150.0 in edge_lengths  # Contracted chain
        assert edge_lengths.count(50.0) == 2  # Two stubs

    def test_geometry_path_correctness(self):
        G = nx.Graph()
        add_road(G, (0.0, 0.0), (50.0, 0.0), 50.0)
        add_road(G, (50.0, 0.0), (100.0, 0.0), 50.0)

        contracted = _contract_degree2_chains(G)

        edge_data = list(contracted.edges(data=True))[0][2]
        geometry = edge_data["geometry"]

        assert len(geometry) == len(set(geometry))
        assert geometry == [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0)]

    def test_contraction_adds_millimeters_exactly(self):
        # 100 m and 200 m are 300,000 mm, although the two lengths in
        # kilometers add up to 0.30000000000000004.
        contracted = _contract_degree2_chains(roads([(0, 0), (100, 0), (300, 0)]))
        ((_, _, edge),) = contracted.edges(data=True)
        assert edge["road_weight"] == 300_000
        assert edge["length"] > 0.3


WEST = [(0, 0), (300, 0)]


class TestLargestRoadPiece:
    def test_keeps_the_most_road_not_the_most_nodes(self):
        long_road = [(0, 0), (45000, 0)]
        ring = [(30000 + 200 * x, 30000 + 200 * y) for x, y in SQUARE_RING]
        for lines in ([long_road, ring], [ring, long_road]):
            G = roads(*lines)
            assert len(G) == 2 + 8
            _keep_largest_road_piece(G)
            assert set(G) == {(0.0, 0.0), (45000.0, 0.0)}
            assert G.number_of_edges() == 1

    def test_equal_lengths_keep_the_piece_with_the_smallest_node(self):
        east = [(5000, 0), (6000, 0)]
        north = [(0, 9000), (1000, 9000)]
        south = [(0, 1000), (1000, 1000)]
        for lines in ([east, north, south], [south, north, east]):
            G = roads(*lines)
            _keep_largest_road_piece(G)
            assert set(G) == {(0.0, 1000.0), (1000.0, 1000.0)}

    @pytest.mark.parametrize(
        ("west", "east"),
        [
            (WEST, [(20000, 0), (20300, 0)]),
            # A vertex on the way does not make a road longer, although its
            # two parts in kilometers add up to 0.30000000000000004.
            (WEST, [(20000, 0), (20100, 0), (20300, 0)]),
            ([(0, 0), (200, 0), (300, 0)], [(20000, 0), (20100, 0), (20300, 0)]),
        ],
    )
    def test_equal_lengths_tie_however_a_road_is_divided(self, west, east):
        G = roads(east, west)
        _keep_largest_road_piece(G)
        assert min(G) == (0.0, 0.0) and max(G) == (300.0, 0.0)

    @pytest.mark.parametrize(
        "east", [[(20000, 0), (20310, 0)], [(20000, 0), (20100, 0), (20310, 0)]]
    )
    def test_a_longer_road_wins_however_it_is_divided(self, east):
        G = roads(WEST, east)
        _keep_largest_road_piece(G)
        assert min(G) == (20000.0, 0.0) and max(G) == (20310.0, 0.0)

    def test_road_length_is_summed_exactly(self):
        # Ten 100 m edges are 1 km of road, although their lengths in
        # kilometers, added one by one, give 0.9999999999999999. They tie with
        # the single 1 km edge, and the piece with the smaller node is kept.
        tenths = [(100 * i, 0) for i in range(11)]
        whole = [(20000, 0), (21000, 0)]
        G = roads(whole, tenths)
        _keep_largest_road_piece(G)
        assert len(G) == 11 and (0.0, 0.0) in G

    def test_connected_graph_is_unchanged(self):
        G = roads([(0, 0), (10, 0), (20, 0)])
        _keep_largest_road_piece(G)
        assert len(G) == 3 and G.number_of_edges() == 2


class TestMetroMergeAttributes:
    """A road vertex at a metro location also carries the metro attributes."""

    def test_metro_highway_collision_sets_full_metro_attrs(self, monkeypatch):
        # Build a tiny highway graph with nodes at both metro representative points
        from netlab_topogen import _integrated_graph as ig
        from netlab_topogen._integrated_graph import _build_corridor_routes

        def fake_build_highway_graph(*_args, **_kwargs):
            G = nx.Graph()
            metro_a = (1000.0, 2000.0)
            metro_b = (3000.0, 4000.0)
            G.add_node(metro_a, node_type="highway")
            G.add_node(metro_b, node_type="highway")
            # Connect metros so corridor discovery works
            G.add_edge(
                metro_a,
                metro_b,
                length=10.0,
                road_weight=10_000_000,
                geometry=[metro_a, metro_b],
            )
            return G

        def fake_load_metro_clusters(*_args, **_kwargs):
            from netlab_topogen._metro_clusters import MetroCluster

            return [
                MetroCluster(
                    metro_id="001",
                    name="metro-a",
                    name_orig="Metro A",
                    land_area=123.0,
                    coordinates=(1000.0, 2000.0),
                    radius=25.0,
                ),
                MetroCluster(
                    metro_id="002",
                    name="metro-b",
                    name_orig="Metro B",
                    land_area=456.0,
                    coordinates=(3000.0, 4000.0),
                    radius=30.0,
                ),
            ]

        monkeypatch.setattr(ig, "build_highway_graph", fake_build_highway_graph)
        monkeypatch.setattr(ig, "load_metro_clusters", fake_load_metro_clusters)
        full_graph, _ = _build_corridor_routes(
            data_sources=DataSources(
                *map(Path, ("uac.zip", "roads.zip", "boundary.zip"))
            ),
            projection=ProjectionConfig(),
            clustering=ClusteringConfig(),
            highway_processing=HighwayProcessingConfig(),
            corridors=CorridorsConfig(k_nearest=1),
            validation=ValidationConfig(),
        )

        key_a = (1000.0, 2000.0)
        key_b = (3000.0, 4000.0)
        assert key_a in full_graph.nodes
        assert key_b in full_graph.nodes

        node_a = full_graph.nodes[key_a]
        node_b = full_graph.nodes[key_b]

        assert node_a.get("node_type") in {"metro", "metro+highway"}
        assert node_a["name"] == "metro-a"
        assert node_a["name_orig"] == "Metro A"
        assert node_a["metro_id"] == "001"
        assert node_a["x"] == 1000.0
        assert node_a["y"] == 2000.0
        assert node_a["land_area"] == 123.0

        assert node_b.get("node_type") in {"metro", "metro+highway"}
        assert node_b["name"] == "metro-b"
        assert node_b["name_orig"] == "Metro B"
        assert node_b["metro_id"] == "002"
        assert node_b["x"] == 3000.0
        assert node_b["y"] == 4000.0
        assert node_b["land_area"] == 456.0
