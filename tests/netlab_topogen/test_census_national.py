"""Opt-in acceptance of the Census documentation examples on the national archives."""

import os
import shlex
import subprocess
import sys
from hashlib import file_digest
from pathlib import Path

import networkx as nx
import pytest
from netlab_model import model_document, read_model, select

import netlab_topogen
from netlab_topogen import geography_from_census, run

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def national_archives():
    source = os.environ.get("TOPOGEN_CENSUS_DATA")
    if source is None:
        pytest.skip(
            "set TOPOGEN_CENSUS_DATA to run the Census examples on the real Census ZIPs"
        )
    data = Path(source).resolve(strict=True)
    verified = set()
    for line in (data / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        expected, filename = line.split()
        with (data / filename).open("rb") as archive:
            assert file_digest(archive, "sha256").hexdigest() == expected, filename
        verified.add(f"sha256:{expected}")
    assert len(verified) == 3
    return data, verified


@pytest.mark.timeout(200)
def test_docs_census_example(tmp_path, monkeypatch, national_archives):
    data, verified = national_archives
    page = ROOT / "docs" / "geography.md"
    section = page.read_text(encoding="utf-8").split(
        "## Generate geography from Census data", 1
    )[1]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    (tmp_path / "data").symlink_to(data, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    namespace = {}
    exec(compile(example, str(page), "exec"), namespace)
    (entry,) = namespace["record"]
    assert set(entry["input_digests"].values()) == verified
    _assert_example_geography(tmp_path / "census.geo.yaml")


@pytest.mark.timeout(200)
def test_docs_census_command(tmp_path, national_archives):
    data, _ = national_archives
    (tmp_path / "data").symlink_to(data, target_is_directory=True)
    section = (
        (ROOT / "docs" / "geography.md")
        .read_text(encoding="utf-8")
        .split("## Download the geographic data", 1)[1]
    )
    settings = section.split("```yaml\n", 1)[1].split("```", 1)[0]
    (tmp_path / "census-settings.yml").write_text(settings, encoding="utf-8")
    command = section.split("```bash\n", 1)[1].split("```", 1)[0]
    executable, *args = shlex.split(command.replace("\\\n", ""))
    source_paths = [str(Path(netlab_topogen.__file__).resolve().parents[1])]
    if inherited := os.environ.get("PYTHONPATH"):
        source_paths.append(inherited)
    result = subprocess.run(
        [Path(sys.executable).with_name(executable), *args],
        cwd=tmp_path,
        # Use the same package as this test, even when running from a source copy.
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(source_paths),
        },
        capture_output=True,
        text=True,
        timeout=170,
    )
    assert result.returncode == 0, result.stderr
    _assert_example_geography(tmp_path / "census.geo.yaml")


@pytest.mark.timeout(200)
def test_national_defaults_survive_any_corridor_loss(national_archives):
    data, _ = national_archives
    model, _ = run(
        [
            {
                "census": {
                    "uac_polygons": data / "tl_2020_us_uac20.zip",
                    "tiger_roads": data / "tl_2024_us_primaryroads.zip",
                    "conus_boundary": data / "cb_2024_us_state_500k.zip",
                }
            }
        ],
        steps={"census": geography_from_census},
    )
    physical = model_document(model)["physical"]
    metros = {
        name
        for name, row in physical.items()
        if row.get("attrs", {}).get("kind") == "metro"
    }
    corridors = [row["ends"] for row in physical.values() if "segments" in row]
    assert len(metros) == 30
    for lost in range(len(corridors) + 1):
        # The last pass removes nothing: the whole network.
        left = nx.Graph(corridors[:lost] + corridors[lost + 1 :])
        left.add_nodes_from(metros)
        assert set(left) == metros
        assert nx.is_connected(left), corridors[lost : lost + 1]


def _assert_example_geography(output):
    model = read_model(output)
    table = model.physical
    cities = select(model, {"physical": "**", "match": {"attrs.kind": "metro"}})
    city_names = set(table.address(cities.rows))
    assert {name.rsplit("-", 1)[0] for name in city_names} == {
        "metro-nashville-davidson",
        "metro-new-orleans",
    }
    assert len(city_names) == 2
    chains = table.relation("segments")
    routes = [row for row in range(len(table)) if len(chains.targets_at(row))]
    assert len(routes) == 1
    assert set(table.effective("ends").value.decode(routes)[0]) == city_names
    assert float(table.effective("length").value.decode(routes)[0]) == pytest.approx(
        870.4566877820631, rel=0, abs=1e-9
    )
