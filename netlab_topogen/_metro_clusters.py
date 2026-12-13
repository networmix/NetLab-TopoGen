"""Select Census urban areas and represent them as points with circular radii.

Selection uses land area and explicit overrides. Points come from polygon
interiors; radii come from land area and are capped by config.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np

from netlab_topogen._naming import metro_slug

if TYPE_CHECKING:
    from shapely import Geometry

    from netlab_topogen._config import ClusteringConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MetroCluster:
    """Urban area with projected coordinates in metres, area in km² and radius in km."""

    metro_id: str
    name: str
    name_orig: str
    land_area: float
    coordinates: tuple[float, float]
    radius: float


def load_metro_clusters(
    uac_path: Path,
    target_crs: str,
    clustering_config: ClusteringConfig,
    conus_boundary_path: Path | None = None,
) -> list[MetroCluster]:
    """Select metropolitan clusters from Census urban-area polygons.

    Args:
        uac_path: Path to Census 2020 Urban Areas ZIP file.
        target_crs: Target coordinate reference system.
        clustering_config: Configuration for clustering parameters.
        conus_boundary_path: Path to CONUS boundary file for territory filtering.

    Returns:
        List of MetroCluster objects with standardized point-radius representation.

    Raises:
        FileNotFoundError: If UAC file not found.
        ValueError: If insufficient urban areas found.
    """
    import geopandas as gpd
    import pandas as pd

    k = clustering_config.metro_clusters
    logger.info(f"Loading metro clusters from: {uac_path}")
    logger.info(
        f"Target: {k} metro clusters (max radius: {clustering_config.max_uac_radius}km)"
    )

    if not uac_path.exists():
        raise FileNotFoundError(f"UAC file not found: {uac_path}")

    try:
        gdf_raw = gpd.read_file(f"zip://{uac_path}")
    except (OSError, RuntimeError, ValueError) as error:
        raise OSError(
            "Cannot read urban-area ZIP file (uac_polygons): not a readable ZIP archive of a vector layer"
        ) from error
    logger.info(f"Loaded {len(gdf_raw):,} urban areas from UAC20 data")
    logger.info(f"UAC source CRS: {gdf_raw.crs}")

    if gdf_raw.crs is None:
        raise ValueError("UAC data has no CRS information")

    # Exclude non-contiguous states and territories before projection.
    if conus_boundary_path is not None:
        from netlab_topogen._geo_utils import create_conus_mask

        logger.info("Filtering urban areas to continental US (before reprojection)")
        conus_mask = create_conus_mask(conus_boundary_path, str(gdf_raw.crs))
        mask_geometry = cast("Geometry", conus_mask.geometry.iloc[0])
        gdf_filtered = gdf_raw[gdf_raw.geometry.intersects(mask_geometry)]
        excluded_count = len(gdf_raw) - len(gdf_filtered)

        if excluded_count > 0:
            logger.info(f"Excluded {excluded_count:,} areas outside continental US")

        gdf_raw = gdf_filtered

    gdf = gdf_raw.to_crs(target_crs)
    logger.info(f"Reprojected UAC data from {gdf_raw.crs} to {target_crs}")

    if len(gdf) > 0:
        bounds = gdf.total_bounds  # [minx, miny, maxx, maxy]
        logger.info(
            f"Coordinate bounds after reprojection: X: [{bounds[0]:.0f}, {bounds[2]:.0f}], Y: [{bounds[1]:.0f}, {bounds[3]:.0f}]"
        )

    if len(gdf) < k:
        conus_note = " after CONUS filtering" if conus_boundary_path else ""
        raise ValueError(
            f"Only {len(gdf)} urban areas available{conus_note}, but {k} requested"
        )

    required_cols = {"UACE20", "NAME20", "ALAND20"}
    if missing := required_cols - set(gdf.columns):
        raise ValueError(f"Missing required columns in UAC data: {sorted(missing)}")
    gdf = gdf.reset_index(drop=True)
    gdf["ALAND20"] = pd.to_numeric(gdf["ALAND20"], errors="raise")
    if not np.isfinite(gdf["ALAND20"]).all() or (gdf["ALAND20"] < 0).any():
        raise ValueError("UAC land areas must be finite and non-negative")
    selected = []
    for pattern in clustering_config.override_metro_clusters:
        matches = gdf[gdf["NAME20"].str.contains(pattern, case=False, na=False)]
        if matches.empty:
            raise ValueError(f"Override metro pattern '{pattern}' matched no metros")
        index = matches["ALAND20"].idxmax()
        if index in selected:
            raise ValueError(f"Duplicate metro override selection for '{pattern}'")
        selected.append(index)
    if len(selected) > k:
        raise ValueError(
            f"Metro overrides select {len(selected)} areas, but only {k} requested"
        )
    remainder = gdf.drop(selected).nlargest(k - len(selected), "ALAND20")
    top_areas = gdf.loc[selected + remainder.index.tolist()].reset_index(drop=True)
    logger.info("Selected %d metros (%d overrides)", len(top_areas), len(selected))

    # Calculate representative points (safer than centroids for concave polygons)
    points = top_areas.geometry.representative_point()
    coordinates = np.column_stack([points.x, points.y])
    if not np.isfinite(coordinates).all():
        raise ValueError("Metro coordinates must be finite")
    logger.info(f"Calculated representative points for {len(coordinates)} urban areas")

    # Calculate equivalent circular radius from land area
    land_areas_km2 = top_areas["ALAND20"] / 1_000_000  # Convert m² to km²
    radii_km = np.clip(
        np.sqrt(land_areas_km2 / math.pi),
        a_min=None,
        a_max=float(clustering_config.max_uac_radius),
    )

    logger.info(
        f"Metro radii: avg {radii_km.mean():.1f}km, range {radii_km.min():.1f}-{radii_km.max():.1f}km "
        f"(capped at {clustering_config.max_uac_radius}km)"
    )
    logger.debug("Using equivalent circular radius: r = sqrt(area/π)")

    # Create MetroCluster objects with UACE20 codes as stable IDs
    metro_clusters = []
    precision = clustering_config.coordinate_precision
    for i, (x, y) in enumerate(coordinates):
        try:
            uace_code = top_areas["UACE20"].iloc[i]

            if pd.isna(uace_code) or not str(uace_code).strip():
                raise ValueError(f"Invalid UACE20 code at index {i}: {uace_code}")

            original_name = top_areas["NAME20"].iloc[i]
            cluster = MetroCluster(
                metro_id=str(uace_code).strip(),
                name=metro_slug(original_name),
                name_orig=original_name,
                land_area=round(
                    float(land_areas_km2.iloc[i]), clustering_config.area_precision
                ),
                coordinates=(round(float(x), precision), round(float(y), precision)),
                radius=round(float(radii_km[i]), clustering_config.area_precision),
            )
            metro_clusters.append(cluster)

        except (KeyError, IndexError, ValueError) as e:
            raise ValueError(
                f"Failed to create metro cluster at index {i}: {e}. "
                f"This may indicate a data indexing issue. "
                f"Expected {len(coordinates)} items but failed accessing index {i}."
            ) from e

    logger.info(f"Created {len(metro_clusters)} metro cluster objects")

    metro_ids = [cluster.metro_id for cluster in metro_clusters]
    if len(metro_ids) != len(set(metro_ids)):
        duplicates = [id for id in metro_ids if metro_ids.count(id) > 1]
        duplicate_info = []
        for cluster in metro_clusters:
            if cluster.metro_id in duplicates:
                duplicate_info.append(f"{cluster.name} ({cluster.metro_id})")
        raise ValueError(f"Duplicate metro IDs found: {', '.join(duplicate_info)}")

    return metro_clusters
