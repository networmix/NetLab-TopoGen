"""Build a highway graph from TIGER/Line road vertices snapped to a grid.

Edges carry lengths in kilometers, and in whole millimeters for exact
comparison. The integrated graph pipeline then keeps the largest connected
piece and contracts chains.
"""

from __future__ import annotations

import logging
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    import geopandas as gpd
    import networkx as nx

    from netlab_topogen._config import HighwayProcessingConfig, ValidationConfig

logger = logging.getLogger(__name__)

# Primary and secondary roads. The national file of primary roads has no S1200.
_DEFAULT_CLASSES = ["S1100", "S1200"]


def _load_and_validate_tiger_data(tiger_zip: Path, target_crs: str) -> gpd.GeoDataFrame:
    """Read TIGER roads in WGS84 or NAD83 and project to ``target_crs``.

    Raise OSError for unreadable files and ValueError for empty data, missing
    or unsupported CRS, or a failed projection.
    """
    import geopandas as gpd

    logger.info(f"Loading TIGER data from {tiger_zip}")

    try:
        gdf = gpd.read_file(f"zip://{tiger_zip}", columns=["MTFCC", "geometry"])
    except (OSError, RuntimeError, ValueError) as e:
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
    except (OSError, RuntimeError, ValueError) as e:
        raise ValueError(f"Cannot reproject to {target_crs}: {e}") from e

    logger.info(f"Loaded {len(gdf):,} road segments in {target_crs}")
    return gdf


def _filter_highway_classes(
    gdf: gpd.GeoDataFrame, written_classes: list[str] | None
) -> gpd.GeoDataFrame:
    """Keep the written MTFCC classes, or primary and secondary roads.

    Raise ValueError if a written class has no road or if no rows remain.
    """
    import geopandas as gpd

    highway_classes = _DEFAULT_CLASSES if written_classes is None else written_classes
    present = set(gdf["MTFCC"].dropna())
    if written_classes and (
        unmatched := [name for name in written_classes if name not in present]
    ):
        # A foreign archive can hold numbers here.
        names = ", ".join(sorted(map(str, present)))
        has = f"has the classes {names}" if present else "states no class"
        raise ValueError(
            "settings.highway_processing.highway_classes: "
            f"{', '.join(map(repr, unmatched))} "
            f"{'matches' if len(unmatched) == 1 else 'match'} no road in the "
            f"archive, which {has}"
        )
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
                length = length_m / 1000
                if not 0 < length < inf:
                    raise ValueError(f"Edge {p}-{q} has invalid length: {length}")
                yield p, q, length, round(length_m * 1000)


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


def _check_degrees(graph: nx.Graph, config: ValidationConfig, stage: str) -> None:
    """Report unusually large degrees in the graph at this stage."""
    degrees = [degree for _, degree in graph.degree]
    largest = max(degrees)
    if largest > config.max_degree_threshold:
        raise ValueError(
            f"{stage}: maximum node degree {largest} exceeds threshold {config.max_degree_threshold}"
        )
    if high := sum(degree > config.high_degree_warning for degree in degrees):
        logger.warning(
            "%s: %d nodes with degree > %d", stage, high, config.high_degree_warning
        )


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

    _check_degrees(G, validation_config, "highway graph")

    logger.info(f"Final highway graph: {len(G.nodes):,} nodes, {len(G.edges):,} edges")

    return G
