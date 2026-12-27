"""Choose the road points that need coordinates for a map to follow the roads."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

import numpy as np

Point = tuple[float, float]
Degrees = tuple[float, float]

EARTH_RADIUS_M = 6_371_008.8


def _vectors(places: Sequence[Degrees]) -> np.ndarray:
    """Unit vectors of (longitude, latitude) pairs."""
    lon, lat = np.radians(np.array(places, dtype=float)).T
    return np.column_stack(
        (np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat))
    )


def _along(start: np.ndarray, end: np.ndarray, share: np.ndarray) -> np.ndarray:
    """The points at each share of the great circle from start to end."""
    angle = 2 * np.arcsin(min(float(np.linalg.norm(end - start)) / 2, 1.0))
    if angle < 1e-12:
        return np.broadcast_to(start, (len(share), 3))
    parts = np.sin(np.outer(share, (0.0, angle)) + np.outer(1 - share, (angle, 0.0)))
    # Column 0 weighs the start and column 1 the end.
    return (parts[:, :1] * start + parts[:, 1:] * end) / np.sin(angle)


def _stretches(
    lengths: Mapping[tuple[Point, Point], float], anchors: Collection[Point]
) -> list[tuple[list[Point], list[float]]]:
    """Split the roads at the anchors into stretches of points and their distances."""
    neighbors: dict[Point, list[tuple[Point, float]]] = {}
    for (u, v), length in sorted(lengths.items()):
        neighbors.setdefault(u, []).append((v, length))
        neighbors.setdefault(v, []).append((u, length))
    walked = set()
    stretches = []
    for anchor in sorted(anchors):
        for step in neighbors.get(anchor, ()):
            if (anchor, step[0]) in walked:
                continue
            points, passed = [anchor], [0.0]
            while True:
                point, length = step
                walked.update(((points[-1], point), (point, points[-1])))
                points.append(point)
                passed.append(passed[-1] + length)
                if point in anchors:
                    break
                first, second = neighbors[point]
                step = second if first[0] == points[-2] else first
            stretches.append((points, passed))
    return stretches


def corners(
    points: Sequence[Point],
    passed: Sequence[float],
    exact: Mapping[Point, Degrees],
    written: Mapping[Point, Degrees],
    tolerance_m: float,
) -> set[int]:
    """Choose the points between the ends of a road that hold it in place.

    A reader puts each other point on the great circle between its neighbours in the
    result, at its share of the road length. `passed` is the distance of each point.
    """
    distance = np.array(passed)
    true = _vectors([exact[point] for point in points])
    shown = _vectors([written[point] for point in points])
    found = set()
    spans = [(0, len(points) - 1)]
    while spans:
        i, j = spans.pop()
        if j - i < 2:
            continue
        share = (distance[i + 1 : j] - distance[i]) / (distance[j] - distance[i])
        place = _along(shown[i], shown[j], share)
        chord = np.linalg.norm(place - true[i + 1 : j], axis=1)
        error = 2 * EARTH_RADIUS_M * np.arcsin(np.minimum(chord / 2, 1))
        worst = int(error.argmax())
        # A loop from one point back to it has no direction without a second.
        if error[worst] > tolerance_m or points[i] == points[j]:
            middle = i + 1 + worst
            found.add(middle)
            spans += [(i, middle), (middle, j)]
    return found


def places_to_keep(
    lengths: Mapping[tuple[Point, Point], float],
    exact: Mapping[Point, Degrees],
    written: Mapping[Point, Degrees],
    known: Collection[Point],
    tolerance_m: float,
) -> set[Point]:
    """Choose the points whose coordinates a reader needs.

    A reader places every other point on the great circle between the nearest
    kept points of its road, at its share of the road length. That place is at
    most `tolerance_m` from the point. `lengths` has one entry for each road
    edge, and `exact` and `written` give (longitude, latitude) in degrees before
    and after rounding. The result includes `known`, forks and road ends.
    """
    degree: dict[Point, int] = {}
    for edge in lengths:
        for point in edge:
            degree[point] = degree.get(point, 0) + 1
    kept = set(known) | {point for point, count in degree.items() if count != 2}
    # The stretches follow from the edges alone, so the order of routes has no effect.
    for points, passed in _stretches(lengths, frozenset(kept)):
        kept.update(
            points[i] for i in corners(points, passed, exact, written, tolerance_m)
        )
    return kept
