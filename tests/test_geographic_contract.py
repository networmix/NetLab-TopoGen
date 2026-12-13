"""Geographic paths retain identity, length and geometry."""

import networkx as nx
import pytest
from netlab_model import build_model

from netlab_topogen import run, site_links, sites
from netlab_topogen._census import _physical
from netlab_topogen._config import CorridorsConfig
from netlab_topogen._corridors import _nearest_pairs, add_corridors
from netlab_topogen._integrated_graph import _contract_degree2_chains
from netlab_topogen._metro_clusters import MetroCluster


def metro(identifier, x):
    return MetroCluster(identifier, identifier, identifier, 1.0, (x, 0.0), 0.0)


def add_edge(graph, a, b, length):
    graph.add_edge(
        a,
        b,
        length=length,
        road_weight=round(length * 1_000_000),
        geometry=[a, b],
        segment_id=str(graph.number_of_edges() + 1),
    )


def test_nearest_neighbor_union_does_not_depend_on_id_order():
    metros = [metro("a", 0), metro("b", 1000), metro("z", 4000)]
    road_mm = {("a", "b"): 1_000_000, ("a", "z"): 4_000_000, ("b", "z"): 3_000_000}
    # z proposes b although b proposes a.
    assert _nearest_pairs(metros, road_mm, CorridorsConfig(k_nearest=1)) == {
        ("a", "b"),
        ("b", "z"),
    }


@pytest.mark.parametrize(
    ("limit_km", "expected"),
    # 1.001 km is 1,001,000 mm, although 1.001 * 1,000,000 in floating point
    # is 1000999.9999999999.
    [(1.001, {("a", "b")}), (1.000999, set())],
)
def test_road_limit_is_inclusive_to_the_millimeter(limit_km, expected):
    metros = [metro("a", 0), metro("b", 1000)]
    limits = CorridorsConfig(max_corridor_distance=limit_km)
    assert _nearest_pairs(metros, {("a", "b"): 1_001_000}, limits) == expected


def test_contraction_preserves_parallel_routes():
    graph = nx.Graph()
    a, b = (0.0, 0.0), (4000.0, 0.0)
    for y, length in [(1000, 2), (2000, 3), (3000, 4)]:
        mid = (2000.0, float(y))
        add_edge(graph, a, mid, length / 2)
        add_edge(graph, mid, b, length / 2)
    actual = _contract_degree2_chains(graph, {a, b})
    paths = list(nx.shortest_simple_paths(actual, a, b, weight="length"))
    assert [
        sum(actual[u][v]["length"] for u, v in zip(p, p[1:], strict=False))
        for p in paths
    ] == [2, 3, 4]
    for u, v, data in actual.edges(data=True):
        assert {tuple(data["geometry"][0]), tuple(data["geometry"][-1])} == {u, v}


def test_parallel_corridors_survive_model_and_site_expansion():
    metros = [metro("a", 0), metro("b", 4000)]
    a, b = (m.coordinates for m in metros)
    graph = nx.Graph()
    for y, length in [(1000, 5), (2000, 6)]:
        mid = (2000.0, float(y))
        add_edge(graph, a, mid, length / 2)
        add_edge(graph, mid, b, length / 2)

    add_corridors(graph, metros, {"a": a, "b": b}, CorridorsConfig(k_paths=2))
    physical = _physical(
        graph, metros, graph.graph["corridor_paths"], "EPSG:5070", units_per_kilometre=1
    )
    model, _ = run(
        [
            {"sites": {"pops": 1, "dc_at": []}},
            {
                "site_links": {
                    "intra_metro": 1,
                    "dc_to_pop": 1,
                    "inter_metro_corridor": 1,
                }
            },
        ],
        steps={"sites": sites, "site_links": site_links},
        start=build_model({"physical": physical}),
    )
    carriers = model.links.effective("via").value.decode(range(len(model.links)))
    metrics = model.links.effective("metric").value.decode(range(len(model.links)))
    assert dict(zip(carriers, metrics, strict=True)) == {
        "corridor-a-b-0": 5,
        "corridor-a-b-1": 6,
    }
