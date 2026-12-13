"""Build a highway graph from TIGER/Line road vertices snapped to a grid.

Edges carry lengths in kilometers, and in whole millimeters for exact
comparison. The integrated graph pipeline then keeps the largest connected
piece and contracts chains.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    import geopandas as gpd
    import networkx as nx

    from netlab_topogen._config import HighwayProcessingConfig, ValidationConfig

logger = logging.getLogger(__name__)


def _load_and_validate_tiger_data(tiger_zip: Path, target_crs: str) -> gpd.GeoDataFrame:
    """Read TIGER roads in WGS84 or NAD83 and project to ``target_crs``.

    Raise OSError for unreadable files and ValueError for empty data, missing
    or unsupported CRS, or a failed projection.
    """
    import geopandas as gpd

    logger.info(f"Loading TIGER data from {tiger_zip}")

    try:
        gdf = gpd.read_file(f"zip://{tiger_zip}", columns=["MTFCC", "geometry"])
    except Exception as e:
        raise OSError(
            "Cannot read TIGER ZIP file (tiger_roads): not a readable ZIP archive of a vector layer"
        ) from e

    if gdf.empty:
        raise ValueError("TIGER data is empty")

    # Validate CRS - accept both WGS84 (4326) and NAD83 (4269) for CONUS data
    if gdf.crs is None:
        raise ValueError("TIGER data has no CRS information")

    epsg_code = gdf.crs.to_epsg()
    if epsg_code not in (4326, 4269):
        raise ValueError(
            f"Expected EPSG:4326 (WGS84) or EPSG:4269 (NAD83), got {gdf.crs}"
        )

    logger.info(f"Source CRS: {gdf.crs} (EPSG:{epsg_code})")

    try:
        gdf = gdf.to_crs(target_crs)
    except Exception as e:
        raise ValueError(f"Cannot reproject to {target_crs}: {e}") from e

    logger.info(f"Loaded {len(gdf):,} road segments in {target_crs}")
    return gdf


def _filter_highway_classes(
    gdf: gpd.GeoDataFrame, highway_classes: list[str]
) -> gpd.GeoDataFrame:
    """Keep the configured MTFCC classes; raise ValueError if no rows remain."""
    import geopandas as gpd

    original_count = len(gdf)
    logger.info(
        f"Filtering to backbone highway classes: {highway_classes} (from {original_count:,} total segments)"
    )

    available_codes = gdf["MTFCC"].value_counts()
    logger.info(f"Available MTFCC codes in data: {dict(available_codes.head(10))}")

    mask = gdf.MTFCC.isin(highway_classes)
    filtered_gdf = gdf[mask].copy()
    assert isinstance(filtered_gdf, gpd.GeoDataFrame)
    gdf = filtered_gdf

    if gdf.empty:
        raise ValueError(
            f"No backbone highway segments found for classes: {highway_classes}"
        )

    filtered_count = len(gdf)
    excluded_count = original_count - filtered_count
    logger.info(
        f"Retained {filtered_count:,} backbone highway segments (excluded {excluded_count:,})"
    )
    return gdf


def _fix_geometries(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Drop empty or invalid geometries and split multipart geometries into rows.

    Raise ValueError if no valid geometries remain.
    """
    import geopandas as gpd

    initial_count = len(gdf)
    logger.info("Fixing geometries")

    mask = ~gdf.geometry.is_empty & gdf.geometry.is_valid
    filtered_gdf = gdf[mask].copy()
    assert isinstance(filtered_gdf, gpd.GeoDataFrame)
    gdf = filtered_gdf

    if gdf.empty:
        raise ValueError("No valid geometries remain after geometry filter")

    excluded_count = initial_count - len(gdf)
    exploded = gdf.explode(index_parts=False, ignore_index=True)
    assert isinstance(exploded, gpd.GeoDataFrame)
    gdf = exploded

    logger.info(
        "Geometry cleanup: %d input rows, %d empty/invalid rows removed, %d segments after splitting",
        initial_count,
        excluded_count,
        len(gdf),
    )
    return gdf


def _iter_snapped_edges(lines: list, snap_m: float):
    """Yield snapped segment endpoints and lengths in kilometers and millimeters.

    Input coordinates must be in meters. Vertices on the same grid point merge;
    intersections without a shared snapped vertex are not added. The length in
    millimeters is rounded to a whole number here, once, so that its sums are
    exact.
    """
    for geom in lines:
        if geom is None or geom.is_empty:
            continue

        coords = np.array(geom.coords)
        xs = np.round(coords[:, 0] / snap_m) * snap_m
        ys = np.round(coords[:, 1] / snap_m) * snap_m

        for i in range(len(xs) - 1):
            p = (xs[i], ys[i])
            q = (xs[i + 1], ys[i + 1])

            if p != q:
                length_m = np.hypot(p[0] - q[0], p[1] - q[1])
                yield p, q, length_m / 1000, round(length_m * 1000)


def _build_intersection_graph(lines: list, snap_precision: float) -> nx.Graph:
    """Build a graph keyed by snapped coordinate pairs, merging duplicate segments.

    Raise ValueError if no edges can be created.
    """
    import networkx as nx

    logger.info(
        f"Building intersection graph with grid-snap approach (snap precision: {snap_precision}m)"
    )

    G = nx.Graph()

    for p, q, length, road_weight in _iter_snapped_edges(lines, snap_precision):
        # Snapped endpoints determine length, so repeated segments have equal lengths.
        G.add_edge(p, q, length=length, road_weight=road_weight)

    if len(G.edges) == 0:
        raise ValueError("No valid edges created from geometries")

    logger.info(f"Built graph: {len(G.nodes):,} nodes, {len(G.edges):,} edges")
    return G


def _validate_final_graph(G: nx.Graph, validation_config: ValidationConfig) -> None:
    """Reject empty graphs, invalid edge lengths, and degrees above the threshold."""
    logger.info("Validating uncontracted highway graph")

    if len(G.nodes) == 0:
        raise ValueError("Highway graph has no nodes")

    if len(G.edges) == 0:
        raise ValueError("Highway graph has no edges")

    for u, v, data in G.edges(data=True):
        if "length" not in data:
            raise ValueError(f"Edge {u}-{v} missing length attribute")

        length = data["length"]
        if (
            not isinstance(length, (int, float))
            or length <= 0
            or not np.isfinite(length)
        ):
            raise ValueError(f"Edge {u}-{v} has invalid length: {length}")

    # Check for excessive node degrees (indicates snapping bugs)
    degrees = [G.degree[node] for node in G]
    max_degree = max(degrees) if degrees else 0
    if max_degree > validation_config.max_degree_threshold:
        raise ValueError(
            f"Node with degree {max_degree} found - indicates accidental mass snapping bug"
        )

    high_degree_nodes = [
        node for node in G if G.degree[node] > validation_config.high_degree_warning
    ]
    if high_degree_nodes:
        logger.warning(
            f"Found {len(high_degree_nodes)} nodes with degree > {validation_config.high_degree_warning}"
        )

    logger.info(f"Graph validation passed - max degree: {max_degree}")


def build_highway_graph(
    tiger_zip: Path,
    target_crs: str,
    highway_config: HighwayProcessingConfig,
    validation_config: ValidationConfig,
) -> nx.Graph:
    """Build an uncontracted graph from TIGER/Line road vertices.

    Filter by configured highway classes, drop invalid geometries, and snap
    vertices to the configured grid. Edge lengths are computed from snapped
    coordinates in meters and stored in kilometers and in whole millimeters.
    The graph may be disconnected.

    Raises ValueError for invalid data and OSError for unreadable files.
    """
    logger.info(f"Building highway graph from {tiger_zip}")

    gdf = _load_and_validate_tiger_data(tiger_zip, target_crs)

    gdf = _filter_highway_classes(gdf, highway_config.highway_classes)

    gdf = _fix_geometries(gdf)

    G = _build_intersection_graph(
        gdf.geometry.tolist(), float(highway_config.snap_precision * 1000)
    )

    _validate_final_graph(G, validation_config)

    logger.info(f"Final highway graph: {len(G.nodes):,} nodes, {len(G.edges):,} edges")

    return G
