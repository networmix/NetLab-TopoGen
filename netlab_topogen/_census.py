"""Generate model geography from local Census archives."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Mapping
from fractions import Fraction
from functools import lru_cache
from hashlib import blake2b
from importlib.resources import files
from itertools import accumulate, pairwise
from math import sqrt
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

# A map of a country shows 500 m as less than a pixel. Segments join only where a map
# can do without the junction between them.
_PLACE_TOLERANCE_M = 500
# The credit that the Census Bureau asks for. A map states it once for each city.
_DATA_SOURCE = "U.S. Census Bureau, TIGER/Line"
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


_Point = tuple[float, float]
_Edge = tuple[_Point, _Point]
_Circle = tuple[str, _Point, float]
_Piece = tuple[_Point, Fraction, list[str]]


def _pieces(
    u: _Point, v: _Point, edge: Mapping[str, Any], circles: list[_Circle]
) -> list[_Piece]:
    """Cut the original polyline where its set of containing circles changes."""
    points = edge.get("vertices", (u, v))
    lengths = edge["length_parts"]
    if points[0] != u:
        points, lengths = points[::-1], lengths[::-1]
    result: list[_Piece] = []
    for ((x, y), (xx, yy)), part in zip(pairwise(points), lengths, strict=True):
        dx, dy = xx - x, yy - y
        squared = dx * dx + dy * dy
        cuts = {0.0, 1.0}
        intervals = []
        for name, (cx, cy), radius in circles:
            if (
                max(x, xx) <= cx - radius
                or min(x, xx) >= cx + radius
                or max(y, yy) <= cy - radius
                or min(y, yy) >= cy + radius
            ):
                continue
            # Intersect the line with the disk, then clip to this straight step.
            a, b = cx - x, cy - y
            delta = radius * radius * squared - (a * dy - b * dx) ** 2
            if delta <= 0:
                continue
            dot = a * dx + b * dy
            left = max(0.0, float((dot - sqrt(delta)) / squared))
            right = min(1.0, float((dot + sqrt(delta)) / squared))
            if left < right:
                cuts.update((left, right))
                intervals.append((name, left, right))
        length = decimal(float(part))
        previous = Fraction()
        for start, end in pairwise(sorted(cuts)):
            inside = [name for name, lo, hi in intervals if lo <= start and end <= hi]
            point = (xx, yy) if end == 1 else (x + end * dx, y + end * dy)
            # Round the position once, never the two adjacent lengths independently.
            position = (
                length if end == 1 else min(length, round(length * decimal(end), 12))
            )
            if position == previous:
                continue
            size = position - previous
            previous = position
            if result and result[-1][2] == inside:
                size += result.pop()[1]
            result.append((point, size, inside))
    return result


def _joined(
    used: Iterable[_Edge],
    roads: Mapping[_Edge, tuple[Fraction, list[str]]],
    located: Collection[_Point],
    limit: Fraction,
    corners: Callable[[list[_Point], list[float]], set[int]],
) -> list[list[_Edge]]:
    """Find the runs of two or more road edges that become one segment.

    `roads` gives the length and the metros of each edge that may be joined.
    Edges join at a point that is not in `located`. Such a point is no fork and no
    centre, so every corridor that takes one of its two edges takes the other.
    A run is as long as `limit` allows and lists its edges in travel order. It ends
    also at its `corners`, because its own ends decide where a map draws it.
    """
    neighbours: dict[_Point, list[_Edge]] = {}
    for edge in used:
        for point in edge:
            neighbours.setdefault(point, []).append(edge)
    joints = {
        point
        for point, edges in neighbours.items()
        if point not in located
        and all(edge in roads for edge in edges)
        and roads[edges[0]][1] == roads[edges[1]][1]
    }
    runs: list[list[_Edge]] = []
    walked: set[_Edge] = set()
    for edge in sorted(roads):
        for start in edge:
            if edge in walked or start in joints:
                continue
            step, point, total = edge, start, Fraction()
            runs.append([])
            while True:
                walked.add(step)
                length = roads[step][0]
                if runs[-1] and total + length > limit:
                    runs.append([])
                    total = Fraction()
                total += length
                end = step[1] if step[0] == point else step[0]
                runs[-1].append((point, end))
                if end not in joints:
                    break
                first, second = neighbours[end]
                step, point = (second if first == step else first), end
    parts = []
    for run in runs:
        points = [run[0][0], *(end for _, end in run)]
        lengths = (float(roads[min(edge), max(edge)][0]) for edge in run)
        cuts = sorted(corners(points, [0.0, *accumulate(lengths)]))
        parts += [run[i:j] for i, j in pairwise([0, *cuts, len(run)])]
    return [part for part in parts if len(part) > 1]


def _physical(
    graph: nx.Graph,
    metros: list[MetroCluster],
    paths: Mapping[PathId, CorridorPath],
    projection: str,
    *,
    units_per_kilometre: int,
    max_joined_length: Fraction | None = None,
) -> dict[str, object]:
    from pyproj import Transformer

    from ._road_places import corners, places_to_keep

    used_edges = {(min(u, v), max(u, v)) for path in paths.values() for u, v in path}
    ends = {point for edge in used_edges for point in edge}
    centres = {metro.coordinates for metro in metros}
    junctions = sorted(ends - centres)
    points = [metro.coordinates for metro in metros] + junctions
    if not points:
        return {}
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
        circles.append((name, metro.coordinates, radius_m))
    circles.sort()
    divided = {edge: _pieces(*edge, graph.edges[edge], circles) for edge in used_edges}
    points.extend(point for pieces in divided.values() for point, _, _ in pieces[:-1])
    geographic = Transformer.from_crs(projection, "EPSG:4326", always_xy=True)
    xs, ys = zip(*points, strict=True)
    lons, lats = geographic.transform(xs, ys, errcheck=True)
    coordinates = dict(zip(points, zip(lons, lats, strict=True), strict=True))
    # Five decimal places give a step of at most 1.12 m on either axis.
    written = {
        point: (lon, lat) if point in centres else (round(lon, 5), round(lat, 5))
        for point, (lon, lat) in coordinates.items()
    }
    for metro in sorted(metros, key=lambda metro: metro.metro_id):
        name = metro_names[metro.metro_id]
        radius = decimal(float(metro.radius))
        lon, lat = coordinates[metro.coordinates]
        physical[name] = {
            "attrs": {
                "kind": "metro",
                "name": metro.name_orig,
                "lat": lat,
                "lon": lon,
                "radius": float(radius * units_per_kilometre),
                "data_source": _DATA_SOURCE,
            }
        }
    run_of: dict[_Edge, list[_Edge]] = {}
    joints = set()
    if max_joined_length is not None:
        lengths = {
            edge: float(sum(part[1] for part in pieces) * units_per_kilometre)
            for edge, pieces in divided.items()
        }
        # A new boundary can change interpolation along either neighbouring stretch.
        anchors = centres | {
            point
            for edge, pieces in divided.items()
            if len(pieces) > 1
            for point in edge
        }
        located = places_to_keep(
            lengths, coordinates, written, anchors, _PLACE_TOLERANCE_M
        )
        roads = {
            edge: pieces[0][1:]
            for edge, pieces in divided.items()
            if len(pieces) == 1 and "segment_id" in graph.edges[edge]
        }

        def bends(points: list[_Point], passed: list[float]) -> set[int]:
            return corners(points, passed, coordinates, written, _PLACE_TOLERANCE_M)

        for run in _joined(used_edges, roads, located, max_joined_length, bends):
            joints.update(end for _, end in run[:-1])
            run_of.update(((min(u, v), max(u, v)), run) for u, v in run)
    # Joining removes junctions and renames none.
    names = {point: f"junction-{i}" for i, point in enumerate(junctions, start=1)}
    places.update(names)
    for point in junctions:
        if point not in joints:
            lon, lat = written[point]
            physical[names[point]] = {"attrs": {"lat": lat, "lon": lon}}

    carriers = {}
    for i, (u, v) in enumerate(sorted(used_edges), start=1):
        if (u, v) in carriers:
            continue
        if run := run_of.get((u, v)):
            joined = sorted(graph.edges[edge]["segment_id"] for edge in run)
            digest = blake2b("+".join(joined).encode(), digest_size=12).hexdigest()
            name = f"segment-{digest}"
            length = sum(divided[min(edge), max(edge)][0][1] for edge in run)
            attrs = {"kind": "segment"}
            if inside := divided[u, v][0][2]:
                attrs["metros"] = inside
            physical[name] = {
                "ends": [places[run[0][0]], places[run[-1][1]]],
                "length": float(length * units_per_kilometre),
                "attrs": attrs,
            }
            for a, b in run:
                carriers[a, b] = carriers[b, a] = [name]
            continue
        edge = graph[u][v]
        if edge.get("edge_type") == "metro_anchor":
            kind, stem = "access", f"access-{i}"
        else:
            kind, stem = "segment", f"segment-{edge['segment_id']}"
        pieces = divided[u, v]
        start = places[u]
        route = []
        for j, (point, length, inside) in enumerate(pieces, 1):
            name = stem if len(pieces) == 1 else f"{stem}-{j}"
            end = places[v]
            if j < len(pieces):
                # Roads that cross at a boundary need separate places.
                end = f"boundary-{i}-{j}"
                lon, lat = written[point]
                physical[end] = {"attrs": {"lat": lat, "lon": lon}}
            attrs: dict[str, object] = {"kind": kind}
            if inside:
                attrs["metros"] = inside
            physical[name] = {
                "ends": [start, end],
                "length": float(length * units_per_kilometre),
                "attrs": attrs,
            }
            route.append(name)
            start = end
        carriers[u, v] = route
        carriers[v, u] = route[::-1]

    for (a, b, i), path in sorted(paths.items()):
        physical[f"corridor-{a}-{b}-{i}"] = {
            "ends": [metro_names[a], metro_names[b]],
            # Consecutive edges of a route can lie on one joined segment.
            "segments": list(
                dict.fromkeys(name for u, v in path for name in carriers[u, v])
            ),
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
    """Replace physical geography with cities and corridors from three Census ZIPs.

    Distance settings and generated lengths use the model's length unit.
    """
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
        from ._integrated_graph import _build_corridor_routes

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
            ("corridors", ("max_edge", "max_corridor_distance", "max_joined_length")),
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

        routes: dict[PathId, CorridorPath] = graph.graph["corridor_paths"]
        physical = _physical(
            graph,
            metros,
            routes,
            projection.target_crs,
            units_per_kilometre=units_per_kilometre,
            max_joined_length=corridors.max_joined_length,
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
