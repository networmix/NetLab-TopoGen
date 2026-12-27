"""Link import retains known facts and gives line numbers for bad rows."""

import math
import random

import pytest

import netlab_topogen as tg


@pytest.mark.parametrize(
    ("text", "format", "line"),
    [
        ("# note\n\nA B -1", "text", 3),
        ("# note\nA 40 -74", "text", 2),
        ("source,target,capacity\n\nA,B,-10", "csv", 3),
        ("graph [\n node [ id 1 ]\n edge [ source 1 target 2 ]\n]", "gml", 3),
        ('A,B,"12,800"', "csv", 1),
    ],
)
def test_invalid_import_is_located(text: str, format: str, line: int) -> None:
    with pytest.raises(tg.LinkImportError) as caught:
        tg.read_links(text, format=format)
    assert caught.value.line == line


def test_text_distinguishes_coordinates_from_links() -> None:
    imported = tg.read_links("node NYC 40 -74\nNYC B\nlink B C 10", format="text")
    assert isinstance(imported, tg.LinkList)
    assert all(isinstance(item, tg.MissingMeasurement) for item in imported.missing)
    network = imported.document["network"]
    assert network["nodes"]["NYC"] == {"attrs": {"lat": 40, "lon": -74}}
    assert "capacity" not in network["links"]["link-1"]
    assert network["links"]["link-2"]["capacity"] == 10
    assert {(item.field, item.address) for item in imported.missing} == {
        ("capacity", "link-1"),
        ("coordinates", "B"),
        ("coordinates", "C"),
    }


def test_one_line_gml_reads_link_speed_in_bits_per_second() -> None:
    text = 'graph [ node [ id 0 label "A" ] node [ id 1 label "B" Longitude 0 Latitude 2 ] edge [ source 0 target 1 LinkSpeedRaw 2.5e9 ] ]'
    imported = tg.read_links(text, format="gml")
    assert imported.document["units"] == {"rate": "Gb/s"}
    assert imported.document["network"]["links"]["link-1"] == {
        "ends": ["A", "B"],
        "capacity": 2.5,
    }


def test_csv_header_fixes_the_columns():
    from netlab_model import build_model

    imported = tg.read_links("source,target,capacity\nlink,A,0.07", format="csv")
    assert imported.document["network"]["links"]["link-1"] == {
        "ends": ["link", "A"],
        "capacity": 0.07,
    }
    build_model(imported.document)


@pytest.mark.parametrize(
    ("source", "format", "line"),
    [
        ("source,target,capacity\nlink,A,-2", "csv", 2),
        ("source,target,capacity\nnode,A,10,20", "csv", 2),
        ("node NYC 40\nA B", "text", 1),
        ("A,B,0.1234567890123456789", "csv", 1),
        (
            "graph [\n node [ id 0 ]\n node [ id 1 ]\n edge [ source 0 target 1\n LinkSpeedRaw -1 ]\n]",
            "gml",
            5,
        ),
    ],
)
def test_bad_columns_directives_and_speed_are_located(source, format, line):
    with pytest.raises(tg.LinkImportError) as error:
        tg.read_links(source, format=format)
    assert error.value.line == line


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (b"\xef\xbb\xbfsource,target\nA,B", "csv"),
        ('# graph [\n"west-junction" B 10 # comment, also ignored', "text"),
        (
            'Creator "archive" graph [ node [ id 1 ] node [ id 2 ] edge [ source 1 target 2 ] ]',
            "gml",
        ),
    ],
)
def test_format_detection(source, expected):
    imported = tg.read_links(source)
    assert imported.format == expected


def test_format_detection_is_independent_of_row_order():
    rng = random.Random(705)
    for rows, expected in (
        (["X#1,B,7", "node,X#1,0,179.99", "node,B,0,-179.99"], "csv"),
        (["X#1,B,7", "Y#2,C,8", "Z#3,B"], "csv"),
        (["A B 1 # csv,gml graph [", "B C 2# comment,also ignored"], "text"),
    ):
        for _ in range(24):
            rng.shuffle(rows)
            source = "\n".join(rows)
            detected = tg.read_links(source)
            assert detected.format == expected
            assert detected == tg.read_links(source, format=expected)


@pytest.mark.parametrize(
    ("coords", "center"),
    [
        (((0, 179.99), (0, -179.99)), (0, 180)),
        (((89.99, 30), (89.99, -150)), (90, 0)),
        (((-89.99, -15), (-89.99, 165)), (-90, 0)),
        (((0, 0), (0, 180)), None),
    ],
)
def test_center_for_spherical_midpoints(coords, center):
    (a, b) = coords
    data = f"node A {a[0]} {a[1]}\nnode B {b[0]} {b[1]}\nA B 1\nB C 1"
    kwargs = {} if center is not None else {"near_km": 21_000}
    (group,) = tg.read_links(data, **kwargs).places
    assert group.nodes == ("A", "B")
    assert group.center == (None if center is None else pytest.approx(center))
    assert tg.read_links(data, near_km=0).missing == (
        tg.MissingMeasurement("nodes", "C", "coordinates", 4),
    )


def _haversine(a, b):
    lat, lon = map(math.radians, a)
    other_lat, other_lon = map(math.radians, b)
    sine = (
        math.sin((other_lat - lat) / 2) ** 2
        + math.cos(lat) * math.cos(other_lat) * math.sin((other_lon - lon) / 2) ** 2
    )
    return 2 * 6371.0088 * math.asin(math.sqrt(min(1, sine)))


def test_grouping_matches_all_pairs_and_ignores_row_order():
    rng = random.Random(220)
    coords = {"A": (0, 0), "B": (0, 0.2), "C": (0, 0.4)}
    for i in range(72):
        lat, lon = ((25, 30), (-40, -179.95), (89.6, 25))[i % 3]
        coords[f"N{i}"] = (
            lat + rng.uniform(-0.2, 0.2),
            math.remainder(lon + rng.uniform(-1, 1), 360),
        )
    lines = [f"node {name} {lat} {lon}" for name, (lat, lon) in coords.items()]
    lines.append("A B 1")
    for threshold in (5, 15, 30, 50):
        # Independently merge sets for every pair connected by a short arc.
        components = {name: {name} for name in coords}
        for a in coords:
            for b in coords:
                if (
                    components[a] is not components[b]
                    and _haversine(coords[a], coords[b]) <= threshold
                ):
                    grown = components[a] | components[b]
                    components.update(dict.fromkeys(grown, grown))
        groups = tg.read_links("\n".join(lines), near_km=threshold).places
        assert {frozenset(group.nodes) for group in groups} == {
            frozenset(group) for group in components.values()
        }
        rng.shuffle(lines)
        assert tg.read_links("\n".join(lines), near_km=threshold).places == groups
        if threshold == 30:
            assert _haversine(coords["A"], coords["C"]) > threshold
            assert groups[0].nodes == ("A", "B", "C")


def test_zero_distance_and_supplied_coordinates():
    source = "node A 90 18\nnode D 17 -180\nnode E 17 180\nA B 1\nD E 1"
    groups = tg.read_links(source, near_km=0, places={"B": (90, -140)}).places
    assert [group.nodes for group in groups] == [("A", "B"), ("D", "E")]


@pytest.mark.parametrize("longitude", [180, 179.9999998])
def test_threshold_distinguishes_arcs_close_to_antipodal(longitude):
    source = f"node A 0 0\nnode B 0 {longitude}\nA B 8"
    # On the equator the arc angle is simply the longitude difference.
    arc = math.radians(longitude) * 6371.0088
    separate = tg.read_links(source, near_km=arc - 0.00004).places
    joined = tg.read_links(source, near_km=arc + 0.000001).places
    assert [group.nodes for group in separate] == [("A",), ("B",)]
    assert [group.nodes for group in joined] == [("A", "B")]


@pytest.mark.parametrize(
    "threshold", [-1, float("inf"), float("nan"), True, "30", None]
)
def test_invalid_distance(threshold):
    with pytest.raises(ValueError, match="near_km"):
        tg.read_links("A B", near_km=threshold)
