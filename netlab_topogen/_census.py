"""Generate model geography from local Census archives."""

from __future__ import annotations

import json
from collections.abc import Mapping
from fractions import Fraction
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from netlab_model import Model, build_model, model_document

from ._geography import _units_per_kilometre
from ._numeric import decimal
from ._recipe import Step

if TYPE_CHECKING:
    import networkx as nx
    from jsonschema.protocols import Validator

    from ._corridors import CorridorPath, PathId
    from ._metro_clusters import MetroCluster

# A map of a country shows 500 m as less than a pixel.
_PLACE_TOLERANCE_M = 500
_ARCHIVE_NAMES = ("uac_polygons", "tiger_roads", "conus_boundary")


@lru_cache(maxsize=1)
def _settings_validator() -> Validator:
    from jsonschema import Draft7Validator
    from jsonschema.validators import extend

    schema = json.loads(
        files("netlab_topogen")
        .joinpath("schemas/geography_settings.json")
        .read_text("utf-8")
    )
    Draft7Validator.check_schema(schema)
    # Draft 7 also treats whole floats as integers. These settings are passed
    # unchanged to Python APIs that require integer values.
    recipe_validator = extend(
        Draft7Validator,
        type_checker=Draft7Validator.TYPE_CHECKER.redefine(
            "integer", lambda _checker, value: type(value) is int
        ),
    )
    return recipe_validator(schema)


def _length(edge: Mapping[str, Any]) -> Fraction:
    """The exact length of a road edge in kilometres."""
    parts = edge["length_parts"] if "length_parts" in edge else [edge["length"]]
    return sum((decimal(float(part)) for part in parts), Fraction())


def _physical(
    graph: nx.Graph,
    metros: list[MetroCluster],
    paths: Mapping[PathId, CorridorPath],
    projection: str,
    *,
    units_per_kilometre: int,
) -> dict[str, object]:
    from pyproj import Transformer

    from ._road_places import places_to_keep

    used_edges = {
        (min(u, v), max(u, v)) for path in paths.values() for u, v in path.edges
    }
    ends = {point for edge in used_edges for point in edge}
    centres = {metro.coordinates for metro in metros}
    junctions = sorted(ends - centres)
    points = [metro.coordinates for metro in metros] + junctions
    if not points:
        return {}
    geographic = Transformer.from_crs(projection, "EPSG:4326", always_xy=True)
    xs, ys = zip(*points, strict=True)
    lons, lats = geographic.transform(xs, ys, errcheck=True)
    coordinates = dict(zip(points, zip(lons, lats, strict=True), strict=True))
    # Five decimal places give a step of at most 1.12 m on either axis.
    written = {
        point: (lon, lat) if point in centres else (round(lon, 5), round(lat, 5))
        for point, (lon, lat) in coordinates.items()
    }
    lengths = {
        edge: float(_length(graph.edges[edge]) * units_per_kilometre)
        for edge in used_edges
    }
    located = places_to_keep(lengths, coordinates, written, centres, _PLACE_TOLERANCE_M)
    metro_names = {}
    places = {}
    circles = []
    physical: dict[str, object] = {}
    for metro in sorted(metros, key=lambda metro: metro.metro_id):
        if "$" in metro.name_orig:
            # The language has no literal form for a dollar sign in a value.
            raise ValueError(
                f"UACE20 {metro.metro_id}: the area name {metro.name_orig!r} has a "
                "dollar sign, which a model reads as a variable"
            )
        name = f"metro-{metro.name}-{metro.metro_id}"
        metro_names[metro.metro_id] = places[metro.coordinates] = name
        radius = decimal(float(metro.radius))
        radius_m = float(radius * 1000)
        circles.append((name, metro.coordinates, radius_m * radius_m))
        lon, lat = coordinates[metro.coordinates]
        physical[name] = {
            "attrs": {
                "kind": "metro",
                "name": metro.name_orig,
                "lat": lat,
                "lon": lon,
                "radius": float(radius * units_per_kilometre),
            }
        }
    names = {point: f"junction-{i}" for i, point in enumerate(junctions, start=1)}
    places.update(names)
    # Model reads runs of equal shape together, so the located places come first.
    for point in junctions:
        if point in located:
            lon, lat = written[point]
            physical[names[point]] = {"attrs": {"lat": lat, "lon": lon}}
    physical.update((names[point], {}) for point in junctions if point not in located)

    # A carrier lies in every metro whose circle holds either of its ends,
    # measured in the projected plane.
    within = {
        (x, y): {
            name
            for name, (cx, cy), squared_radius in circles
            if (x - cx) * (x - cx) + (y - cy) * (y - cy) <= squared_radius
        }
        for x, y in ends
    }
    carriers = {}
    for i, (u, v) in enumerate(sorted(used_edges), start=1):
        edge = graph[u][v]
        if edge.get("edge_type") == "metro_anchor":
            kind, name = "access", f"access-{i}"
        else:
            kind, name = "segment", f"segment-{edge['segment_id']}"
        attrs: dict[str, object] = {"kind": kind}
        if metros_around := sorted(within[u] | within[v]):
            attrs["metros"] = metros_around
        physical[name] = {
            "ends": [places[u], places[v]],
            "length": lengths[u, v],
            "attrs": attrs,
        }
        carriers[u, v] = carriers[v, u] = name

    for (a, b, i), path in sorted(paths.items()):
        physical[f"corridor-{a}-{b}-{i}"] = {
            "ends": [metro_names[a], metro_names[b]],
            "segments": [carriers[u, v] for u, v in path.edges],
        }
    return physical


def _generate_geography(
    model: Model,
    /,
    *,
    uac_polygons: bytes,
    tiger_roads: bytes,
    conus_boundary: bytes,
    settings: dict[str, dict[str, Any]] | None = None,
) -> Model:
    document = model_document(model)
    units_per_kilometre = _units_per_kilometre(model)
    try:
        from jsonschema import ValidationError

        from ._config import (
            ClusteringConfig,
            CorridorsConfig,
            DataSources,
            HighwayProcessingConfig,
            ProjectionConfig,
            ValidationConfig,
        )
        from ._integrated_graph import _build_corridor_routes, validate_integrated_graph

        options = {} if settings is None else settings
        try:
            _settings_validator().validate(options)
        except ValidationError as error:
            path = ".".join(str(key) for key in ("settings", *error.absolute_path))
            raise ValueError(f"{path}: {error.message}") from None
        options = {name: dict(section) for name, section in options.items()}
        for section, fields in (
            ("clustering", ("max_uac_radius",)),
            ("highway_processing", ("snap_precision",)),
            ("corridors", ("max_edge", "max_corridor_distance")),
            ("validation", ("max_metro_highway_distance",)),
        ):
            lengths = options.get(section, {})
            for name in lengths.keys() & set(fields):
                lengths[name] = decimal(lengths[name]) / units_per_kilometre

        projection = ProjectionConfig(**options.get("projection", {}))
        clustering = ClusteringConfig(**options.get("clustering", {}))
        highway = HighwayProcessingConfig(**options.get("highway_processing", {}))
        corridors = CorridorsConfig(**options.get("corridors", {}))
        validation = ValidationConfig(**options.get("validation", {}))
        try:
            snap = float(highway.snap_precision * 1000)
        except OverflowError:
            snap = float("inf")
        if not 0 < snap < float("inf"):
            raise ValueError(
                "settings.highway_processing.snap_precision is outside the projected range"
            )

        # The GIS readers consume ZIP paths. Stage only the exact bytes hashed by the runner.
        with TemporaryDirectory(prefix="topogen-census-") as directory:
            paths = {name: Path(directory) / f"{name}.zip" for name in _ARCHIVE_NAMES}
            for name, data in zip(
                _ARCHIVE_NAMES, (uac_polygons, tiger_roads, conus_boundary), strict=True
            ):
                paths[name].write_bytes(data)
            graph, metros = _build_corridor_routes(
                data_sources=DataSources(
                    paths["uac_polygons"], paths["tiger_roads"], paths["conus_boundary"]
                ),
                projection=projection,
                clustering=clustering,
                highway_processing=highway,
                corridors=corridors,
                validation=validation,
            )

        validate_integrated_graph(graph, validation)
        routes: dict[PathId, CorridorPath] = graph.graph["corridor_paths"]
        physical = _physical(
            graph,
            metros,
            routes,
            projection.target_crs,
            units_per_kilometre=units_per_kilometre,
        )
    except ModuleNotFoundError as error:
        if error.name not in {
            "geopandas",
            "jsonschema",
            "networkx",
            "pandas",
            "pyproj",
            "scipy",
            "shapely",
        }:
            raise
        raise ValueError(
            "Census generation requires the geography extra: install netlab-topogen[geography]"
        ) from None
    return build_model({**document, "physical": physical})


geography_from_census = Step(
    _generate_geography, writes=("physical",), files=_ARCHIVE_NAMES
)
