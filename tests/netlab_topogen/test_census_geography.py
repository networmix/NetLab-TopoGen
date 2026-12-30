"""Generate and freeze a physical model from Census data."""

import logging
import sys
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from itertools import pairwise
from math import atan, degrees, dist, sinh
from pathlib import Path
from zipfile import ZipFile

import geopandas as gpd
import networkx as nx
import pytest
from netlab_model import (
    Refused,
    ask,
    build_model,
    failure_pool,
    model_document,
    select,
    write_model,
)
from shapely.geometry import LineString, box

from netlab_topogen import _integrated_graph as pipeline
from netlab_topogen import geography, geography_from_census, run, site_links, sites
from netlab_topogen._census import _physical
from netlab_topogen._metro_clusters import MetroCluster

ROOT = Path(__file__).resolve().parents[2]
FILES = {
    "uac_polygons": "tl_2020_us_uac20.zip",
    "tiger_roads": "tl_2024_us_primaryroads.zip",
    "conus_boundary": "cb_2024_us_state_500k.zip",
}


@pytest.fixture
def fork_archives(tmp_path, monkeypatch):
    """Supply raw road geometry and metros at the archive-reader boundary."""
    source = tmp_path / "data"
    source.mkdir()
    archives = {key: source / filename for key, filename in FILES.items()}
    for key, path in archives.items():
        path.write_bytes(key.encode())

    a, b, c = (-3000.0, 0.0), (40000.0, 0.0), (10000.0, 10000.0)
    x, y = (0.0, 0.0), (10000.0, 0.0)
    metros = [
        MetroCluster(code, name, f"{name.upper()}--Side Town, ST", point, radius)
        for code, name, point, radius in [
            ("010", "a", a, 43.9),
            ("005", "b", b, 5),
            ("030", "c", c, 10),
        ]
    ]
    edges = [(x, y, 10), (y, b, 30), (y, c, 10)]
    staged = []

    def check_archive(name, path):
        assert path != archives[name]
        assert path.read_bytes() == name.encode()
        staged.append(path)
        # The runner has already snapped all three source files.
        for original in archives.values():
            original.write_bytes(b"changed after snapshot")

    def read_metros(uac_path, conus_boundary_path, **_):
        check_archive("uac_polygons", uac_path)
        check_archive("conus_boundary", conus_boundary_path)
        return metros

    def read_roads(tiger_zip, **_):
        check_archive("tiger_roads", tiger_zip)
        graph = nx.Graph()
        for u, v, length in edges:
            graph.add_edge(
                u,
                v,
                length=length,
                road_weight=length * 1_000_000,
            )
        return graph

    monkeypatch.setattr(pipeline, "load_metro_clusters", read_metros)
    monkeypatch.setattr(pipeline, "build_highway_graph", read_roads)
    return archives, staged


@pytest.fixture
def supply(tmp_path, monkeypatch):
    """Return archives whose readers yield the given metros and road edges."""

    def install(places, roads):
        archives = {key: tmp_path / filename for key, filename in FILES.items()}
        for key, path in archives.items():
            path.write_bytes(key.encode())
        metros = [
            MetroCluster(code, name, name, point, 1)
            for code, (name, point) in places.items()
        ]

        def read_roads(**_):
            graph = nx.Graph()
            for u, v, length in roads:
                graph.add_edge(u, v, length=length, road_weight=length * 1_000_000)
            return graph

        monkeypatch.setattr(pipeline, "load_metro_clusters", lambda **_: metros)
        monkeypatch.setattr(pipeline, "build_highway_graph", read_roads)
        return archives

    return install


@pytest.fixture
def road_archives(tmp_path):
    """Write real archives: a 10 m square metro at each place, and the roads.

    Coordinates are metres in the default projection. Roads are primary, class S1100,
    unless ``classes`` gives the class of each.
    """

    def write(places, roads, classes=None):
        points = [*places.values(), *(point for road in roads for point in road)]
        xs, ys = zip(*points, strict=True)
        layers = {
            "uac_polygons": gpd.GeoDataFrame(
                {
                    "UACE20": list(places),
                    "NAME20": list(places),
                    "ALAND20": [1000] * len(places),
                },
                geometry=[box(x - 5, y - 5, x + 5, y + 5) for x, y in places.values()],
                crs=5070,
            ),
            "tiger_roads": gpd.GeoDataFrame(
                {"MTFCC": classes or ["S1100"] * len(roads)},
                geometry=[LineString(road) for road in roads],
                crs=5070,
            ),
            "conus_boundary": gpd.GeoDataFrame(
                {"STATEFP": ["20"]},
                geometry=[
                    box(min(xs) - 500, min(ys) - 500, max(xs) + 500, max(ys) + 500)
                ],
                crs=5070,
            ),
        }
        folder = tmp_path / f"archives-{len(list(tmp_path.iterdir()))}"
        folder.mkdir()
        archives = {}
        for key, frame in layers.items():
            source = folder / f"{key}.geojson"
            frame.to_crs(4326).to_file(source, driver="GeoJSON")
            archives[key] = source.with_suffix(".zip")
            with ZipFile(archives[key], "w") as bundle:
                bundle.write(source, source.name)
        return archives

    return write


def generate(archives, *, settings=None, start=None):
    """Run the census step from a start document; return its model and records."""
    return run(
        [{"census": {**archives, "settings": settings}}],
        steps={"census": geography_from_census},
        start=None if start is None else build_model(start),
    )


def generated_physical(archives, **options):
    """Return the written physical section of a census run."""
    return model_document(generate(archives, **options)[0])["physical"]


@pytest.fixture
def junction_archives(road_archives):
    def write(*, branch):
        # B attaches to the middle road vertex. That adds one to its degree.
        roads = [[(0, 0), (1000, 0)], [(1000, 0), (2000, 0)]]
        if branch:
            roads.append([(1000, 0), (1000, -1000)])
        return road_archives({"A": (0, 0), "B": (1000, 100)}, roads)

    return write


@pytest.mark.parametrize(
    ("branch", "stage"), [(True, "highway"), (False, "integrated")]
)
def test_census_refuses_excessive_degree_at_each_stage(
    junction_archives, branch, stage
):
    archives = junction_archives(branch=branch)
    settings = {
        "clustering": {"metro_clusters": 2},
        "validation": {"max_degree_threshold": 2},
    }

    with pytest.raises(
        ValueError, match=f"{stage} graph: maximum node degree 3 exceeds threshold 2"
    ):
        generate(archives, settings=settings)


def test_census_warns_when_access_raises_degree_above_warning(
    junction_archives, caplog
):
    archives = junction_archives(branch=False)
    settings = {
        "clustering": {"metro_clusters": 2},
        "validation": {"max_degree_threshold": 3, "high_degree_warning": 2},
    }

    generate(archives, settings=settings)

    assert (
        "netlab_topogen._highway_graph",
        logging.WARNING,
        "integrated graph: 1 nodes with degree > 2",
    ) in caplog.record_tuples


def test_census_preserves_measured_lengths_and_other_sections(fork_archives):
    archives, staged = fork_archives
    original = {"network": {"nodes": {"existing": {}}}}
    model, (entry,) = generate(archives, start=original)
    assert model_document(model)["network"] == original["network"]
    assert entry["input_digests"] == {
        key: "sha256:" + sha256(key.encode()).hexdigest() for key in FILES
    }
    assert len(set(staged)) == len(FILES) and not any(path.exists() for path in staged)
    table = model.physical
    names = ["corridor-005-010-0", "corridor-005-030-0", "corridor-010-030-0"]
    assert table.effective("length").value.decode(table.rows(names)) == [43, 40, 23]
    assert table.effective("ends").value.decode(table.rows(names)) == [
        ("metro-b-005", "metro-a-010"),
        ("metro-b-005", "metro-c-030"),
        ("metro-a-010", "metro-c-030"),
    ]


def test_census_writes_shared_highway_segment_once(fork_archives):
    physical = generated_physical(fork_archives[0])
    route_ba = physical["corridor-005-010-0"]["segments"]
    route_ac = physical["corridor-010-030-0"]["segments"]
    reused = route_ba[-2]
    assert reused == route_ac[1]
    assert physical[reused] == {
        "ends": ["junction-1", "junction-2"],
        "length": 10,
        "attrs": {"kind": "segment", "metros": ["metro-a-010"]},
    }
    assert [
        name
        for name, row in physical.items()
        if row.get("ends") == ["junction-1", "junction-2"]
    ] == [reused]


def test_census_writes_shared_access_once_and_excludes_it_from_highway_pool(
    fork_archives,
):
    model, _ = generate(fork_archives[0])
    physical = model_document(model)["physical"]
    route_ba = physical["corridor-005-010-0"]["segments"]
    route_ac = physical["corridor-010-030-0"]["segments"]
    access = route_ba[-1]
    assert access == route_ac[0]
    assert {
        name: row
        for name, row in physical.items()
        if row.get("attrs", {}).get("kind") == "access"
    } == {
        access: {
            "ends": ["metro-a-010", "junction-1"],
            "length": 3,
            "attrs": {"kind": "access", "metros": ["metro-a-010"]},
        }
    }
    pool = select(model, {"physical": "**", "match": {"attrs.kind": "segment"}})
    assert sorted(model.physical.effective("length").value.decode(pool.rows)) == [
        5,
        10,
        10,
        25,
    ]


def test_census_marks_only_the_parts_inside_each_circle():
    # Metres in the projected plane. Both circles have a 5 km radius.
    a, b = (0.0, 0.0), (20000.0, 0.0)
    j1, j2, j3, j4, j5 = [
        (2000.0, 0.0),
        (3000.0, 4000.0),
        (10000.0, 0.0),
        (12000.0, 0.0),
        (17000.0, 0.0),
    ]
    metros = [
        MetroCluster("1", "a", "a", a, 5.0),
        MetroCluster("2", "b", "b", b, 5.0),
    ]
    graph = nx.Graph()
    for u, v in [(a, j1), (j5, b)]:
        graph.add_edge(
            u, v, edge_type="metro_anchor", length_parts=(dist(u, v) / 1000,)
        )
    roads = [(j1, j2), (j2, j3), (j3, j4), (j4, j5), (j1, j5)]
    for i, (u, v) in enumerate(roads, start=1):
        graph.add_edge(u, v, segment_id=f"s{i}", length_parts=(dist(u, v) / 1000,))

    def route(*points):
        return list(zip(points, points[1:], strict=False))

    physical = _physical(
        graph,
        metros,
        {
            ("1", "2", 0): route(a, j1, j2, j3, j4, j5, b),
            ("1", "2", 1): route(a, j1, j5, b),
        },
        "EPSG:5070",
        units_per_kilometre=1,
    )
    long, short = (physical[f"corridor-1-2-{i}"]["segments"] for i in (0, 1))
    metro_a, metro_b = "metro-a-1", "metro-b-2"
    # j1 is 2 km from a and j2 exactly 5 km, on the circle. j3 and j4 are
    # outside both circles. j5 is 3 km from b. s5 joins j1 and j5.
    assert [physical[name]["attrs"].get("metros") for name in long] == [
        [metro_a],
        [metro_a],
        None,
        None,
        None,
        [metro_b],
        [metro_b],
    ]
    assert [
        (physical[k]["length"], physical[k]["attrs"].get("metros")) for k in short[1:-1]
    ] == [(3, [metro_a]), (10, None), (2, [metro_b])]

    model = build_model({"physical": physical})
    outside = {
        "physical": "**",
        "match": {"attrs.kind": "segment", "attrs.metros": {"exists": False}},
    }
    in_a = {"physical": "**", "match": {"attrs.metros": {"contains": metro_a}}}
    assert sorted(model.physical.address(failure_pool(model, outside).rows)) == sorted(
        [*long[2:5], short[2]]
    )
    assert sorted(model.physical.address(failure_pool(model, in_a).rows)) == sorted(
        [*long[:2], short[1]]
    )


def test_census_scales_access_lengths_and_radii_exactly():
    a, junction, b = (0.0, 0.0), (0.0, 8140.0), (20000.0, 8140.0)
    graph = nx.Graph()
    graph.add_edge(a, junction, edge_type="metro_anchor", length_parts=(8.14,))
    graph.add_edge(junction, b, segment_id="road", length_parts=(20.0,))
    metros = [
        MetroCluster("1", "a", "a", a, 8.14),
        MetroCluster("2", "b", "b", b, 0),
    ]
    path = [(a, junction), (junction, b)]
    physical = _physical(
        graph, metros, {("1", "2", 0): path}, "EPSG:5070", units_per_kilometre=1000
    )
    access, road = physical["corridor-1-2-0"]["segments"]
    assert physical[access]["length"] == 8140
    assert physical["metro-a-1"]["attrs"]["radius"] == 8140
    assert physical[road]["attrs"] == {"kind": "segment"}


def test_census_lists_every_metro_around_a_carrier_in_name_order(fork_archives):
    physical = generated_physical(fork_archives[0])
    a, b, c = "metro-a-010", "metro-b-005", "metro-c-030"
    route_ba = physical["corridor-005-010-0"]["segments"]
    route_ac = physical["corridor-010-030-0"]["segments"]
    # a's 43.9 km circle holds every junction and b's centre, 43 km away.
    # Junction y lies exactly on c's 10 km circle. b and c sit on road vertices.
    assert [physical[name]["attrs"]["metros"] for name in route_ba] == [
        [a, b],
        [a],
        [a],
        [a],
    ]
    assert physical[route_ac[-1]]["attrs"]["metros"] == [a, c]


def test_docs_metro_selectors():
    page = ROOT / "docs" / "geography.md"
    section = page.read_text(encoding="utf-8").split(
        "### Select highway and metro carriers", 1
    )[1]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    exec(compile(example, str(page), "exec"), {})


def test_census_tags_only_cities_as_metros(fork_archives):
    model, _ = generate(fork_archives[0])
    cities = select(model, {"physical": "**", "match": {"attrs.kind": "metro"}})
    assert set(model.physical.address(cities.rows)) == {
        "metro-a-010",
        "metro-b-005",
        "metro-c-030",
    }
    table = model.physical
    names = ["metro-a-010", "metro-b-005", "metro-c-030"]
    assert table.column("attrs.radius").decode(table.rows(names)) == [43.9, 5, 10]
    assert table.column("attrs.name").decode(table.rows(names)) == [
        "A--Side Town, ST",
        "B--Side Town, ST",
        "C--Side Town, ST",
    ]
    physical = model_document(model)["physical"]
    junctions = {
        name: row for name, row in physical.items() if name.startswith("junction-")
    }
    assert set(junctions) == {"junction-1", "junction-2"}
    # The routes to b and c part at y. x lies on the straight road from a to y.
    for row in junctions.values():
        assert row.keys() == {"attrs"}
        assert row["attrs"].keys() == {"lat", "lon"}


@pytest.mark.parametrize("name", ["$Oak", "$Oak, TX", "Oak $5"])
@pytest.mark.parametrize("named", [{}, {"vars": {"Oak": 123}}])
def test_census_refuses_an_area_name_that_a_model_would_substitute(
    supply, monkeypatch, name, named
):
    places = {"010": ("a", (0.0, 0.0)), "020": ("b", (9000.0, 0.0))}
    archives = supply(places, [((1000.0, 0.0), (8000.0, 0.0), 7)])
    metros = [
        MetroCluster(code, slug, name if code == "020" else slug, point, 1)
        for code, (slug, point) in places.items()
    ]
    monkeypatch.setattr(pipeline, "load_metro_clusters", lambda **_: metros)
    with pytest.raises(ValueError, match="UACE20 020: the area name ") as error:
        generate(archives, start=named)
    assert repr(name) in str(error.value)


def test_census_writes_each_centre_only_in_geographic_degrees(fork_archives):
    projection = "EPSG:3857"
    physical = generated_physical(
        fork_archives[0], settings={"projection": {"target_crs": projection}}
    )
    centres = {
        "metro-a-010": (-3000, 0),
        "metro-b-005": (40000, 0),
        "metro-c-030": (10000, 10000),
    }
    for name, (x, y) in centres.items():
        attrs = physical[name]["attrs"]
        assert attrs.keys() == {"kind", "name", "lat", "lon", "radius", "data_source"}
        assert attrs["kind"] == "metro"
        assert attrs["data_source"] == "U.S. Census Bureau, TIGER/Line"
        # Inverse Web Mercator on the sphere with its defined radius in metres.
        assert attrs["lon"] == pytest.approx(degrees(x / 6378137))
        assert attrs["lat"] == pytest.approx(degrees(atan(sinh(y / 6378137))))


def test_census_transforms_all_places_together_and_rounds_only_junctions(
    supply, monkeypatch
):
    from pyproj import Transformer

    # Metres in Web Mercator. Both junctions are far off the line from a to b.
    a, b = (-3210.0, 1000.0), (6000.0, 4000.0)
    x, y = (-3000.0, 4000.0), (5500.0, 1000.0)
    roads = [(x, y, 9.1)]
    archives = supply({"010": ("a", a), "020": ("b", b)}, roads)
    transform = Transformer.transform
    calls = []

    def observe(self, xs, ys, **kwargs):
        calls.append((xs, ys))
        return transform(self, xs, ys, **kwargs)

    monkeypatch.setattr(Transformer, "transform", observe)
    physical = generated_physical(
        archives, settings={"projection": {"target_crs": "EPSG:3857"}}
    )
    ((xs, ys),) = calls
    points = set(zip(xs, ys, strict=True))
    assert {a, b, x, y} <= points
    left, right = sorted(points - {a, b, x, y})
    assert dist(a, left) == pytest.approx(1000)
    assert dist(b, right) == pytest.approx(1000)
    for name, (east, north) in (("junction-1", x), ("junction-2", y)):
        assert physical[name] == {
            "attrs": {
                "lat": round(degrees(atan(sinh(north / 6378137))), 5),
                "lon": round(degrees(east / 6378137), 5),
            }
        }
    assert physical["metro-a-010"]["attrs"]["lon"] == pytest.approx(
        degrees(a[0] / 6378137), abs=1e-12
    )


def test_census_output_can_be_frozen_and_read_without_the_archives(
    fork_archives, tmp_path
):
    model, (entry,) = generate(fork_archives[0])
    frozen = write_model(model, compact=True).encode()
    assert entry["output_digest"] == "sha256:" + sha256(frozen).hexdigest()
    filename = tmp_path / "frozen.geo.json"
    filename.write_bytes(frozen)
    for source in fork_archives[0].values():
        source.unlink()
    restored, (record,) = run(
        [{"geography": {"file": filename}}], steps={"geography": geography}
    )
    assert model_document(restored) == model_document(model)
    assert record["input_digests"] == {"file": entry["output_digest"]}


def test_the_source_of_a_map_stays_through_a_file_and_the_steps_after_it(
    fork_archives, tmp_path
):
    filename = tmp_path / "saved.geo.yaml"
    filename.write_text(write_model(generate(fork_archives[0])[0]), encoding="utf-8")
    model, _ = run(
        [
            {"geography": {"file": filename}},
            {"sites": {"pops": 2, "dc_at": []}},
            {
                "site_links": {
                    "intra_metro": 100,
                    "dc_to_pop": 100,
                    "inter_metro_corridor": 100,
                }
            },
        ],
        steps={"geography": geography, "sites": sites, "site_links": site_links},
    )
    assert {
        name: record["attrs"]["data_source"]
        for name, record in model_document(model)["physical"].items()
        if "data_source" in record.get("attrs", {})
    } == dict.fromkeys(
        ("metro-a-010", "metro-b-005", "metro-c-030"), "U.S. Census Bureau, TIGER/Line"
    )


def test_census_document_bytes_ignore_discovery_order(fork_archives, monkeypatch):
    archives, _ = fork_archives
    first, _ = generate(archives)
    for key, path in archives.items():
        path.write_bytes(key.encode())

    discover = pipeline._build_corridor_routes

    def reversed_discovery(**kwargs):
        graph, metros = discover(**kwargs)
        routes = graph.graph["corridor_paths"]
        graph.graph["corridor_paths"] = dict(reversed(routes.items()))
        return graph, list(reversed(metros))

    monkeypatch.setattr(pipeline, "_build_corridor_routes", reversed_discovery)
    second, _ = generate(archives)
    assert write_model(first) == write_model(second)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"build": {}}, "settings: Additional properties"),
        ({"projection": {"target_crs": "EPSG:4326"}}, "projected CRS with metre units"),
        (
            {"clustering": {"export_clusters": True}},
            "settings.clustering: Additional properties",
        ),
        (
            {"corridors": {"risk_groups": {}}},
            "settings.corridors: Additional properties",
        ),
        ({"corridors": {"k_nearest": 0}}, "settings.corridors.k_nearest: 0 is less"),
        (
            {"clustering": {"metro_clusters": 0}},
            r"settings.clustering.metro_clusters: 0 is less than the minimum of 2",
        ),
        (
            {"clustering": {"metro_clusters": 1}},
            r"settings.clustering.metro_clusters: 1 is less than the minimum of 2",
        ),
        (
            {"highway_processing": {"snap_precision": 0}},
            r"settings.highway_processing.snap_precision: 0 is less than or equal",
        ),
        (
            {"highway_processing": {"snap_precision_m": 10}},
            r"settings.highway_processing: Additional properties.*snap_precision_m",
        ),
        (
            {"clustering": {"exclude_metro_clusters": ["Pine", "["]}},
            r"settings.clustering.exclude_metro_clusters: '\[' is not a regular "
            r"expression: unterminated character set at position 0",
        ),
        (
            {"clustering": {"override_metro_clusters": ["(Pine"]}},
            r"settings.clustering.override_metro_clusters: '\(Pine' is not a regular "
            r"expression: missing \), unterminated subpattern at position 0",
        ),
    ],
)
def test_census_refuses_invalid_settings_before_processing(
    fork_archives, settings, message
):
    archives, staged = fork_archives
    with pytest.raises(ValueError, match=message):
        generate(archives, settings=settings)
    assert staged == []
    assert generated_physical(archives)


@pytest.mark.parametrize(
    ("section", "setting", "valid"),
    [
        ("corridors", "k_paths", 1),
        ("corridors", "k_nearest", 1),
        ("clustering", "metro_clusters", 3),
        ("clustering", "coordinate_precision", 1),
        ("clustering", "area_precision", 1),
        ("validation", "max_degree_threshold", 4),
        ("validation", "high_degree_warning", 1),
    ],
)
def test_census_integer_controls_require_integers(
    fork_archives, section, setting, valid
):
    archives, staged = fork_archives
    for bad in (1.0, 1.5, True):
        with pytest.raises(ValueError) as error:
            generate(archives, settings={section: {setting: bad}})
        assert str(error.value) == (
            f"settings.{section}.{setting}: {bad!r} is not of type 'integer'"
        )
        assert staged == []
    assert generated_physical(archives, settings={section: {setting: valid}})


@pytest.mark.parametrize("alias", [False, True])
def test_census_rescales_settings_and_output_in_model_length_units(
    road_archives, alias
):
    a, b, c = (0, 0), (100, 20), (200, 0)
    archives = road_archives({"A": a, "B": b, "C": c}, [[a, (100, 0), c]])
    settings = {
        "clustering": {
            "metro_clusters": 3,
            "max_uac_radius": 0.003,
            "area_precision": 5,
        },
        "highway_processing": {"snap_precision": 0.01},
        "corridors": {"max_edge": 0.2, "max_corridor_distance": 0.2},
        "validation": {"max_metro_highway_distance": 0.05},
    }
    km = model_document(generate(archives, settings=settings)[0])
    metres = model_document(
        generate(
            archives,
            start={"units": {"length": "$u"}, "vars": {"u": "m"}}
            if alias
            else {"units": {"length": "m"}},
            settings={
                group: {
                    name: value
                    if name in {"area_precision", "metro_clusters"}
                    else 1000 * value
                    for name, value in section.items()
                }
                for group, section in settings.items()
            },
        )[0]
    )
    assert {
        place["attrs"]["radius"]
        for place in metres["physical"].values()
        if place.get("attrs", {}).get("kind") == "metro"
    } == {3}
    assert {
        place["length"]
        for place in metres["physical"].values()
        if place.get("attrs", {}).get("kind") == "access"
    } == {3, 17}
    assert metres["physical"].keys() == km["physical"].keys()
    for name, place in metres["physical"].items():
        expected = deepcopy(km["physical"][name])
        if "length" in expected:
            expected["length"] *= 1000
        if "radius" in expected.get("attrs", {}):
            expected["attrs"]["radius"] *= 1000
        assert place == expected


@pytest.mark.parametrize(
    ("unit", "start"),
    [
        ("km", {}),
        ("m", {"units": {"length": "m"}}),
        ("m", {"units": {"length": "$measure"}, "vars": {"measure": "m"}}),
    ],
)
@pytest.mark.parametrize(
    ("vertices", "branch", "snap", "km_lengths", "metre_lengths", "total_km", "metric"),
    [
        (
            [0, 1860, 10000],
            True,
            None,
            [0.02, 0.02, 1.84, 8.12],
            [20, 20, 1840, 8120],
            10,
            10,
        ),
        ([0, 330, 890, 1000], False, None, [0.02, 0.02, 0.96], [20, 20, 960], 1, 1),
        (
            [0, 1000.0004],
            False,
            {"km": 0.0000001, "m": 0.0001},
            [0.02, 0.02, 0.9600004],
            [20, 20, 960.0004],
            Fraction(2500001, 2500000),
            2,
        ),
    ],
)
def test_census_exact_lengths_and_link_metrics(
    road_archives,
    tmp_path,
    unit,
    start,
    vertices,
    branch,
    snap,
    km_lengths,
    metre_lengths,
    total_km,
    metric,
):
    a, b = (vertices[0], 0), (vertices[-1], 0)
    roads = [[(x, 0) for x in vertices]]
    if branch:
        middle = vertices[1]
        roads.append([(middle, 0), (middle, 50)])
    archives = road_archives({"A": a, "B": b}, roads)
    settings = {"clustering": {"metro_clusters": 2, "coordinate_precision": 6}}
    if snap is not None:
        settings["highway_processing"] = {"snap_precision": snap[unit]}
    census, _ = generate(archives, start=start, settings=settings)
    physical = model_document(census)["physical"]
    (name,) = (key for key, row in physical.items() if "segments" in row)
    assert sorted(physical[part]["length"] for part in physical[name]["segments"]) == (
        metre_lengths if unit == "m" else km_lengths
    )
    saved = tmp_path / "resolved.geo.yaml"
    saved.write_text(
        write_model(build_model({"units": {"length": unit}, "physical": physical})),
        encoding="utf-8",
    )
    built, _ = run(
        [
            {"geo": {"file": saved}},
            {"sites": {"pops": 1, "dc_at": []}},
            {
                "site_links": {
                    "intra_metro": 1,
                    "dc_to_pop": 1,
                    "inter_metro_corridor": 1,
                }
            },
        ],
        start=build_model(start),
        steps={"geo": geography, "sites": sites, "site_links": site_links},
    )
    assert built.physical.effective("length").value.decode(
        built.physical.rows(name)
    ) == [total_km * (1000 if unit == "m" else 1)]
    assert built.links.effective("metric").value.decode(range(len(built.links))) == [
        metric
    ]


def test_census_distance_limits_leave_the_metros_connected(fork_archives):
    archives, _ = fork_archives
    unlimited, _ = generate(archives)
    for key, path in archives.items():
        path.write_bytes(key.encode())
    # No pair is within either limit; the joins and bypasses ignore them.
    limited, _ = generate(
        archives,
        settings={"corridors": {"max_edge": 0, "max_corridor_distance": 0}},
    )
    assert model_document(limited) == model_document(unlimited)
    physical = model_document(limited)["physical"]
    assert sum("segments" in row for row in physical.values()) == 3


def test_census_only_keeps_road_segments_used_by_routes(supply):
    places = {"010": ("a", (-3000.0, 0.0)), "030": ("c", (10000.0, 10000.0))}
    x, y, b = (0.0, 0.0), (10000.0, 0.0), (40000.0, 0.0)
    physical = generated_physical(
        supply(places, [(x, y, 10), (y, b, 30), (y, places["030"][1], 10)])
    )
    assert sorted(
        row["length"]
        for row in physical.values()
        if row.get("attrs", {}).get("kind") == "segment"
    ) == [1, 9, 10]
    assert [name for name, row in physical.items() if "segments" in row] == [
        "corridor-010-030-0"
    ]
    assert {name for name, row in physical.items() if "ends" not in row} == {
        "metro-a-010",
        "metro-c-030",
        "junction-1",
        "junction-2",
        "boundary-3-1",
        "boundary-1-1",
    }


RING = [
    ((0.0, 0.0), (1000.0, 0.0), 1),
    ((1000.0, 0.0), (2000.0, 0.0), 1),
    ((2000.0, 0.0), (0.0, 0.0), 1),
]


def test_census_refuses_a_metro_far_from_the_kept_roads(supply):
    places = {
        "1": ("west", (0.0, 0.0)),
        "2": ("east", (1000.0, 0.0)),
        "3": ("island", (100000.0, 0.0)),
    }
    # The island metro stands on a road, but on the shorter of two road pieces.
    roads = [*RING, ((100000.0, 0.0), (101000.0, 0.0), 1)]
    with pytest.raises(ValueError) as error:
        generate(supply(places, roads))
    assert str(error.value).startswith(
        "too far from the largest connected road network: island (98 km; a road "
        "0 km away is not connected to it). "
    )
    physical = generated_physical(
        supply(places, roads),
        settings={"validation": {"max_metro_highway_distance": 98}},
    )
    outer, inner = (
        row for row in physical.values() if row.get("attrs", {}).get("kind") == "access"
    )
    assert outer["length"] == 97 and "metros" not in outer["attrs"]
    assert inner["length"] == 1 and "metro-island-3" in inner["ends"]
    assert sum("segments" in row for row in physical.values()) == 3


def test_census_says_how_to_go_on_without_the_far_cities(road_archives):
    # C stands on a road of its own. D has no road that is nearer than that one.
    archives = road_archives(
        {"A": (0, 0), "B": (1000, 0), "C": (10000, 0), "D (E.)": (20000, 0)},
        [[(0, 0), (1000, 0)], [(10000, 0), (10500, 0)]],
    )
    near = {"validation": {"max_metro_highway_distance": 1}}
    far = {"clustering": {"metro_clusters": 4}} | near
    with pytest.raises(ValueError) as error:
        generate(archives, settings=far)
    assert str(error.value) == (
        "too far from the largest connected road network: C (9 km; a road 0 km "
        "away is not connected to it), D (E.) (19 km; a road 9.5 km away is not "
        "connected to it). validation.max_metro_highway_distance allows 1 km. "
        "Leave cities out with clustering.exclude_metro_clusters: "
        r"['^C$', '^D \(E\.\)$'], or choose the cities with "
        "clustering.override_metro_clusters. To keep a city, raise "
        "validation.max_metro_highway_distance (in the length unit of the model), "
        "which gives it a straight access fibre of that length, or read a road file "
        "that connects its roads"
    )
    # The patterns of the message work as they stand.
    without = {
        "clustering": {
            "metro_clusters": 2,
            "exclude_metro_clusters": ["^C$", r"^D \(E\.\)$"],
        }
    }
    physical = generated_physical(archives, settings=without)
    metros = [n for n, r in physical.items() if r.get("attrs", {}).get("radius")]
    assert metros == ["metro-a-A", "metro-b-B"]


def test_census_secondary_roads_connect_a_city(road_archives):
    places = {"A": (0, 0), "B": (1000, 0), "C": (50000, 0)}
    roads = [
        [(0, 0), (1000, 0)],
        [(49000, 0), (50000, 0)],
        [(1000, 0), (49000, 0)],
    ]
    settings = {"clustering": {"metro_clusters": 3}}
    with pytest.raises(ValueError, match="too far from the largest"):
        generate(road_archives(places, roads[:2]), settings=settings)
    archives = road_archives(places, roads, ["S1100", "S1100", "S1200"])
    physical = generated_physical(archives, settings=settings)
    assert sum("segments" in row for row in physical.values()) == 3


def test_census_refuses_a_written_road_class_without_roads(road_archives):
    places = {"A": (0, 0), "B": (1000, 0)}
    roads = [[(0, 0), (1000, 0)], [(0, 0), (0, 500)]]
    archives = road_archives(places, roads, ["S1100", "S1630"])

    def settings(**roads):
        return {"clustering": {"metro_clusters": 2}, "highway_processing": roads}

    for classes, unmatched in (
        (["S1100", "S1200"], "'S1200' matches"),
        (["S1100", "S1100, S1200"], "'S1100, S1200' matches"),
        (["s1100", "S1100", "x"], "'s1100', 'x' match"),
        (["S1200"], "'S1200' matches"),
    ):
        with pytest.raises(ValueError) as error:
            generate(archives, settings=settings(highway_classes=classes))
        assert str(error.value) == (
            f"settings.highway_processing.highway_classes: {unmatched} no road in "
            "the archive, which has the classes S1100, S1630"
        )
    # Of the default classes, an archive of primary roads has only the first.
    assert generated_physical(archives, settings=settings()) == generated_physical(
        archives, settings=settings(highway_classes=["S1100"])
    )


def test_census_refuses_two_metros_on_one_anchor(supply):
    places = {
        "7": ("upper", (100.0, 100.0)),
        "3": ("lower", (-100.0, -50.0)),
        "5": ("east", (2000.0, 0.0)),
    }
    with pytest.raises(ValueError) as error:
        generate(supply(places, RING))
    assert str(error.value) == (
        "Metros lower (ID 3) and upper (ID 7) have the same nearest road node "
        "(0.0, 0.0)"
    )
    places["3"] = ("lower", (1100.0, -50.0))
    physical = generated_physical(supply(places, RING))
    assert sum("segments" in row for row in physical.values()) == 3


STAR = {"A": (300, 0), "B": (0, 300), "C": (-300, 0), "D": (0, -300)}
# Arm A of the star, drawn without and with a vertex on the way.
ARM_A = [[(0, 0), (300, 0)], [(0, 0), (100, 0), (300, 0)]]
EVERY_PAIR = ["AB", "AC", "AD", "BC", "BD", "CD"]


def star(road_archives, arm_a, d=STAR["D"]):
    """Four straight arms from one vertex to the metros; arm D may be longer."""
    places = {**STAR, "D": d}
    return road_archives(places, [arm_a, *([(0, 0), places[m]] for m in "BCD")])


def chosen_pairs(archives, *, length_unit="km", **corridors):
    settings = {"clustering": {"metro_clusters": 4}, "corridors": corridors}
    start = {"units": {"length": length_unit}}
    physical = generated_physical(archives, settings=settings, start=start)
    return sorted(
        "".join(sorted(end.rsplit("-", 1)[1] for end in row["ends"]))
        for row in physical.values()
        if "segments" in row
    )


@pytest.mark.parametrize("arm_a", ARM_A)
def test_census_equal_road_distances_fall_to_metro_codes(road_archives, arm_a):
    # Every two metros are 600 m apart by road. With no nearest pair, A
    # reaches the others, B-C and B-D close two rings, and C-D finds no cut.
    pairs = chosen_pairs(star(road_archives, arm_a), max_edge=0)
    assert pairs == ["AB", "AC", "AD", "BC", "BD"]


@pytest.mark.parametrize("arm_a", ARM_A)
def test_census_road_limit_includes_a_pair_exactly_at_it(road_archives, arm_a):
    pairs = chosen_pairs(star(road_archives, arm_a), max_corridor_distance=0.6)
    assert pairs == EVERY_PAIR


@pytest.mark.parametrize("limit_km", [1e308, sys.float_info.max])
def test_census_road_limit_above_every_route_changes_nothing(road_archives, limit_km):
    archives = star(road_archives, ARM_A[0])
    pairs = chosen_pairs(archives, max_corridor_distance=limit_km)
    assert pairs == chosen_pairs(archives) == EVERY_PAIR


@pytest.mark.parametrize("arm_a", ARM_A)
@pytest.mark.parametrize(
    ("length_unit", "lower", "upper"), [("km", 0.6, 0.61), ("m", 600, 610)]
)
def test_census_road_limit_excludes_longer_pairs_from_the_nearest_step(
    road_archives, arm_a, length_unit, lower, upper
):
    # A 310 m arm puts D's three pairs 10 m beyond the limit. The nearest step
    # proposes none of them, and the scan needs only two to reach D twice.
    longer = star(road_archives, arm_a, d=(0, -310))
    assert chosen_pairs(
        longer, length_unit=length_unit, max_corridor_distance=lower
    ) == [
        "AB",
        "AC",
        "AD",
        "BC",
        "BD",
    ]
    assert (
        chosen_pairs(longer, length_unit=length_unit, max_corridor_distance=upper)
        == EVERY_PAIR
    )


@pytest.mark.parametrize(("length_unit", "limit"), [("km", 0.5), ("m", 500)])
def test_census_straight_line_limit_excludes_longer_pairs(
    road_archives, length_unit, limit
):
    # Adjacent metros are about 424 m apart. Opposite metros are 600 m apart.
    archives = star(road_archives, ARM_A[0])
    assert chosen_pairs(archives, length_unit=length_unit, max_edge=limit) == [
        "AB",
        "AD",
        "BC",
        "CD",
    ]
    assert chosen_pairs(archives, length_unit=length_unit) == EVERY_PAIR


@pytest.mark.parametrize(("length_unit", "scale"), [("km", 1), ("m", 1000)])
def test_census_metro_highway_limit_binds_in_model_units(
    road_archives, length_unit, scale
):
    archives = road_archives({"A": (0, 40), "B": (300, 0)}, [[(0, 0), (300, 0)]])
    start = {"units": {"length": length_unit}}
    settings = {"clustering": {"metro_clusters": 2}}
    with pytest.raises(
        ValueError,
        match=r"A \(0\.04 km\)\..*max_metro_highway_distance allows 0\.03 km",
    ):
        generate(
            archives,
            start=start,
            settings=settings
            | {"validation": {"max_metro_highway_distance": 0.03 * scale}},
        )
    physical = generated_physical(
        archives,
        start=start,
        settings=settings
        | {"validation": {"max_metro_highway_distance": 0.05 * scale}},
    )
    first, second = (
        row for row in physical.values() if row.get("attrs", {}).get("kind") == "access"
    )
    assert first["length"] == second["length"] == 0.02 * scale


def test_census_default_snap_grid_joins_road_vertices(road_archives):
    # The middle endpoints are 4 m apart and both snap to (150, 0) on a 10 m grid.
    archives = road_archives(
        {"A": (0, 0), "B": (300, 0)},
        [[(0, 0), (150, 2)], [(150, -2), (300, 0)]],
    )
    physical = generated_physical(
        archives, settings={"clustering": {"metro_clusters": 2}}
    )
    (corridor,) = (row for row in physical.values() if "segments" in row)
    assert corridor["ends"] == ["metro-a-A", "metro-b-B"]
    assert [physical[name]["length"] for name in corridor["segments"]] == [
        0.02,
        0.26,
        0.02,
    ]


@pytest.mark.parametrize(
    ("east", "kept"),
    [
        ([(20000, 0), (20300, 0)], "west"),
        ([(20000, 0), (20100, 0), (20300, 0)], "west"),
        ([(20000, 0), (20310, 0)], "east"),
        ([(20000, 0), (20100, 0), (20310, 0)], "east"),
    ],
)
def test_census_kept_roads_do_not_depend_on_road_vertices(road_archives, east, kept):
    # Both metros stand on the western 300 m road. An eastern road of the same
    # length loses the tie to it, with or without a vertex on the way. Only a
    # longer eastern road is kept, 20 km from the metros.
    archives = road_archives({"A": (0, 0), "B": (300, 0)}, [[(0, 0), (300, 0)], east])
    settings = {"clustering": {"metro_clusters": 2}}
    if kept == "west":
        physical = generated_physical(archives, settings=settings)
        (corridor,) = (row for row in physical.values() if "segments" in row)
        assert [physical[name]["length"] for name in corridor["segments"]] == [
            0.02,
            0.26,
            0.02,
        ]
    else:
        with pytest.raises(ValueError, match="too far from the largest connected road"):
            generate(archives, settings=settings)


def test_census_refuses_a_single_metro(supply):
    places = {"1": ("west", (0.0, 0.0))}
    with pytest.raises(ValueError, match="At least two metros are required"):
        generate(supply(places, RING))
    places["2"] = ("east", (2000.0, 0.0))
    physical = generated_physical(supply(places, RING))
    assert sum("segments" in row for row in physical.values()) == 1


def test_census_repeats_the_same_document(fork_archives):
    archives, _ = fork_archives
    first, (entry,) = generate(archives)
    for key, path in archives.items():
        path.write_bytes(key.encode())
    second, (again,) = generate(archives)
    assert write_model(first) == write_model(second)
    assert entry["output_digest"] == again["output_digest"]


def test_census_radius_reaches_each_generated_cable(fork_archives):
    geography_model, _ = generate(fork_archives[0])
    model, _ = run(
        [
            {"sites": {"pops": 2, "dc_at": ["metro-a-010"]}},
            {
                "site_links": {
                    "intra_metro": 1600,
                    "dc_to_pop": 1600,
                    "inter_metro_corridor": 800,
                }
            },
        ],
        steps={"sites": sites, "site_links": site_links},
        start=geography_model,
    )
    local = {
        tuple(link["ends"]): link["metric"]
        for link in model_document(model)["network"]["links"].values()
        if link["attrs"]["kind"] != "inter_metro_corridor"
    }
    # For radii 43.9, 5 and 10, the PoPs are half a circumference apart.
    assert local == {
        ("/metro-a-010/pop[1]", "/metro-a-010/pop[2]"): 138,
        ("/metro-a-010/dc", "/metro-a-010/pop[1]"): 1,
        ("/metro-a-010/dc", "/metro-a-010/pop[2]"): 138,
        ("/metro-b-005/pop[1]", "/metro-b-005/pop[2]"): 16,
        ("/metro-c-030/pop[1]", "/metro-c-030/pop[2]"): 32,
    }


def test_census_splits_shared_road_along_its_shape_in_both_directions():
    a, b = (-4000.0, 0.0), (4000.0, 0.0)
    bend = (0.0, 3000.0)
    graph = nx.Graph()
    for end in (a, b):
        graph.add_edge(end, bend, length=5, road_weight=5_000_000)
    graph = pipeline._contract_degree2_chains(graph, {a, b})
    metros = [
        MetroCluster("1", "a", "a", a, 1),
        MetroCluster("2", "b", "b", b, 2),
        MetroCluster("3", "c", "c", bend, 1),
        MetroCluster("4", "d", "d", (0.0, 0.0), 1),
    ]
    physical = _physical(
        graph,
        metros,
        {("1", "2", 0): [(a, b)], ("2", "1", 0): [(b, a)]},
        "EPSG:5070",
        units_per_kilometre=1,
    )
    route = physical["corridor-1-2-0"]["segments"]
    assert physical["corridor-2-1-0"]["segments"] == route[::-1]
    assert [
        (physical[k]["length"], physical[k]["attrs"].get("metros")) for k in route
    ] == [
        (1, ["metro-a-1"]),
        (3, None),
        (2, ["metro-c-3"]),
        (2, None),
        (2, ["metro-b-2"]),
    ]
    build_model({"physical": physical})


def test_crossing_overlapping_circles_with_both_ends_outside():
    a, b = (0.0, 0.0), (10000.0, 0.0)
    graph = nx.Graph()
    graph.add_edge(a, b, segment_id="road", length_parts=(10.0,))
    metros = [
        MetroCluster("1", "a", "a", a, 0),
        MetroCluster("2", "b", "b", b, 0),
        MetroCluster("3", "west", "west", (4000.0, 0.0), 2),
        MetroCluster("4", "east", "east", (6000.0, 0.0), 2),
        MetroCluster("5", "tangent", "tangent", (5000.0, 1000.0), 1),
    ]
    physical = _physical(
        graph, metros, {("1", "2", 0): [(a, b)]}, "EPSG:5070", units_per_kilometre=1000
    )
    route = physical["corridor-1-2-0"]["segments"]
    west, east = "metro-west-3", "metro-east-4"
    assert [physical[k]["length"] for k in route] == [2000] * 5
    assert [physical[k]["attrs"].get("metros") for k in route] == [
        None,
        [west],
        [east, west],
        [east],
        None,
    ]


def _road_map(roads, metros, routes, **options):
    """Write the map of roads given as lists of points, one kilometre each 1000 m."""
    graph = nx.Graph()
    for road in roads:
        for u, v in pairwise(road):
            number = str(graph.number_of_edges())
            graph.add_edge(u, v, segment_id=number, length_parts=(dist(u, v) / 1e3,))
    clusters = [MetroCluster(str(i), *metro) for i, metro in enumerate(metros, 1)]
    paths = {
        (str(a), str(b), 0): list(pairwise(route)) for (a, b), route in routes.items()
    }
    return _physical(
        graph, clusters, paths, "EPSG:5070", units_per_kilometre=1, **options
    )


def _line(*xs, y=0.0):
    return [(1000.0 * x, y) for x in xs]


def _metro(name, point, radius=0):
    return name, name, point, radius


def _ground(physical, longer_than=0):
    """The length of each corridor in each set of cities, and its delay in ms.

    Segments up to a length have twice the delay per kilometre.
    """
    ground = {}
    lengths = [row["length"] for row in physical.values() if "length" in row]
    for name, row in physical.items():
        if "segments" not in row:
            continue
        place, end = row["ends"]
        for part in row["segments"]:
            segment = physical[part]
            assert place in segment["ends"]
            (place,) = set(segment["ends"]) - {place}
            key = name, tuple(segment["attrs"].get("metros", ()))
            ground[key] = ground.get(key, 0) + segment["length"]
        assert place == end
        linked = build_model(
            {
                "units": {"time": "ms"},
                "physical": physical,
                "network": {
                    "nodes": {
                        node: {"location": at}
                        for node, at in zip("AB", row["ends"], strict=True)
                    },
                    "links": {"w": {"ends": ["A", "B"], "via": name, "capacity": 1}},
                },
                "domains": {
                    "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}
                },
                "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
                "questions": {"q": {"type": "placement", "demands": "d"}},
                "rules": [
                    {
                        "physical": {
                            "physical": "**",
                            "match": {"attrs.kind": "segment"},
                        },
                        "match": {"length": {sign: longer_than}},
                        "set": {"delay_per_length": delay},
                    }
                    for sign, delay, found in (
                        (">", 0.005, max(lengths) > longer_than),
                        ("<=", 0.01, min(lengths) <= longer_than),
                    )
                    if found
                ],
            }
        )
        delay = ask(linked, "q").network.require_delay()
        ground[name, "delay"] = delay.from_a.value_at(0), delay.from_b.value_at(0)
    return ground


def _places(physical):
    return {name: row for name, row in physical.items() if row and "ends" not in row}


def test_joined_segments_keep_length_delay_cities_and_shape():
    # One road goes 12 km east. City M covers 3 to 7 km, and a second road to
    # C leaves at 9 km. The road to C has a bend of 3 km at (9, 3).
    main = _line(0, 1, 2, 4, 5, 6, 8, 9, 10, 11, 12)
    side = [(9000.0, 0.0), (9000.0, 1000.0), (9000.0, 3000.0)]
    side += [(8000.0, 3000.0), (6000.0, 3000.0)]
    metros = [
        _metro("a", main[0]),
        _metro("b", main[-1]),
        _metro("c", side[-1]),
        _metro("m", (5000.0, 0.0), 2),
    ]
    routes = {(1, 2): main, (3, 1): side[::-1] + main[:7][::-1]}
    separate = _road_map([main, side], metros, routes)
    joined = _road_map([main, side], metros, routes, max_joined_length=Fraction(100))

    assert _ground(joined) == _ground(separate)
    # A rule can tell joined parts apart by length, and then the delay changes.
    delay = "corridor-1-2-0", "delay"
    assert (
        _ground(joined, longer_than=1)[delay] != _ground(separate, longer_than=1)[delay]
    )
    # Other than that, only names and ends differ.
    for row in separate.values():
        if "length" in row:
            assert row.keys() == {"ends", "length", "attrs"}
            assert row["attrs"].keys() <= {"kind", "metros"}
    assert _ground(joined)["corridor-1-2-0", ("metro-m-4",)] == 4
    # Every place has coordinates, and those left are still on the road.
    assert {} not in [*separate.values(), *joined.values()]
    ends = {end for row in joined.values() if "length" in row for end in row["ends"]}
    assert ends == _places(joined).keys() < _places(separate).keys()
    # The fork and the bend stay, so a map shows the same roads.
    points = sorted({*main, *side} - {metro[2] for metro in metros})
    for corner in ((9000.0, 0.0), (9000.0, 3000.0)):
        assert f"junction-{points.index(corner) + 1}" in joined
    for name in separate.keys() & joined.keys():
        assert separate[name] == joined[name] or "segments" in separate[name]
    lengths = [joined[part]["length"] for part in joined["corridor-1-2-0"]["segments"]]
    assert len(lengths) < len(separate["corridor-1-2-0"]["segments"])
    assert sum(lengths) == 12
    build_model({"physical": joined})


def test_a_joined_segment_has_at_most_the_stated_length():
    road = _line(0, 1, 2, 3, 8, 9, 10, 11)
    metros = [_metro("a", road[0]), _metro("b", road[-1])]

    def lengths(**options):
        physical = _road_map([road], metros, {(1, 2): road}, **options)
        parts = physical["corridor-1-2-0"]["segments"]
        return [physical[part]["length"] for part in parts]

    assert lengths() == [1, 1, 1, 5, 1, 1, 1]
    assert lengths(max_joined_length=Fraction(2)) == [2, 1, 5, 2, 1]
    assert lengths(max_joined_length=Fraction(3)) == [3, 5, 3]
    assert lengths(max_joined_length=Fraction(11)) == [11]
    # The road edge of 5 km is longer than the limit and stays as it is.
    assert lengths(max_joined_length=Fraction(1, 2)) == [1, 1, 1, 5, 1, 1, 1]


@pytest.mark.parametrize("limit", [9, 13, 17, 100])
def test_a_joined_segment_is_within_the_stated_distance_of_its_road(limit):
    from pyproj import Geod, Transformer

    # Each corner is 450 m from the middle line and about 900 m from its neighbours.
    # A segment that ends at the length limit begins its great circle at a corner.
    offsets = (0, 450, -450, 450, -450, 0)
    road = [(4000.0 * i, float(y)) for i, y in enumerate(offsets)]
    metros = [_metro("a", road[0]), _metro("b", road[-1])]
    joined = _road_map(
        [road], metros, {(1, 2): road}, max_joined_length=Fraction(limit)
    )
    degrees_of = Transformer.from_crs("EPSG:5070", "EPSG:4326", always_xy=True)
    true = [degrees_of.transform(*point) for point in road]
    passed = [0.0]
    for u, v in pairwise(road):
        passed.append(passed[-1] + dist(u, v) / 1000)
    sphere = Geod(ellps="sphere")
    start, place = 0.0, "metro-a-1"
    for part in joined["corridor-1-2-0"]["segments"]:
        row = joined[part]
        assert row["length"] <= limit
        (end,) = set(row["ends"]) - {place}
        ends = [joined[one]["attrs"] for one in (place, end)]
        (lon, lat), (to_lon, to_lat) = ((one["lon"], one["lat"]) for one in ends)
        azimuth, _, arc = sphere.inv(lon, lat, to_lon, to_lat)
        for point, distance in zip(true, passed, strict=True):
            share = (distance - start) / row["length"]
            if 0 < share < 1:
                shown = sphere.fwd(lon, lat, azimuth, arc * share)[:2]
                assert sphere.inv(*shown, *point)[2] <= 501
        start, place = start + row["length"], end
    assert place == "metro-b-2"


def test_segments_do_not_join_across_the_edge_of_a_city():
    # The circle around M passes exactly through the junctions at 1 and 3 km.
    road = _line(0, 0.5, 1, 1.5, 2.5, 3, 3.5, 4)
    metros = [
        _metro("a", road[0]),
        _metro("b", road[-1]),
        _metro("m", (2000.0, 0.0), 1),
    ]
    physical = _road_map(
        [road], metros, {(1, 2): road}, max_joined_length=Fraction(100)
    )
    parts = [physical[part] for part in physical["corridor-1-2-0"]["segments"]]
    assert [(part["length"], part["attrs"].get("metros")) for part in parts] == [
        (1, None),
        (2, ["metro-m-3"]),
        (1, None),
    ]


LINKS = (("ab", 2), ("ac", 3))


# Road A-B has segments of 1, 1 and 2 km and road A-C one of 4 km. The chances
# that a failure takes down A-B and A-C, before and after joining:
@pytest.mark.parametrize(
    ("law", "separate", "joined"),
    [
        # One cut in proportion to length: the road counts as before.
        ({"any": 1, "weight_by": "length"}, ("1/2", "1/2"), ("1/2", "1/2")),
        # One cut with equal chances: 3 of 4 segments, then 1 of 2.
        ({"any": 1}, ("3/4", "1/4"), ("1/2", "1/2")),
        # Two cuts could both hit A-B: 2 * 1/8 * 3/7 + 2/8 * 2/6 = 4/21.
        ({"any": 2, "weight_by": "length"}, ("1", "17/21"), ("1", "1")),
        # Independent segments: 1 - 0.9**3, then 0.1.
        ({"probability": 0.1}, ("271/1000", "1/10"), ("1/10", "1/10")),
        # One cut per 10 km in 100 s, repaired in 100 s: a segment of L km is
        # down with the chance L / (10 + L). 1 - (10/11)**2 * 10/12 for A-B.
        ({"probability": "steady_state"}, ("113/363", "2/7"), ("2/7", "2/7")),
        # A pool that tells the parts of A-B apart: 2 of 6 km, then 4 of 8.
        (
            {
                "any": 1,
                "weight_by": "length",
                "physical": {"physical": "**", "match": {"attrs.kind": "segment"}},
                "match": {"length": {">": 1}},
            },
            ("1/3", "2/3"),
            ("1/2", "1/2"),
        ),
        # Three cuts on two joined segments.
        ({"any": 3}, ("1", "3/4"), None),
    ],
    ids=[
        "one-by-length",
        "one",
        "two-by-length",
        "independent",
        "steady-state",
        "part-of-the-road",
        "too-few",
    ],
)
def test_joining_changes_every_law_that_counts_segments(law, separate, joined):
    ab, ac = _line(0, 1, 2, 4), _line(0, -4)
    metros = [_metro("a", ab[0]), _metro("b", ab[-1]), _metro("c", ac[-1])]
    kind = {"physical": "**", "match": {"attrs.kind": "segment"}}

    def chances(**options):
        physical = _road_map([ab, ac], metros, {(1, 2): ab, (1, 3): ac}, **options)
        ends = {name: physical[f"corridor-1-{i}-0"]["ends"] for name, i in LINKS}
        model = build_model(
            {
                "physical": physical,
                "network": {
                    "nodes": {
                        "A": {"location": ends["ab"][0]},
                        "B": {"location": ends["ab"][1]},
                        "C": {"location": ends["ac"][1]},
                    },
                    "links": {
                        name: {
                            "ends": ["A", name[1].upper()],
                            "via": f"corridor-1-{i}-0",
                            "capacity": 1,
                        }
                        for name, i in LINKS
                    },
                },
                "domains": {
                    "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}
                },
                "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
                "failures": {"cut": {**kind, **law}},
                "questions": {
                    "q": {"type": "placement", "demands": "d", "failures": "cut"}
                },
                "rules": [
                    {
                        **kind,
                        "set": {
                            "time_to_failure": {
                                "rate": {"events": 1, "length": 10, "duration": 100}
                            },
                            "time_to_repair": {"mean": 100},
                        },
                    }
                ],
            }
        )
        cases = ask(model, "q").studies[0].cases
        lost = dict.fromkeys(("ab", "ac"), Fraction())
        for case, chance in enumerate(cases.chances):
            for link in model.links.address(cases.links.targets_at(case)):
                lost[link] += chance
        return tuple(lost.values())

    assert chances() == tuple(map(Fraction, separate))
    if joined is None:
        with pytest.raises(Refused, match="any"):
            chances(max_joined_length=Fraction(4))
    else:
        assert chances(max_joined_length=Fraction(4)) == tuple(map(Fraction, joined))


@pytest.mark.parametrize(("unit", "scale"), [("km", 1), ("m", 1000)])
def test_census_joins_segments_only_when_the_settings_say_so(supply, unit, scale):
    # A road of 6 km with a dead end at every junction.
    road = _line(0, 1, 2, 3, 4, 5, 6)
    roads = [(u, v, 1) for u, v in pairwise(road)]
    roads += [((x, 0.0), (x, 100.0), 0.1) for x, _ in road[1:-1]]
    archives = supply({"1": ("a", road[0]), "2": ("b", road[-1])}, roads)

    def lengths(**corridors):
        physical = generated_physical(
            archives,
            settings={"corridors": corridors},
            start={"units": {"length": unit}},
        )
        (route,) = (row["segments"] for row in physical.values() if "segments" in row)
        assert sum(physical[part]["length"] for part in route) == 6 * scale
        return [physical[part]["length"] / scale for part in route]

    separate = lengths()
    # Each city has a radius of 1 km, which ends at a junction.
    assert separate == [1] * 6
    assert lengths(max_joined_length=2 * scale) == [1, 2, 2, 1]
    assert lengths(max_joined_length=4 * scale) == [1, 4, 1]


@pytest.mark.parametrize("length", [0, -1, "25", True])
def test_census_refuses_a_joined_length_that_is_not_positive(supply, length):
    places = {"1": ("west", (0.0, 0.0)), "2": ("east", (2000.0, 0.0))}
    with pytest.raises(ValueError, match=r"^settings.corridors.max_joined_length: "):
        generate(
            supply(places, RING),
            settings={"corridors": {"max_joined_length": length}},
        )
