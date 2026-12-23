"""Coordinates of road junctions: what a map needs to place the others."""

import random
from math import acos, asin, atan2, cos, degrees, hypot, radians, sin

import pytest

from netlab_topogen._road_places import places_to_keep

METRES_PER_DEGREE = radians(1) * 6_371_008.8
LIMIT = 500


def on_map(road, kept, written):
    """Place each point of a road as a map does, from the kept points alone.

    `road` lists the points and the length of the edge before each of them.
    """

    def vector(lon, lat):
        lon, lat = radians(lon), radians(lat)
        return cos(lat) * cos(lon), cos(lat) * sin(lon), sin(lat)

    points = [point for point, _ in road]
    known = [i for i, point in enumerate(points) if point in kept]
    assert known[0] == 0 and known[-1] == len(points) - 1
    places = {}
    for i, j in zip(known, known[1:], strict=False):
        total = sum(length for _, length in road[i + 1 : j + 1])
        start, end = vector(*written[points[i]]), vector(*written[points[j]])
        dot = sum(p * q for p, q in zip(start, end, strict=True))
        angle = acos(min(1, dot))
        for k in range(i, j + 1):
            share = sum(length for _, length in road[i + 1 : k + 1]) / total
            if angle:
                first = sin((1 - share) * angle) / sin(angle)
                last = sin(share * angle) / sin(angle)
            else:
                first, last = 1, 0
            x, y, z = (first * p + last * q for p, q in zip(start, end, strict=True))
            places[points[k]] = degrees(atan2(y, x)), degrees(atan2(z, hypot(x, y)))
    return places


def metres(a, b):
    """Length of the great circle between two (longitude, latitude) pairs."""
    lon_a, lat_a, lon_b, lat_b = map(radians, (*a, *b))
    square = sin((lat_b - lat_a) / 2) ** 2
    square += cos(lat_a) * cos(lat_b) * sin((lon_b - lon_a) / 2) ** 2
    return 2 * 6_371_008.8 * asin(square**0.5)


def rounded(places):
    return {p: (round(lon, 5), round(lat, 5)) for p, (lon, lat) in places.items()}


def edges_of(*roads):
    return {
        tuple(sorted((u, v))): length
        for road in roads
        for (u, _), (v, length) in zip(road, road[1:], strict=False)
    }


def winding(rng, start, count):
    """Continue a road from a place with bends and uneven detours."""
    places, heading, bend = [start], rng.uniform(0, 360), 0.0
    lengths = [0.0]
    for _ in range(count):
        bend = 0.8 * bend + rng.uniform(-12, 12)
        heading += bend
        step = rng.uniform(0.1, 4)
        lon, lat = places[-1]
        north = step * 1000 / METRES_PER_DEGREE
        places.append(
            (
                lon + north * sin(radians(heading)) / cos(radians(lat)),
                lat + north * cos(radians(heading)),
            )
        )
        lengths.append(step * rng.uniform(1, 1.4))
    return list(zip(places, lengths, strict=True))


@pytest.mark.parametrize("seed", range(40))
def test_every_junction_is_within_the_limit_on_each_of_its_routes(seed):
    rng = random.Random(seed)
    # Two routes share a stretch, and a third is one edge between their ends.
    trunk = winding(rng, (rng.uniform(-120, -70), rng.uniform(25, 49)), 60)
    fork = trunk[30][0]
    branch = trunk[:31] + winding(rng, fork, 40)[1:]
    direct = [(trunk[0][0], 0.0), (trunk[-1][0], 300.0)]
    routes = [trunk, branch, direct]
    exact = {point: point for road in routes for point, _ in road}
    written = rounded(exact)
    known = {trunk[0][0], trunk[-1][0], branch[-1][0]}

    kept = places_to_keep(edges_of(*routes), exact, written, known, LIMIT)

    assert known | {fork} <= kept < exact.keys()
    for road in routes:
        for point, place in on_map(road, kept, written).items():
            assert metres(place, exact[point]) <= LIMIT + 1e-6
    # The order and the direction of the edges change nothing.
    backward = [
        [
            (point, length)
            for (point, _), (_, length) in zip(
                road[::-1], [(None, 0.0), *road[:0:-1]], strict=True
            )
        ]
        for road in reversed(routes)
    ]
    assert edges_of(*backward) == edges_of(*routes)
    assert places_to_keep(edges_of(*backward), exact, written, known, LIMIT) == kept


@pytest.mark.parametrize(
    ("offset_m", "needed"),
    [
        (499, False),
        (LIMIT - 6e-8, False),
        # The chord of this arc is still under the limit.
        (LIMIT + 6e-8, True),
        (501, True),
    ],
)
def test_a_bend_needs_coordinates_from_the_limit_on(offset_m, needed):
    a, b, c = (0.0, 0.0), (0.1, offset_m / METRES_PER_DEGREE), (0.2, 0.0)
    exact = {point: point for point in (a, b, c)}
    lengths = {(a, b): 12.0, (b, c): 12.0}
    kept = places_to_keep(lengths, exact, exact, {a, c}, LIMIT)
    assert (b in kept) == needed


def test_a_detour_on_a_straight_line_counts_as_an_error():
    # b is halfway on the map, but a third of the way by road.
    a, b, c = (0.0, 0.0), (0.1, 0.0), (0.2, 0.0)
    exact = {point: point for point in (a, b, c)}
    known = {a, c}
    assert places_to_keep({(a, b): 11, (b, c): 22}, exact, exact, known, LIMIT) == {
        a,
        b,
        c,
    }
    assert places_to_keep({(a, b): 11, (b, c): 11}, exact, exact, known, LIMIT) == known


def test_the_limit_counts_the_rounding_of_both_places():
    a, b, c = (0.0, 0.0), (0.1, 499.5 / METRES_PER_DEGREE), (0.2, 0.0)
    exact = {point: point for point in (a, b, c)}
    lengths = {(a, b): 12.0, (b, c): 12.0}
    south = {**exact, a: (0.0, -0.00001), c: (0.2, -0.00001)}
    assert places_to_keep(lengths, exact, exact, {a, c}, LIMIT) == {a, c}
    assert places_to_keep(lengths, exact, south, {a, c}, LIMIT) == {a, b, c}
    # The junction itself counts where it is, not where it would be written.
    exact[b] = (0.1, 500.4 / METRES_PER_DEGREE)
    near = {**exact, b: (0.1, 499.6 / METRES_PER_DEGREE)}
    assert places_to_keep(lengths, exact, near, {a, c}, LIMIT) == {a, b, c}


def test_a_loop_keeps_a_place_that_gives_it_a_direction():
    # 100 m squares, far inside the limit: from a back to a, and from b.
    side = 100 / METRES_PER_DEGREE
    a, b = (0.0, 0.0), (1.0, 0.0)
    loop = [(0.0, side), (side, side), (side, 0.0)]
    points = [a, *loop, a]
    lengths = {
        tuple(sorted(pair)): 0.1 for pair in zip(points, points[1:], strict=False)
    }
    lengths[a, b] = 111.2
    exact = {point: point for edge in lengths for point in edge}
    assert places_to_keep(lengths, exact, exact, {a, b}, LIMIT) == {a, b, (side, side)}


def test_equal_bends_do_not_depend_on_the_order_of_the_edges():
    # The loop is symmetric about the equator, so its two far corners tie.
    side = 100 / METRES_PER_DEGREE
    a = (0.0, 0.0)
    points = [a, (side, side), (3 * side, side), (3 * side, -side), (side, -side), a]
    edges = [
        (tuple(sorted(pair)), 0.2) for pair in zip(points, points[1:], strict=False)
    ]
    exact = {point: point for point in points}
    kept = places_to_keep(dict(edges), exact, exact, {a}, LIMIT)
    assert len(kept) == 2
    assert places_to_keep(dict(edges[::-1]), exact, exact, {a}, LIMIT) == kept


def test_one_edge_needs_no_more_than_its_ends():
    a, b = (0.0, 0.0), (3.0, 1.0)
    exact = {a: a, b: b}
    assert places_to_keep({(a, b): 400.0}, exact, exact, {a, b}, LIMIT) == {a, b}
    assert places_to_keep({(a, b): 400.0}, exact, exact, {a}, LIMIT) == {a, b}


def test_a_metro_with_no_road_stays():
    a = (0.0, 0.0)
    assert places_to_keep({}, {a: a}, {a: a}, {a}, LIMIT) == {a}
