"""Find nearby components and their centers on the mean-radius Earth sphere."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import product
from math import atan2, cos, degrees, dist, floor, fsum, hypot, pi, radians, sin

from ._road_places import EARTH_RADIUS_M

_Vector = tuple[float, float, float]
_NEIGHBORS = tuple(product((-1, 0, 1), repeat=3))


@dataclass(frozen=True, slots=True)
class PlaceGroup:
    """Sorted node names and the spherical center in (latitude, longitude).

    The center is None if the mean direction vanishes, as for an antipodal
    pair. At either pole the longitude of the center is given as zero.
    """

    nodes: tuple[str, ...]
    center: tuple[float, float] | None


def _position(lat: float, lon: float) -> tuple[float, float]:
    if abs(lat) == 90:
        return lat, 0.0
    return lat, 180.0 if lon == -180 else lon


def _vector(lat: float, lon: float) -> _Vector:
    if abs(lat) == 90:
        return 0.0, 0.0, lat / 90
    a, b = radians(lat), radians(lon)
    return cos(a) * cos(b), cos(a) * sin(b), sin(a)


def _center(vectors: list[_Vector]) -> tuple[float, float] | None:
    x, y, z = (fsum(axis) for axis in zip(*vectors, strict=True))
    horizontal = hypot(x, y)
    tolerance = 1e-15 * len(vectors)
    if horizontal <= tolerance:
        if abs(z) <= tolerance:
            return None
        return (90.0 if z > 0 else -90.0), 0.0
    return _position(degrees(atan2(z, horizontal)), degrees(atan2(y, x)))


def _components(vectors: list[_Vector], angle: float) -> Iterator[list[int]]:
    chord = 2 * sin(angle / 2)

    def within(a: _Vector, b: _Vector) -> bool:
        if angle <= pi / 2:
            return dist(a, b) <= chord
        # Near antipodes a rounded chord can be 2 even before the angle is pi.
        x, y, z = a
        u, v, w = b
        cross = hypot(y * w - z * v, z * u - x * w, x * v - y * u)
        return atan2(cross, x * u + y * v + z * w) <= angle

    # A grid cell is wider than one chord threshold. Its 26 neighbors
    # contain all remaining candidates, including across longitude ±180°.
    width = max(chord * (1 + 1e-12), 2**-48)
    cells = [
        (floor(x / width), floor(y / width), floor(z / width)) for x, y, z in vectors
    ]
    remaining: dict[tuple[int, int, int], set[int]] = {}
    for i, cell in enumerate(cells):
        remaining.setdefault(cell, set()).add(i)

    for i, cell in enumerate(cells):
        bucket = remaining[cell]
        if i not in bucket:
            continue
        bucket.remove(i)
        reached = [i]
        for j in reached:
            x, y, z = cells[j]
            for dx, dy, dz in _NEIGHBORS:
                nearby = remaining.get((x + dx, y + dy, z + dz))
                if nearby:
                    hits = [k for k in nearby if within(vectors[j], vectors[k])]
                    nearby.difference_update(hits)
                    reached.extend(hits)
        yield sorted(reached)


def group_places(
    coordinates: Mapping[str, tuple[float, float]], near_km: float
) -> tuple[PlaceGroup, ...]:
    if (
        isinstance(near_km, bool)
        or not isinstance(near_km, (float, int))
        or not (0 <= near_km < float("inf"))
    ):
        raise ValueError("near_km must be a finite nonnegative number")

    # Bucket coincident coordinates first, retaining the weight of each node.
    coincident: dict[tuple[float, float], list[str]] = {}
    for name in sorted(coordinates):
        coincident.setdefault(_position(*coordinates[name]), []).append(name)
    if not coincident:
        return ()
    positions = list(coincident)
    names = list(coincident.values())
    if near_km == 0:
        return tuple(
            PlaceGroup(tuple(nodes), position) for position, nodes in coincident.items()
        )
    earth_km = EARTH_RADIUS_M / 1000
    vectors = [_vector(*position) for position in positions]
    if near_km >= pi * earth_km:
        components: Iterable[list[int]] = (list(range(len(positions))),)
    else:
        components = _components(vectors, near_km / earth_km)
    groups = []
    for members in components:
        nodes = tuple(sorted(name for i in members for name in names[i]))
        center = (
            positions[members[0]]
            if len(members) == 1
            else _center([vectors[i] for i in members for _ in names[i]])
        )
        groups.append(PlaceGroup(nodes, center))
    return tuple(groups)
