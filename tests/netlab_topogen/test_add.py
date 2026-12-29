"""Model declarations introduced between recipe steps."""

from hashlib import sha256
from json import dumps

import pytest
from netlab_model import (
    Index,
    Refused,
    build_model,
    model_document,
    read_document,
    write_model,
)

from netlab_topogen import RecipePosition, Step, add, builtin_steps, run


def test_add_sections_in_order_and_capture_file_bytes(tmp_path):
    base = {
        "network": {"nodes": {"A": {}}},
        "rules": [{"nodes": "A", "set": {"attrs.mark": 1}}],
    }
    start = build_model(base)
    path = tmp_path / "links.yaml"
    data = b"""network:
  nodes: {B: {}}
  links: {ab: {ends: [A, B], capacity: 4, attrs.kind: fabric}}
rules: [{nodes: B, set: {attrs.mark: 2}}]
"""
    path.write_bytes(data)
    demands = {"demands": {"d": {"source": "A", "destination": "B", "rate": 2}}}
    model, trace = run(
        [{"add": {"file": path}}, {"add": demands}], start=start, steps={"add": add}
    )
    doc = model_document(model)
    assert model_document(start) == base
    assert list(doc["network"]["nodes"]) == ["A", "B"]
    assert [rule["nodes"] for rule in doc["rules"]] == ["A", "B"]
    assert doc["demands"] == demands["demands"]
    assert trace[0]["input_digests"] == {"file": "sha256:" + sha256(data).hexdigest()}
    assert trace[0]["parameters"] == {}
    assert trace[1]["parameters"] == demands
    assert trace[1]["input_digest"] == trace[0]["output_digest"]
    assert (
        trace[1]["output_digest"]
        == "sha256:" + sha256(write_model(model, compact=True).encode()).hexdigest()
    )
    assert trace[1]["failure_pools"]["fabric"] == 1


def test_add_writes_health_policies_and_campaigns():
    start = build_model({"network": {"nodes": {"A": {}, "B": {}}}})
    health = {
        "silent": {
            "nodes": "*",
            "require": {"min_passing": "100%"},
            "for": 300,
            "phases": [{"drain": "hard"}],
        }
    }
    rollout = {
        "maintenance": {"swap": {"duration": 60, "phases": [{"effect": "down"}]}},
        "campaigns": {
            "software": {
                "select": {"nodes": "*"},
                "set": {"attrs.version": 2},
                "via": ["swap"],
                "start": 0,
                "stages": [{"first": "100%", "order": ["name"]}],
            }
        },
    }
    model, _ = run(
        [{"add": {"health": health}}, {"add": rollout}], start=start, steps={"add": add}
    )
    document = model_document(model)
    assert document["health"] == health
    assert document["campaigns"] == rollout["campaigns"]


def test_source_and_step_places_for_duplicate(tmp_path):
    path = tmp_path / "nodes.yaml"
    path.write_text("network:\n  nodes: {A: {}}")
    node = {"network": {"nodes": {"A": {}}}}
    for first, second, before, after in (
        ({"file": path}, node, str(path), "<recipe>"),
        (node, {"file": path}, "<recipe>", str(path)),
        (node, node, "<recipe>", "<recipe>"),
    ):
        with pytest.raises(Refused) as exc:
            run([{"add": first}, {"add": second}], steps={"add": add})
        left, right = exc.value.refusals[0].places
        assert (left.source, right.source) == (before, after)
        assert exc.value.recipe_position == RecipePosition(1, "add")
        for i, place in enumerate((left, right)):
            if place.source == "<recipe>":
                assert place.key_path == (
                    "recipe",
                    Index(i),
                    "add",
                    "network",
                    "nodes",
                    "A",
                )
            else:
                assert place.line == 2


def test_conflict_after_an_intervening_step():
    start = build_model(read_document("network: {nodes: {A: {}}}", name="start.yaml"))

    def generate(model):
        return build_model({"network": {"nodes": {"A": {}, "B": {}}}})

    for name in ("A", "B"):
        with pytest.raises(Refused) as exc:
            run(
                [{"generate": {}}, {"add": {"network": {"nodes": {name: {}}}}}],
                start=start,
                steps={"generate": Step(generate, writes=("network",)), "add": add},
            )
        left, right = exc.value.refusals[0].places
        assert left.source == ("start.yaml" if name == "A" else "<recipe>")
        assert left.key_path[-3:] == right.key_path[-3:] == ("network", "nodes", name)
        assert right.key_path[1] == Index(1)


def test_checks_at_insertion_and_file_location(tmp_path):
    file = tmp_path / "invalid.yaml"
    file.write_text("demands:\n  d: {source: A, destination: B, rate: 1}")
    with pytest.raises(Refused) as exc:
        run([{"add": {"file": file}}], steps={"add": add})
    place = exc.value.refusals[0].places[0]
    assert (place.source, place.line) == (str(file), 2)
    with pytest.raises(ValueError, match="cannot be combined") as mixed:
        run([{"add": {"file": file, "physical": {}}}], steps={"add": add})
    assert mixed.value.recipe_position == RecipePosition(0, "add")


def test_resumed_recipe_keeps_the_file_of_the_first_declaration(tmp_path):
    from netlab_topogen import Origins

    path = tmp_path / "first.yaml"
    path.write_text("physical:\n  a: {}")
    start = build_model({})
    origins = Origins(start)
    steps = {"add": add}
    prefix = [{"add": {"file": path}}]
    model, trace = run(prefix, steps=steps, start=start, origins=origins)
    with pytest.raises(Refused) as exc:
        run(
            [{"add": {"physical": {"a": {}}}}],
            steps=steps,
            start=model,
            prefix=trace,
            origins=origins,
        )
    before, after = exc.value.refusals[0].places
    assert (before.source, before.line) == (str(path), 2)
    assert after.key_path == ("recipe", Index(1), "add", "physical", "a")


_SIZED = {
    "components": {
        "Box": {},
        "Optic": {"attrs.capacity": 800},
        "Other": {"attrs.capacity": 800},
    },
    "physical": {
        "A": {},
        "B": {},
        **{
            name: {"ends": ["A", "B"], "attrs.kind": "metro_cable"}
            for name in ("ab", "spare")
        },
    },
    "network": {
        "nodes": {name: {"attrs.role": "pop", "location": name} for name in "AB"},
        "links": {
            "ab": {
                "ends": ["A", "B"],
                "capacity": 800,
                "attrs.kind": "intra_metro",
                "via": "ab",
            }
        },
    },
    "rules": [{"links": "ab", "set": {"metric": 5}}],
}
_BUILD = [
    {"wiring": {}},
    {
        "equipment": {
            "platforms": {"core": "Box"},
            "optics": {"core->core": "Optic"},
        }
    },
    {"ports": {}},
]


@pytest.mark.parametrize(
    ("rule", "step"),
    [
        ({"links": "ab/w01", "set": {"capacity": 1}}, "wiring"),
        ({"links": "ab/w01", "set": {"hardware": {"component": "Other"}}}, "equipment"),
        ({"nodes": "A/core", "set": {"hardware.component": "Other"}}, "equipment"),
        ({"links": "ab/w01", "set": {"via": "/spare"}}, "ports"),
        ({"links": "ab", "set": {"metric": 6}}, None),
    ],
)
def test_a_refusal_leads_to_the_step_that_wrote_the_value(rule, step):
    with pytest.raises(Refused) as exc:
        run(
            [*_BUILD, {"add": {"rules": [rule]}}],
            steps=builtin_steps(),
            start=build_model(read_document(dumps(_SIZED), name="start.yaml")),
        )
    before, after = exc.value.refusals[0].places
    if step is None:
        assert (before.source, before.key_path[:2]) == (
            "start.yaml",
            ("rules", Index(0)),
        )
    else:
        index = [name for entry in _BUILD for name in entry].index(step)
        assert before.source == "<recipe>"
        assert before.key_path[:3] == ("recipe", Index(index), step)
    assert after.key_path[:5] == ("recipe", Index(3), "add", "rules", Index(0))


def test_a_refusal_leads_to_the_last_step_that_wrote_a_value_or_a_rule():
    def edit(model, /, *, metric):
        document = model_document(model)
        document["network"]["links"]["ab"]["attrs"] = {"zone": {"name": metric}}
        document["rules"][0]["set"]["metric"] = metric
        return build_model(document)

    start = {
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 1, "attrs.zone": "x"}},
        },
        "rules": [
            {"links": "ab", "set": {"metric": 1}},
            {"links": "ab", "set": {"delay": 1}},
        ],
    }
    steps = {"edit": Step(edit, writes=("network", "rules")), "add": add}
    for change, index in (
        ({"attrs.zone.name": 9}, 1),
        ({"metric": 9}, 1),
        ({"delay": 9}, None),
    ):
        late = {"rules": [{"links": "ab", "set": change}]}
        with pytest.raises(Refused) as exc:
            run(
                [{"edit": {"metric": 2}}, {"edit": {"metric": 3}}, {"add": late}],
                steps=steps,
                start=build_model(start),
            )
        before = exc.value.refusals[0].places[0]
        if index is None:
            assert before.key_path == ("rules", Index(1), "set", "delay")
        else:
            assert before.key_path[:3] == ("recipe", Index(index), "edit")


def _optic(name):
    return {"component": name, "count": 1}


@pytest.mark.parametrize("steps", [1, 2])
@pytest.mark.parametrize("late", [_optic("Optic"), {"A": _optic("Optic")}])
def test_an_error_on_a_whole_field_leads_to_the_step_that_changed_it_last(steps, late):
    start = {
        "components": {
            name: {"attrs.capacity": 800} for name in ("Optic", "Other", "Third")
        },
        "network": {
            "nodes": {"A": {"attrs.role": "leaf"}, "B": {"attrs.role": "spine"}},
            "links": {
                "f": {
                    "ends": ["A", "B"],
                    "capacity": 800,
                    "attrs.kind": "fabric",
                    "hardware": _optic("Optic"),
                    "metric": 5,
                }
            },
        },
    }
    changes = [
        {"equipment": {"fabric_optics": {"leaf->spine": name, "spine->leaf": name}}}
        for name in ("Other", "Third")[:steps]
    ]
    for change, index in ((late, steps - 1), (None, None)):
        fields = {"metric": 6} if change is None else {"hardware": change}
        rule = {"links": "f", "set": fields}
        with pytest.raises(Refused) as exc:
            run(
                [*changes, {"add": {"rules": [rule]}}],
                steps=builtin_steps(),
                start=build_model(read_document(dumps(start), name="start.yaml")),
            )
        before = exc.value.refusals[0].places[0]
        if index is None:
            assert (before.source, before.key_path[-1]) == ("start.yaml", "metric")
        else:
            assert before.key_path[:3] == ("recipe", Index(index), "equipment")


@pytest.mark.parametrize("table", ["nodes", "links"])
def test_a_table_read_from_a_variable_keeps_the_place_of_its_reference(table):
    records = {
        "nodes": {"A": {}, "B": {}},
        "links": {"f": {"ends": ["A", "B"], "capacity": 1}},
    }
    start = {"vars": {"v": records[table]}, "network": {**records, table: "$v"}}
    late = {"links": "f", "set": {"capacity": 2}}
    add_first = {"add": {"components": {"P": {}}}}
    for recipe, first in (([add_first], "start.yaml"), ([{"add": start}], "<recipe>")):
        document = start if first == "start.yaml" else {}
        with pytest.raises(Refused, match="conflicting") as exc:
            run(
                [*recipe, {"add": {"rules": [late]}}],
                steps=builtin_steps(),
                start=build_model(read_document(dumps(document), name="start.yaml")),
            )
        places = exc.value.refusals[0].places
        assert {place.source for place in places} == {first, "<recipe>"}
        if first == "<recipe>":
            assert {place.key_path[1] for place in places} == {Index(0), Index(1)}
