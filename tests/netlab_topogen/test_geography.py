"""Load geography through the recipe and check what the model can read from it."""

from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from json import dumps
from pathlib import Path

import pytest
from netlab_model import Refused, ask, build_model, cause_labels, model_document, select

from netlab_topogen import geography, run

ROOT = Path(__file__).resolve().parents[2]
FORK = b"""\
physical:
  A: {}
  B: {}
  C: {}
  X: {}
  s-ax: {ends: [A, X], length: 10, attrs.kind: segment}
  s-xb: {ends: [X, B], length: 30, attrs: {kind: segment}}
  s-xc: {ends: [X, C], length: 10, attrs.kind: segment}
  ab: {ends: [A, B], segments: [s-ax, s-xb]}
  ac: {ends: [A, C], segments: [s-ax, s-xc]}
"""
SEGMENTS = {"physical": "**", "match": {"attrs.kind": "segment"}}
STEPS = {"geography": geography}


def load(path, *, start=None):
    """Run the geography step on ``path``, from a model built of ``start`` if given."""
    return run(
        [{"geography": {"file": path}}],
        steps=STEPS,
        start=None if start is None else build_model(start),
    )


@pytest.fixture
def fork(tmp_path):
    path = tmp_path / "fork.geo.yaml"
    path.write_bytes(FORK)
    return path


def test_fork_corridor_lengths(fork):
    model, _ = load(fork)
    table = model.physical
    assert table.effective("length").value.decode(table.rows(["ab", "ac"])) == [40, 20]
    document = model_document(model)
    assert document["physical"]["ab"]["segments"] == ["s-ax", "s-xb"]
    assert document["physical"]["ac"]["segments"] == ["s-ax", "s-xc"]


def test_fork_segment_selection(fork):
    model, _ = load(fork)
    rows = select(model, SEGMENTS)
    assert rows.kind == "physical"
    assert model.physical.address(rows.rows) == ["s-ax", "s-xb", "s-xc"]
    assert set(model.physical.addresses) == {
        "A",
        "B",
        "C",
        "X",
        "s-ax",
        "s-xb",
        "s-xc",
        "ab",
        "ac",
    }


def cut_cases(path, corridors):
    geography_model, _ = load(path)
    document = model_document(geography_model)
    physical = document["physical"]
    document.update(
        network={
            "nodes": {name: {"location": name} for name in "ABC"},
            "links": {
                f"l{name}": {
                    "ends": physical[name]["ends"],
                    "via": name,
                    "capacity": 10,
                }
                for name in corridors
            },
        },
        domains={
            "backbone": {
                "nodes": "**",
                "forwarding": {
                    "routing": "centralized_te",
                    "admission": "controlled",
                    "source_allocation": "optimized",
                },
            },
        },
        demands={"d": {"source": "A", "destination": "B", "rate": 1}},
        failures={"cut": {**SEGMENTS, "any": 1, "weight_by": "length"}},
        questions={"q": {"type": "placement", "demands": "**", "failures": ["cut"]}},
    )
    model = build_model(document)
    (study,) = ask(model, "q").studies
    return model, study.cases


def test_toy_segment_chances(tmp_path):
    path = tmp_path / "toy.geo.yaml"
    path.write_text(
        """\
physical:
  A: {}
  B: {}
  C: {}
  X: {}
  s-ax: {ends: [A, X], length: 100, attrs.kind: segment}
  s-xb: {ends: [X, B], length: 300, attrs.kind: segment}
  s-xc: {ends: [X, C], length: 400, attrs.kind: segment}
  s-bc: {ends: [B, C], length: 500, attrs.kind: segment}
  ab: {ends: [A, B], segments: [s-ax, s-xb]}
  ac: {ends: [A, C], segments: [s-ax, s-xc]}
  bc: {ends: [B, C], segments: [s-bc]}
""",
        encoding="utf-8",
    )
    model, cases = cut_cases(path, ("ab", "ac", "bc"))
    assert len(cases.causes) == 5
    assert {
        cause_labels(model, cause): chance
        for cause, chance in zip(cases.causes, cases.chances, strict=True)
    } == {
        (): 0,
        (("cut", "s-ax"),): Fraction(1, 13),
        (("cut", "s-xb"),): Fraction(3, 13),
        (("cut", "s-xc"),): Fraction(4, 13),
        (("cut", "s-bc"),): Fraction(5, 13),
    }


def test_fork_shared_segment_cuts_both_corridors(fork):
    model, cases = cut_cases(fork, ("ab", "ac"))
    assert len(cases.causes) == 4
    actual = {
        cause_labels(model, cause): (
            frozenset(model.links.address(cases.links.targets_at(row))),
            chance,
        )
        for row, (cause, chance) in enumerate(
            zip(cases.causes, cases.chances, strict=True)
        )
    }
    assert actual == {
        (): (set(), 0),
        (("cut", "s-ax"),): ({"lab", "lac"}, Fraction(1, 5)),
        (("cut", "s-xb"),): ({"lab"}, Fraction(3, 5)),
        (("cut", "s-xc"),): ({"lac"}, Fraction(1, 5)),
    }


def test_geography_only_replaces_physical_and_records_exact_input_bytes(tmp_path):
    start = {"physical": {"old": {}}, "network": {"nodes": {"D": {}}}}
    renamed = tmp_path / "renamed"
    source = tmp_path / "original.geo.yaml"
    records = []
    for path, data in (
        (source, b"physical: {A: {}}\n"),
        (renamed, b"physical: {A: {}}\n"),
        (source, b"physical: {A: {}}\n# Comment\n"),
    ):
        path.write_bytes(data)
        model, (entry,) = load(str(path), start=start)
        assert model_document(model) == {
            "physical": {"A": {}},
            "network": {"nodes": {"D": {}}},
        }
        assert entry["name"] == "geography"
        assert entry["parameters"] == {}
        assert entry["input_digests"] == {"file": "sha256:" + sha256(data).hexdigest()}
        assert entry["output_digest"] == (
            "sha256:"
            + sha256(b'{"physical":{"A":{}},"network":{"nodes":{"D":{}}}}').hexdigest()
        )
        records.append(entry)
    assert records[0] == records[1]
    assert records[0]["input_digests"] != records[2]["input_digests"]
    assert start == {"physical": {"old": {}}, "network": {"nodes": {"D": {}}}}


def test_geography_reads_the_snapshot_even_if_the_source_changes(fork, monkeypatch):
    read_bytes = Path.read_bytes
    captured = []

    def replace_after_read(path):
        data = read_bytes(path)
        if path == fork:
            captured.append(data)
            fork.write_bytes(b"physical: {new: {}}\n")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    model, (entry,) = load(fork)
    assert set(model_document(model)["physical"]) == {
        "A",
        "B",
        "C",
        "X",
        "s-ax",
        "s-xb",
        "s-xc",
        "ab",
        "ac",
    }
    assert entry["input_digests"] == {"file": "sha256:" + sha256(FORK).hexdigest()}
    assert captured == [FORK]


@pytest.mark.parametrize(
    ("parameters", "error", "message"),
    [
        ({}, ValueError, "input file parameter 'file' requires a path"),
        (
            {"file": b"physical: {}"},
            ValueError,
            "input file parameter 'file' requires a path",
        ),
        ({"file": "not-found.geo.yaml"}, FileNotFoundError, "not-found.geo.yaml"),
    ],
)
def test_geography_requires_a_readable_file_path(tmp_path, parameters, error, message):
    path = tmp_path / "valid.geo.yaml"
    path.write_bytes(b"physical: {}\n")
    assert model_document(load(path)[0]) == {"physical": {}}
    if isinstance(parameters.get("file"), str):
        parameters = {"file": tmp_path / parameters["file"]}
    with pytest.raises(error) as failure:
        run([{"geography": parameters}], steps=STEPS)
    assert message in str(failure.value)
    assert failure.value.__notes__ == ["recipe[0]['geography']"]


@pytest.mark.parametrize(
    "bad",
    [
        b"{}\n",
        b"units: {}\n",
        b"physical: {}\nnetwork: {}\n",
        b"physical: {}\nvars: {}\n",
    ],
)
def test_geography_file_requires_physical_and_allows_only_units_alongside_it(
    tmp_path, bad
):
    path = tmp_path / "geography"
    path.write_bytes(b"physical: {}\n")
    assert model_document(load(path)[0]) == {"physical": {}}
    path.write_bytes(bad)
    with pytest.raises(ValueError) as error:
        load(path)
    assert str(error.value) == (
        f"{path}: a geography file must contain physical and may also contain units"
    )
    assert error.value.__notes__ == ["recipe[0]['geography']"]


def test_networkx_graph_is_not_a_geography_document(tmp_path):
    path = tmp_path / "graph.json"
    path.write_bytes(b'{"physical":{}}\n')
    assert model_document(load(path)[0]) == {"physical": {}}
    path.write_bytes(
        b'{"directed":false,"multigraph":true,"graph":{},"nodes":[],"links":[]}\n'
    )
    with pytest.raises(Refused) as error:
        load(path)
    assert "undeclared" in str(error.value)
    assert str(path) in str(error.value)
    assert error.value.__notes__ == ["recipe[0]['geography']"]


@pytest.mark.parametrize(
    ("bad", "rule", "message"),
    [
        (b"physical:\n  A: {}\n  A: {}\n", "duplicate-key", "duplicate YAML key 'A'"),
        (
            FORK.replace(b"[s-ax, s-xb]", b"[s-ax, s-xc]"),
            "broken-chain",
            "segments do not chain",
        ),
        (
            FORK.replace(b"[s-ax, s-xb]", b"[s-ax, missing]"),
            "name-does-not-resolve",
            "missing",
        ),
        (FORK.replace(b"length: 10", b"length: -1"), None, "length"),
        (FORK.replace(b"length: 10", b"length: .inf"), None, "finite number"),
    ],
)
def test_geography_preserves_located_model_refusals(tmp_path, fork, bad, rule, message):
    valid, _ = load(fork)
    assert model_document(valid)["physical"]["s-ax"]["length"] == 10
    bad_file = tmp_path / "invalid road file.yml"
    bad_file.write_bytes(bad)
    with pytest.raises(Refused) as error:
        load(bad_file)
    assert message in str(error.value)
    issue = error.value.refusals[0]
    if rule is not None:
        assert issue.rule == rule
    assert issue.places
    assert all(
        place.source == str(bad_file) and place.line > 0 for place in issue.places
    )
    if rule == "duplicate-key":
        assert [(place.line, place.column) for place in issue.places] == [
            (2, 6),
            (3, 6),
        ]
        assert str(error.value) == (
            f"duplicate YAML key 'A' ({bad_file}:2:6, {bad_file}:3:6)"
        )
    assert error.value.__notes__ == ["recipe[0]['geography']"]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            b", attrs.kind: segment}",
            b"}",
            "'s-ax': write attrs.kind: segment or access on a carrier",
        ),
        (
            b"A: {}",
            b"A: {attrs.kind: segment}",
            "'A': only a carrier may have attrs.kind: segment",
        ),
        (
            b"segments: [s-ax, s-xb]}",
            b"segments: [s-ax, s-xb], attrs.kind: segment}",
            "'ab': only a carrier may have attrs.kind: segment",
        ),
        (b"length: 10, ", b"", "'s-ax': write length on a carrier"),
        (
            b"length: 10, attrs.kind: segment",
            b"attrs.kind: access",
            "'s-ax': write length on a carrier",
        ),
        (
            b"A: {}",
            b"A: {attrs.kind: access}",
            "'A': only a carrier may have attrs.kind: access",
        ),
        (
            b"segments: [s-ax, s-xb]}",
            b"segments: [s-ax, s-xb], attrs.kind: access}",
            "'ab': only a carrier may have attrs.kind: access",
        ),
        (
            b"attrs: {kind: segment}",
            b"attrs: {kind: metro}",
            "'s-xb': only a place may have attrs.kind: metro",
        ),
        (
            b"segments: [s-ax, s-xb]}",
            b"segments: [s-ax, s-xb], attrs.kind: metro}",
            "'ab': only a place may have attrs.kind: metro",
        ),
        (
            b"  ac:",
            b"  outer: {ends: [A, B], segments: [ab]}\n  ac:",
            "'outer': 'ab' is not a segment or access carrier",
        ),
    ],
)
def test_geography_rejects_physical_records_outside_its_contract(
    fork, old, new, message
):
    start = {"physical": {"old": {}}}
    before = deepcopy(start)
    assert model_document(load(fork, start=start)[0])["physical"]["A"] == {}
    fork.write_bytes(FORK.replace(old, new, 1))
    with pytest.raises(ValueError) as error:
        load(fork, start=start)
    assert str(error.value) == f"{fork}: {message}"
    assert error.value.__notes__ == ["recipe[0]['geography']"]
    assert start == before


@pytest.mark.parametrize(
    ("source_units", "recipe_units"),
    [
        (b"", {}),
        (b"units: {length: km}\n", {}),
        (b"", {"units": {"length": "km"}}),
        (b"", {"units": {"length": "$u"}, "vars": {"u": "km"}}),
        (b"units: {length: m}\n", {"units": {"length": "$u"}, "vars": {"u": "m"}}),
        (
            b"units: {length: m, rate: Gb/s}\n",
            {"units": {"length": "m", "rate": "Mb/s"}},
        ),
        (b"units: {rate: Gb/s}\n", {"units": {"rate": "Mb/s"}}),
    ],
)
def test_geography_accepts_matching_effective_length_units(
    fork, source_units, recipe_units
):
    fork.write_bytes(source_units + FORK)
    model, (entry,) = load(fork, start=recipe_units)
    document = model_document(model)
    assert {
        key: value for key, value in document.items() if key != "physical"
    } == recipe_units
    physical = model.physical
    assert physical.effective("length").value.decode(physical.rows(["ab"])) == [40]
    assert entry["input_digests"] == {
        "file": "sha256:" + sha256(source_units + FORK).hexdigest()
    }


@pytest.mark.parametrize(
    ("source_units", "recipe_units", "geography_unit", "recipe_unit"),
    [
        (b"units: {length: m}\n", {}, "m", "km"),
        (b"", {"units": {"length": "m"}}, "km", "m"),
        (b"units: {length: km}\n", {"units": {"length": "m"}}, "km", "m"),
        (
            b"units: {length: km}\n",
            {"units": {"length": "$u"}, "vars": {"u": "m"}},
            "km",
            "m",
        ),
        (b"units: {rate: Gb/s}\n", {"units": {"length": "m"}}, "km", "m"),
        (b"units: {length: m}\n", {"units": {"rate": "Mb/s"}}, "m", "km"),
    ],
)
def test_geography_refuses_different_effective_length_units(
    fork, recipe_units, source_units, geography_unit, recipe_unit
):
    fork.write_bytes(b"units: {length: " + recipe_unit.encode() + b"}\n" + FORK)
    valid, _ = load(fork, start=recipe_units)
    assert model_document(valid)["physical"]["s-ax"]["length"] == 10
    fork.write_bytes(source_units + FORK)
    with pytest.raises(ValueError) as error:
        load(fork, start=recipe_units)
    assert str(error.value) == (
        f"{fork}: geography length unit {geography_unit!r} differs "
        f"from recipe length unit {recipe_unit!r}"
    )
    assert error.value.__notes__ == ["recipe[0]['geography']"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("time_to_failure", {"mean": 250, "distribution": "constant"}),
        ("time_to_repair", {"mean": 2**63 + 3, "distribution": "constant"}),
        ("time_to_failure", {"rate": {"events": 1, "length": 1000, "duration": 8760}}),
        ("delay", 2**63 + 1),
        ("delay", 0),
        ("delay_per_length", 0.005),
    ],
)
@pytest.mark.parametrize("inactive", [False, True])
def test_geography_time_units_preserve_physical_declarations(
    tmp_path, field, value, inactive
):
    path = tmp_path / "timed.geo.yaml"
    carrier = {
        "ends": ["A", "B"],
        "length": 1,
        "attrs": {"kind": "segment"},
        field: value,
    }
    if inactive:
        carrier["count"] = 0
    physical = {"holder": {"physical": {"A": {}, "B": {}, "cable": carrier}}}

    def save(units):
        path.write_text(dumps({"units": units, "physical": physical}), encoding="utf-8")

    save({"time": "ms"})
    matching, _ = load(
        path, start={"units": {"time": "$time_unit"}, "vars": {"time_unit": "ms"}}
    )
    assert model_document(matching)["physical"] == physical
    assert ("holder/cable" in matching.physical.addresses) == (not inactive)
    with pytest.raises(ValueError) as error:
        load(path)
    assert str(error.value) == (
        f"{path}: geography time unit 'ms' differs from recipe time unit 's'"
    )

    save({})
    matching, _ = load(path, start={"units": {"time": "s"}})
    assert model_document(matching)["physical"] == physical
    with pytest.raises(ValueError) as error:
        load(path, start={"units": {"time": "ms"}})
    assert str(error.value) == (
        f"{path}: geography time unit 's' differs from recipe time unit 'ms'"
    )


def test_geography_metadata_does_not_require_matching_time_units(tmp_path):
    path = tmp_path / "metadata.geo.yaml"
    physical = {"A": {"attrs": {"delay": 250, "time_to_failure": {"mean": 1}}}}
    path.write_text(
        dumps({"units": {"time": "ms"}, "physical": physical}), encoding="utf-8"
    )
    model, _ = load(path)
    assert model_document(model) == {"physical": physical}


def test_geography_preserves_merge_refusal_and_names_the_file(tmp_path):
    path = tmp_path / "replacement.geo.yaml"
    start = {
        "physical": {"B": {}},
        "network": {"nodes": {"office": {"location": "B"}}},
    }
    path.write_text("physical: {A: {}, B: {}}", encoding="utf-8")
    matching, _ = load(path, start=start)
    assert matching.nodes.column("location").decode([0]) == ["B"]

    path.write_text("physical: {A: {}}", encoding="utf-8")
    with pytest.raises(Refused) as error:
        load(path, start=start)
    assert "'B' names no record" in str(error.value)
    assert "/network/nodes/office/location" in str(error.value)
    assert error.value.__notes__ == [
        f"geography file: {path}",
        "recipe[0]['geography']",
    ]


def test_geography_accepts_zero_and_yaml_exponent_in_measured_segments(tmp_path):
    path = tmp_path / "geography"
    path.write_text(
        """\
physical:
  A: {attrs: {label: city}}
  B: {}
  C: {}
  ab: {ends: [A, B], length: 0, attrs.kind: segment}
  bc: {ends: [B, C], length: 1.0e+3, attrs.kind: segment}
  corridor: {segments: [ab]}
""",
        encoding="utf-8",
    )
    model, _ = load(path)
    table = model.physical
    assert model_document(model)["physical"]["A"] == {"attrs": {"label": "city"}}
    assert table.effective("length").value.decode(
        table.rows(["ab", "bc", "corridor"])
    ) == [0, 1000, 0]
    assert table.effective("ends").value.decode(table.rows(["corridor"])) == [
        ("A", "B")
    ]


def test_metro_access_counts_in_length_but_not_in_highway_cut_pool(tmp_path):
    path = tmp_path / "access.geo.yaml"
    path.write_text(
        """\
physical:
  A: {attrs.kind: metro}
  X: {}
  B: {attrs.kind: metro}
  C: {attrs.kind: metro}
  ax: {ends: [A, X], length: 3, attrs.kind: access}
  xb: {ends: [X, B], length: 30, attrs.kind: segment}
  xc: {ends: [X, C], length: 10, attrs.kind: segment}
  ab: {ends: [A, B], segments: [ax, xb]}
  ac: {ends: [A, C], segments: [ax, xc]}
""",
        encoding="utf-8",
    )
    model, cases = cut_cases(path, ("ab", "ac"))
    table = model.physical
    assert table.effective("length").value.decode(table.rows(["ab", "ac"])) == [33, 13]
    selection = select(model, {"physical": "**", "match": {"attrs.kind": "metro"}})
    assert table.address(selection.rows) == ["A", "B", "C"]
    assert {
        cause_labels(model, cause): chance
        for cause, chance in zip(cases.causes, cases.chances, strict=True)
    } == {
        (): 0,
        (("cut", "xb"),): Fraction(3, 4),
        (("cut", "xc"),): Fraction(1, 4),
    }


def test_docs_geography_example(tmp_path, monkeypatch):
    page = (ROOT / "docs" / "geography.md").read_text(encoding="utf-8")
    section = page.split("## Read a geography file", 1)[1]
    text = section.split("```yaml\n", 1)[1].split("```", 1)[0]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    (tmp_path / "fork.geo.yaml").write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    exec(compile(example, str(ROOT / "docs" / "geography.md"), "exec"), {})
