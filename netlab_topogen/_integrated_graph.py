"""Build metro-to-metro corridor graphs from urban areas and highways.

The graph contains highway segments, metro anchors and registered corridor paths.
"""

from __future__ import annotations

import logging
import re
from math import ceil
from typing import TYPE_CHECKING, cast

import numpy as np
from numpy.typing import NDArray

from netlab_topogen._corridors import add_corridors
from netlab_topogen._highway_graph import _check_degrees, build_highway_graph
from netlab_topogen._metro_clusters import MetroCluster, load_metro_clusters
from netlab_topogen._numeric import decimal

if TYPE_CHECKING:
    from fractions import Fraction

    import networkx as nx

    from netlab_topogen._config import (
        ClusteringConfig,
        CorridorsConfig,
        DataSources,
        HighwayProcessingConfig,
        ProjectionConfig,
        ValidationConfig,
    )

logger = logging.getLogger(__name__)


def _contract_degree2_chains(
    G: nx.Graph, protected_nodes: set[tuple[float, float]]
) -> nx.Graph:
    """Contract chains without erasing alternative routes or distorting cycles.

    Keep one interior vertex for parallel chains so routing remains a simple
    graph. Preserve rings and loops at junctions as their original segments.
    """
    from collections import defaultdict
    from hashlib import blake2b

    import networkx as nx

    terminals = {node for node in G if G.degree[node] != 2 or node in protected_nodes}
    chains = defaultdict(list)
    visited = set()
    for start in sorted(terminals):
        for neighbor in sorted(G[start]):
            if frozenset((start, neighbor)) in visited:
                continue
            path = [start, neighbor]
            visited.add(frozenset((start, neighbor)))
            while path[-1] not in terminals:
                previous, current = path[-2:]
                following = next(node for node in G[current] if node != previous)
                visited.add(frozenset((current, following)))
                path.append(following)
            chains[tuple(sorted((path[0], path[-1])))].append(path)

    result = nx.Graph()
    result.add_nodes_from(sorted(terminals))

    def add_path(path):
        canonical = min(path, list(reversed(path)))
        segment_id = blake2b(repr(canonical).encode(), digest_size=12).hexdigest()
        steps = [G[u][v] for u, v in zip(path, path[1:], strict=False)]
        parts = tuple(step["length"] for step in steps)
        result.add_edge(
            path[0],
            path[-1],
            length=sum(parts),
            length_parts=parts,
            vertices=tuple(path),
            road_weight=sum(step["road_weight"] for step in steps),
            segment_id=segment_id,
        )

    for (start, end), paths in sorted(chains.items()):
        for path in paths:
            if start == end:
                for u, v in zip(path, path[1:], strict=False):
                    add_path([u, v])
            elif len(paths) > 1 and len(path) > 2:
                add_path(path[:2])
                add_path(path[1:])
            else:
                add_path(path)
    # Unvisited edges belong to isolated rings; preserving them preserves both arcs.
    for u, v in sorted(G.edges()):
        if frozenset((u, v)) not in visited:
            add_path([u, v])
    if not result.edges:
        raise ValueError("Graph contraction produced empty result")
    logger.info("Contracted graph: %d nodes, %d edges", len(result), len(result.edges))
    return result


def _keep_largest_road_piece(G: nx.Graph) -> list[tuple[float, float]]:
    """Remove every connected piece of G except the one with the most road length.

    Returns the removed nodes.

    Each edge counts once, in whole millimeters, so the sums are exact and
    pieces whose edges add up to the same length tie. Among pieces of equal
    length, keep the one that contains the smallest node, comparing x and
    then y.
    """
    import networkx as nx

    pieces = list(nx.connected_components(G))
    piece_of = {node: index for index, piece in enumerate(pieces) for node in piece}
    road_mm = [0] * len(pieces)
    for u, _, road_weight in G.edges(data="road_weight"):
        road_mm[piece_of[u]] += road_weight
    kept = min(range(len(pieces)), key=lambda i: (-road_mm[i], min(pieces[i])))
    removed = [
        node for index, piece in enumerate(pieces) if index != kept for node in piece
    ]
    G.remove_nodes_from(removed)
    logger.info(
        "Kept the largest of %d road pieces: %.1f of %.1f km",
        len(pieces),
        road_mm[kept] / 1_000_000,
        sum(road_mm) / 1_000_000,
    )
    return removed


def _too_far(
    metros: list[tuple[MetroCluster, float]],
    limit: float | Fraction,
    unconnected: list[tuple[float, float]],
) -> str:
    """Name the cities beyond the limit with their distances, and the ways to go on."""
    from scipy.spatial import KDTree  # pyright: ignore[reportMissingTypeStubs]

    def km(distance: float) -> str:
        # Rounded up, so that the printed distance is enough as the new limit.
        return f"{ceil(distance * 100) / 100:.10g} km"

    other = KDTree(np.array(unconnected)) if unconnected else None
    cities = []
    for metro, distance in metros:
        text = km(distance)
        if other is not None:
            road = float(other.query(metro.coordinates)[0]) / 1000
            if road < distance:
                text += f"; a road {km(road)} away is not connected to it"
        cities.append(f"{metro.name_orig} ({text})")
    patterns = [
        "^" + re.sub(r"([\\.^$*+?{}\[\]|()])", r"\\\1", metro.name_orig) + "$"
        for metro, _ in metros
    ]
    # Single quotes keep a backslash as it is, in YAML and in this message.
    quoted = ", ".join("'" + pattern.replace("'", "''") + "'" for pattern in patterns)
    return (
        f"too far from the largest connected road network: {', '.join(cities)}. "
        f"validation.max_metro_highway_distance allows {float(limit):.10g} km. "
        f"Leave cities out with clustering.exclude_metro_clusters: [{quoted}], or "
        "choose the cities with clustering.override_metro_clusters. To keep a city, "
        "raise validation.max_metro_highway_distance (in the length unit of the "
        "model), which gives it a straight access fibre of that length, or read a "
        "road file that connects its roads"
    )


def anchor_metros(
    metros: list[MetroCluster],
    highway_graph: nx.Graph,
    validation_config: ValidationConfig,
    unconnected: list[tuple[float, float]],
) -> dict[str, tuple[float, float]]:
    """Find the nearest node of the kept road network for each metro cluster.

    Args:
        metros: List of metro clusters to anchor.
        highway_graph: Connected highway graph with (x, y) tuple node keys.
        validation_config: Validation configuration containing max distance.
        unconnected: Road nodes outside that network, to explain a refusal.

    Returns:
        Dict mapping metro_id to nearest highway node (x, y) tuple.

    Raises:
        ValueError: If a metro is farther than the allowed distance from the
            network, if road vertices tie, or if two metros share an anchor.
    """
    from scipy.spatial import KDTree  # pyright: ignore[reportMissingTypeStubs]

    highway_coords = np.array([list(node) for node in highway_graph.nodes()])
    highway_nodes = list(highway_graph.nodes())
    tree = KDTree(highway_coords)

    highway_x_range = (highway_coords[:, 0].min(), highway_coords[:, 0].max())
    highway_y_range = (highway_coords[:, 1].min(), highway_coords[:, 1].max())
    logger.info(
        f"Highway network spatial coverage: "
        f"X: [{highway_x_range[0]:.0f}, {highway_x_range[1]:.0f}], "
        f"Y: [{highway_y_range[0]:.0f}, {highway_y_range[1]:.0f}]"
    )

    anchors = {}
    metro_distances = []
    far = []
    tied = []
    limit = validation_config.max_metro_highway_distance

    for metro in metros:
        distances, indices = cast(
            "tuple[NDArray[np.float64], NDArray[np.intp]]",
            tree.query(metro.coordinates, k=2),
        )
        distance = float(distances[0])
        nearest_node = highway_nodes[indices[0]]
        distance_km = distance / 1000.0
        metro_distances.append((metro.name, distance_km))

        if decimal(distance_km) > decimal(limit):
            far.append((metro, distance_km))
            continue
        if distance == distances[1]:
            a, b = sorted((nearest_node, highway_nodes[indices[1]]))
            tied.append(
                f"Metro {metro.name} (ID {metro.metro_id}) has equally near "
                f"road vertices {a} and {b}"
            )
            continue

        anchors[metro.metro_id] = nearest_node

        logger.debug(
            f"Anchored metro {metro.name} ({metro.metro_id}) to highway node {nearest_node} "
            f"at {distance_km:.2f}km"
        )

    if far:
        raise ValueError(_too_far(far, limit, unconnected))
    if tied:
        raise ValueError("; ".join(tied))

    anchored: dict[tuple[float, float], MetroCluster] = {}
    for metro in sorted(metros, key=lambda metro: metro.metro_id):
        x, y = anchors[metro.metro_id]
        first = anchored.setdefault((x, y), metro)
        if first is not metro:
            raise ValueError(
                f"Metros {first.name} (ID {first.metro_id}) and {metro.name} "
                f"(ID {metro.metro_id}) have the same nearest road node "
                f"({x:.1f}, {y:.1f})"
            )

    sorted_distances = sorted(metro_distances, key=lambda x: x[1])
    avg_distance = sum(dist for _, dist in sorted_distances) / len(sorted_distances)
    max_distance = max(dist for _, dist in sorted_distances)

    logger.info(f"Successfully anchored {len(anchors)} metros to highway network")
    logger.info(
        f"Anchoring distances - Avg: {avg_distance:.1f}km, Max: {max_distance:.1f}km"
    )

    logger.debug("Metro-highway anchoring distances:")
    for name, dist in sorted_distances:
        logger.debug(f"  {name}: {dist:.1f}km")
    return anchors


def _build_corridor_routes(
    *,
    data_sources: DataSources,
    projection: ProjectionConfig,
    clustering: ClusteringConfig,
    highway_processing: HighwayProcessingConfig,
    corridors: CorridorsConfig,
    validation: ValidationConfig,
) -> tuple[nx.Graph, list[MetroCluster]]:
    """Build the highway graph with metro anchors and registered corridor paths."""
    from shapely.geometry import Point

    logger.info("Building integrated metro and highway graph")

    metros = load_metro_clusters(
        uac_path=data_sources.uac_polygons,
        target_crs=projection.target_crs,
        clustering_config=clustering,
        conus_boundary_path=data_sources.conus_boundary,
    )
    logger.info(f"Loaded {len(metros)} metro clusters")

    highway_graph = build_highway_graph(
        tiger_zip=data_sources.tiger_roads,
        target_crs=projection.target_crs,
        highway_config=highway_processing,
        validation_config=validation,
    )
    logger.info(
        f"Built highway graph: {len(highway_graph.nodes):,} nodes, {len(highway_graph.edges):,} edges"
    )

    unconnected = _keep_largest_road_piece(highway_graph)
    anchors = anchor_metros(metros, highway_graph, validation, unconnected)

    logger.info("Contracting highway graph")
    # Protect metro anchor nodes from being removed during contraction
    G = _contract_degree2_chains(highway_graph, protected_nodes=set(anchors.values()))
    del highway_graph

    logger.info("Building integrated graph")
    for metro in metros:
        key = metro.coordinates  # (x, y) tuple
        anchor = anchors[metro.metro_id]

        G.add_node(key)
        if key == anchor:
            continue
        dist_km = Point(key).distance(Point(anchor)) / 1000.0
        G.add_edge(
            key,
            anchor,
            edge_type="metro_anchor",
            length=dist_km,
            length_parts=(dist_km,),
        )

    logger.info(f"Added {len(metros)} metro nodes with anchor connections")

    logger.info("Discovering corridors")
    add_corridors(G, metros, anchors, corridors)
    _check_degrees(G, validation, "integrated graph")
    return G, metros
