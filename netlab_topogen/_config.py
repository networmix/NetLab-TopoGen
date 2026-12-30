"""Internal GIS settings in kilometres and projected coordinates in metres."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
from math import inf
from pathlib import Path


@dataclass(slots=True)
class DataSources:
    """Paths to Census urban areas, TIGER/Line roads, and state boundaries."""

    uac_polygons: Path
    tiger_roads: Path
    conus_boundary: Path

    def __post_init__(self) -> None:
        """Convert string paths to Path objects."""
        self.uac_polygons = Path(self.uac_polygons)
        self.tiger_roads = Path(self.tiger_roads)
        self.conus_boundary = Path(self.conus_boundary)


@lru_cache(maxsize=16)
def _validate_projection(target_crs: str) -> None:
    from pyproj import CRS

    crs = CRS.from_user_input(target_crs)
    if (
        not crs.is_projected
        or len(crs.axis_info) != 2
        or any(axis.unit_conversion_factor != 1.0 for axis in crs.axis_info)
    ):
        raise ValueError(
            "projection.target_crs must be a projected CRS with metre units"
        )


@dataclass(slots=True)
class ProjectionConfig:
    """Target coordinate reference system for spatial operations."""

    target_crs: str = "EPSG:5070"

    def __post_init__(self) -> None:
        _validate_projection(self.target_crs)


@dataclass(slots=True)
class HighwayProcessingConfig:
    """Road class selection and coordinate snapping settings."""

    snap_precision: float | Fraction = 0.01
    # TIGER classes to keep. Every written class must have a road. None keeps
    # primary and secondary roads, as far as the archive has them.
    highway_classes: list[str] | None = None


@dataclass(slots=True)
class CorridorsConfig:
    """Metro pair selection and path discovery settings."""

    k_paths: int = 1  # Maximum number of shortest simple paths per chosen metro pair
    k_nearest: int = 3  # Number of nearest neighbors each metro proposes as pairs
    # Both limits only drop pairs proposed as nearest neighbors. Pairs added to
    # connect the metros or to bypass a cut corridor ignore them.
    # Straight-line distance (km) between representative points in target CRS.
    max_edge: float | Fraction = inf
    # Shortest road distance (km) between the two metros' anchors, compared
    # in whole millimeters.
    max_corridor_distance: float | Fraction = inf
    # Longest segment (km) made by joining road edges. None joins nothing.
    max_joined_length: Fraction | None = None


@dataclass(slots=True)
class ValidationConfig:
    """Distance and degree thresholds for graph validation."""

    max_metro_highway_distance: float | Fraction = 10.0
    max_degree_threshold: int = 1000
    high_degree_warning: int = 20


@dataclass(slots=True)
class ClusteringConfig:
    """Urban-area selection, radius limits, and precision."""

    metro_clusters: int = 30  # Target number of metro clusters
    max_uac_radius: float | Fraction = 100.0  # Maximum radius for UAC urban areas
    override_metro_clusters: list[str] = field(
        default_factory=list
    )  # Metro names/patterns to force include regardless of size ranking
    # Patterns of names that take no place. The next largest areas move up.
    exclude_metro_clusters: list[str] = field(default_factory=list)
    coordinate_precision: int = 1  # Decimal places for coordinate rounding
    area_precision: int = 2  # Decimal places for area/radius rounding

    def __post_init__(self) -> None:
        for name in ("override_metro_clusters", "exclude_metro_clusters"):
            for pattern in getattr(self, name):
                try:
                    re.compile(pattern)
                except re.error as error:
                    raise ValueError(
                        f"settings.clustering.{name}: {pattern!r} is not a regular "
                        f"expression: {error}"
                    ) from None
