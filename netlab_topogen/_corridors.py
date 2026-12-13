"""Choose metro pairs and discover highway paths between them."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from math import inf
from typing import TYPE_CHECKING

import numpy as np

from ._numeric import decimal

if TYPE_CHECKING:
    import networkx as nx

    from netlab_topogen._config import CorridorsConfig
    from netlab_topogen._metro_clusters import MetroCluster

logger = logging.getLogger(__name__)


PathId = tuple[str, str, int]


@dataclass(frozen=True, slots=True)
class CorridorPath:
    """Concrete corridor path details connecting two metros.

    Attributes:
        edges: Ordered endpoint pairs along the path.
        segment_ids: Ordered contracted highway segment IDs (excludes anchor edges).
        length: Total length of path in kilometers.
        geometry: Ordered polyline coordinates (concatenated edge geometries).
    """

    edges: list[tuple[tuple[float, float], tuple[float, float]]]
    segment_ids: list[str]
    length: float
    geometry: list[tuple[float, float]]


def _road_distances(
    graph: nx.Graph, anchors: dict[str, tuple[float, float]]
) -> dict[tuple[str, str], int]:
    """Return the shortest road length between the anchors of each metro pair.

    Lengths are whole millimeters and their sums are exact, so routes of equal
    length compare equal. A pair is keyed by its two metro IDs in order.
    Access edges carry no road length and are not followed.
    """
    import networkx as nx

    def road_length(_u, _v, edge):
        return edge["road_weight"] if "road_weight" in edge else None

    ids = sorted(anchors)
    road_mm = {}
    for index, a in enumerate(ids[:-1]):
        reach = nx.single_source_dijkstra_path_length(
            graph, anchors[a], weight=road_length
        )
        for b in ids[index + 1 :]:
            road_mm[a, b] = reach[anchors[b]]
    return road_mm


def _nearest_pairs(
    metros: list[MetroCluster],
    road_mm: dict[tuple[str, str], int],
    corridors_config: CorridorsConfig,
) -> set[tuple[str, str]]:
    """Return the union of each metro's k nearest metros within both limits.

    Distances use projected meters; equal-distance neighbors are ordered by
    coordinates and ID. The road limit is rounded to whole millimeters and is
    inclusive.
    """
    from scipy.spatial import KDTree  # pyright: ignore[reportMissingTypeStubs]

    coords = np.array([m.coordinates for m in metros])
    tree = KDTree(coords)
    pairs = set()
    road_limit_km = corridors_config.max_corridor_distance
    road_limit_mm = (
        inf if road_limit_km == inf else round(decimal(road_limit_km) * 1_000_000)
    )
    straight_limit = corridors_config.max_edge
    if straight_limit != inf:
        straight_limit = decimal(straight_limit)
    k = min(corridors_config.k_nearest, len(metros) - 1)
    for index, metro in enumerate(metros):
        distances, _ = tree.query(coords[index], k=k + 1)
        candidates = tree.query_ball_point(
            coords[index], np.nextafter(distances[-1], np.inf)
        )
        candidates = sorted(
            (j for j in candidates if j != index),
            key=lambda j: (
                float(np.linalg.norm(coords[index] - coords[j])),
                metros[j].coordinates,
                metros[j].metro_id,
            ),
        )
        for neighbor in candidates[:k]:
            a, b = sorted((metro.metro_id, metros[neighbor].metro_id))
            if (
                decimal(float(np.linalg.norm(coords[index] - coords[neighbor]) / 1000))
                <= straight_limit
                and road_mm[a, b] <= road_limit_mm
            ):
                pairs.add((a, b))
    return pairs


def _choose_pairs(
    metros: list[MetroCluster],
    road_mm: dict[tuple[str, str], int],
    corridors_config: CorridorsConfig,
) -> list[tuple[str, str]]:
    """Choose the metro pairs that get corridors.

    Start from each metro's nearest metros. Then scan all pairs in order of
    road distance, ties by metro IDs, and add each pair whose metros are not
    connected or are separated by a cut corridor: a chosen pair that is the
    only link between two sides. With three or more metros the scan leaves no
    cut corridor.

    The scan gives the same pairs as first connecting the parts by shortest
    road distance and then bypassing each cut corridor in a second scan. A
    pair that connects two parts closes no cycle, so adding it does not
    change which metros within a part are separated by a cut corridor.
    """
    import networkx as nx

    chosen = nx.Graph()
    chosen.add_nodes_from(metro.metro_id for metro in metros)
    chosen.add_edges_from(_nearest_pairs(metros, road_mm, corridors_config))
    nearest = chosen.number_of_edges()

    def parts() -> dict[str, int]:
        """Number the groups of metros that no cut corridor or gap separates."""
        return {
            metro: index
            for index, part in enumerate(nx.k_edge_components(chosen, 2))
            for metro in part
        }

    part_of = parts()
    for a, b in sorted(road_mm, key=lambda pair: (road_mm[pair], pair)):
        if part_of[a] != part_of[b]:
            chosen.add_edge(a, b)
            part_of = parts()
    logger.info(
        "Chose %d nearest pairs and %d more in order of road distance",
        nearest,
        chosen.number_of_edges() - nearest,
    )
    return sorted(tuple(sorted(pair)) for pair in chosen.edges)


def add_corridors(
    graph: nx.Graph,
    metros: list[MetroCluster],
    anchors: dict[str, tuple[float, float]],
    corridors_config: CorridorsConfig,
) -> None:
    """Register shortest simple paths for the chosen metro pairs.

    The graph must be connected. Path geometry must match its road edge
    endpoints.
    """
    from itertools import islice

    import networkx as nx

    if len(metros) < 2:
        raise ValueError("At least two metros are required for corridor discovery")
    by_id = {m.metro_id: m for m in metros}
    pairs = _choose_pairs(metros, _road_distances(graph, anchors), corridors_config)

    registry: dict[PathId, CorridorPath] = {}
    graph.graph["corridor_paths"] = registry
    for a, b in pairs:
        paths = nx.shortest_simple_paths(
            graph, by_id[a].coordinates, by_id[b].coordinates, weight="length"
        )
        for path_index, nodes in enumerate(islice(paths, corridors_config.k_paths)):
            edges = list(zip(nodes, nodes[1:], strict=False))
            length = sum(float(graph[u][v]["length"]) for u, v in edges)
            geometry = []
            segments = []
            for u, v in edges:
                data = graph[u][v]
                points = [tuple(point) for point in data["geometry"]]
                if points[0] == v and points[-1] == u:
                    points.reverse()
                if points[0] != u or points[-1] != v:
                    raise ValueError(f"Road geometry does not match endpoints {u}, {v}")
                geometry.extend(points if not geometry else points[1:])
                if "segment_id" in data:
                    segments.append(data["segment_id"])
            registry[a, b, path_index] = CorridorPath(edges, segments, length, geometry)
    logger.info("Discovered %d paths for %d metro pairs", len(registry), len(pairs))
