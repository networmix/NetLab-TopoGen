"""Exercise the Census command with local archives and no external data."""

import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import geopandas as gpd
import pytest
from netlab_model import model_document, read_model, select
from shapely.geometry import LineString, box

from netlab_topogen import geography, run

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def archives(tmp_path):
    # The default selects 30 centres. A single road through their centres gives
    # a connected line, with no geographic data or tile server needed.
    xs = [-88 + i * 0.02 for i in range(30)]
    layers = {
        "uac-polygons": gpd.GeoDataFrame(
            {
                "UACE20": [str(i) for i in range(30)],
                "NAME20": [f"City {i}" for i in range(30)],
                "ALAND20": [1_000_000 + i for i in range(30)],
            },
            geometry=[box(x - 0.001, 34.999, x + 0.001, 35.001) for x in xs],
            crs=4326,
        ),
        "tiger-roads": gpd.GeoDataFrame(
            {"MTFCC": ["S1100"]}, geometry=[LineString([(x, 35) for x in xs])], crs=4326
        ),
        "conus-boundary": gpd.GeoDataFrame(
            {"STATEFP": ["01"]},
            geometry=[box(-89, 34, -86, 36)],
            crs=4326,
        ),
    }
    args = []
    for option, frame in layers.items():
        source = tmp_path / f"{option}.geojson"
        frame.to_file(source, driver="GeoJSON")
        archive = source.with_suffix(".zip")
        with ZipFile(archive, "w") as bundle:
            bundle.write(source, source.name)
        args.extend([f"--{option}", str(archive)])
    return args


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "netlab_topogen", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_generate_writes_model_geography(archives, tmp_path):
    output = tmp_path / "geo.yml"
    result = cli("generate", *archives, "-o", str(output))
    assert result.returncode == 0, result.stderr
    model = read_model(output)
    table = model.physical
    cities = select(model, {"physical": "**", "match": {"attrs.kind": "metro"}})
    assert set(table.address(cities.rows)) == {f"metro-city-{i}-{i}" for i in range(30)}
    chains = table.relation("segments")
    ends = table.effective("ends").value
    pairs = {
        frozenset(pair)
        for row in range(len(table))
        if len(chains.targets_at(row))
        for pair in ends.decode([row])
    }
    assert {
        frozenset((f"metro-city-{i}-{i}", f"metro-city-{i + 1}-{i + 1}"))
        for i in range(29)
    } <= pairs

    read, _ = run([{"read": {"file": output}}], steps={"read": geography})
    assert model_document(read)["physical"].keys() == set(table.addresses)


def test_generate_applies_the_settings_file(archives, tmp_path):
    settings = tmp_path / "settings.yml"
    settings.write_text(
        "clustering:\n  metro_clusters: 2\n  override_metro_clusters: ['^City 0$', '^City 1$']\n",
        encoding="utf-8",
    )
    output = tmp_path / "geo.yml"
    result = cli("generate", *archives, "--settings", str(settings), "-o", str(output))
    assert result.returncode == 0, result.stderr
    model = read_model(output)
    cities = select(model, {"physical": "**", "match": {"attrs.kind": "metro"}})
    assert set(model.physical.address(cities.rows)) == {
        "metro-city-0-0",
        "metro-city-1-1",
    }


@pytest.mark.parametrize(
    ("data", "message", "positions"),
    [
        (b"[invalid", "did not find expected", ("1:9",)),
        (b"null", "null states nothing", ("1:1",)),
        (b"[1, 2]", "document must be a map", ("1:1",)),
        (b"false", "document must be a map", ("1:1",)),
        (
            b"clustering: {metro_clusters: 0}",
            "settings.clustering.metro_clusters: 0 is less",
            (),
        ),
        (b"1: 2", "expected a string key, got 1", ("1:4",)),
        (b"no: 1", "YAML", ("1:5",)),
        (b"clustering: {1: 2}", "expected a string key, got 1", ("1:17",)),
        (
            b"clustering: {override_metro_clusters: [2026-12-10]}",
            "unquoted YAML date",
            ("1:40",),
        ),
        (b"corridors: {max_edge: .inf}", "finite number", ("1:23",)),
        (b"corridors: {max_edge: .nan}", "finite number", ("1:23",)),
        (b"\xff", "cannot decode document as UTF-8", ("1:1",)),
        (
            b"clustering:\n  metro_clusters: 3\n  metro_clusters: 7\n",
            "duplicate YAML key 'metro_clusters'",
            ("2:19", "3:19"),
        ),
    ],
)
def test_generate_refuses_bad_settings_without_a_traceback(
    archives, tmp_path, data, message, positions
):
    settings = tmp_path / "settings.yml"
    settings.write_bytes(data)
    output = tmp_path / "geo.yml"
    result = cli("generate", *archives, "--settings", str(settings), "-o", str(output))
    assert result.returncode == 1
    assert result.stderr.startswith("netlab-topogen: ")
    assert message in result.stderr
    for position in positions:
        assert f"{settings}:{position}" in result.stderr
    assert len(result.stderr.splitlines()) == 1
    assert "Traceback" not in result.stderr
    assert not output.exists()


def test_generate_names_the_missing_geography_extra(archives, tmp_path):
    output = tmp_path / "geo.yml"
    script = """
import runpy
import sys

class NoGeoPandas:
    def find_spec(self, name, *_):
        if name == "geopandas":
            raise ModuleNotFoundError("blocked geopandas", name=name)

sys.meta_path.insert(0, NoGeoPandas())
runpy.run_module("netlab_topogen", run_name="__main__", alter_sys=True)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, "generate", *archives, "-o", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 1
    assert result.stderr == (
        "netlab-topogen: Census generation requires the geography extra: "
        "install netlab-topogen[geography]\n"
    )
    assert not output.exists()


@pytest.mark.parametrize(
    ("archive", "label", "parameter"),
    [
        (1, "urban-area", "uac_polygons"),
        (3, "TIGER", "tiger_roads"),
        (5, "boundary", "conus_boundary"),
    ],
)
def test_invalid_input_leaves_existing_output_unchanged(
    archives, tmp_path, archive, label, parameter
):
    output = tmp_path / "geo.yml"
    output.write_text("unchanged", encoding="utf-8")
    Path(archives[archive]).write_bytes(b"not a ZIP")
    result = cli("generate", *archives, "-o", str(output))
    assert result.returncode == 1
    assert (
        result.stderr == f"netlab-topogen: Cannot read {label} ZIP file ({parameter}): "
        "not a readable ZIP archive of a vector layer\n"
    )
    assert output.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("args", [("build",), ("generate", "config.yml")])
def test_scenario_commands_and_config_are_rejected(args):
    result = cli(*args)
    assert result.returncode == 2
    assert "usage: netlab-topogen" in result.stderr
