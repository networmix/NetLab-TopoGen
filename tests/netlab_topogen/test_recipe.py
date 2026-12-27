"""Witnesses for recipe steps that pass validated models, and their build records."""

import json
import re
import subprocess
import sys
from collections import UserList
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path

import netlab_model
import numpy as np
import pytest
import yaml
from netlab_model import (
    Model,
    Refused,
    build_model,
    model_document,
    read_model,
    write_model,
)

import netlab_topogen._recipe as recipe_module
from netlab_topogen import (
    RecipePosition,
    Step,
    check_recipe,
    check_records,
    run,
    traffic,
)
from netlab_topogen import geography as geography_step

ROOT = Path(__file__).resolve().parents[2]
GEOGRAPHY = [{"geography": {"xb": 30}}]
LINKS = [{"links": {"capacity": 10}}]


FORK = b"""\
physical:
  A: {}
  B: {}
  C: {}
  X: {}
  s-ax:
    ends:
    - A
    - X
    length: 10
  s-xb:
    ends:
    - X
    - B
    length: 30
  s-xc:
    ends:
    - X
    - C
    length: 10
  ab:
    ends:
    - A
    - B
    segments:
    - s-ax
    - s-xb
  ac:
    ends:
    - A
    - C
    segments:
    - s-ax
    - s-xc
"""
WITH_LINKS = (
    FORK
    + b"""\
network:
  nodes:
    A:
      location: A
    B:
      location: B
    C:
      location: C
  links:
    lab:
      ends:
      - A
      - B
      via: ab
      capacity: 10
    lac:
      ends:
      - A
      - C
      via: ac
      capacity: 10
"""
)


def geography(model, *, xb):
    places = dict.fromkeys("ABCX", {})
    segments = {
        f"s-{a.lower()}{b.lower()}": {"ends": [a, b], "length": length}
        for a, b, length in (("A", "X", 10), ("X", "B", xb), ("X", "C", 10))
    }
    corridors = {
        name: {"ends": ["A", end], "segments": ["s-ax", tail]}
        for name, end, tail in (("ab", "B", "s-xb"), ("ac", "C", "s-xc"))
    }
    document = model_document(model)
    return build_model({**document, "physical": {**places, **segments, **corridors}})


def links(model, *, capacity):
    document = model_document(model)
    physical = document["physical"]
    network = {
        "nodes": {name: {"location": name} for name in "ABC"},
        "links": {
            f"l{name}": {
                "ends": physical[name]["ends"],
                "via": name,
                "capacity": capacity,
            }
            for name in ("ab", "ac")
        },
    }
    return build_model({**document, "network": network})


STEPS = {
    "geography": Step(geography, writes=("physical",)),
    "links": Step(
        links, reads=("physical",), writes=("network.nodes", "network.links")
    ),
}


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


def written(value):
    model = value if isinstance(value, Model) else build_model(value)
    return write_model(model).encode("utf-8")


def model_digest(yaml_bytes):
    model = build_model(yaml.safe_load(yaml_bytes))
    return digest(write_model(model, compact=True).encode("utf-8"))


def keep(model, **_):
    return model


def replaced(change):
    """A step that edits the written document of its input and builds the result."""

    def step(model, **parameters):
        return build_model(change(model_document(model), **parameters))

    return step


def test_public_recipe_exports_after_cli_and_geography_imports():
    import netlab_topogen
    import netlab_topogen._integrated_graph
    import netlab_topogen.cli

    scope = {}
    exec("from netlab_topogen import *", scope)
    assert set(scope) - {"__builtins__"} == {
        "LinkImportError",
        "LinkList",
        "MissingMeasurement",
        "Origins",
        "PlaceGroup",
        "RecipePosition",
        "Step",
        "StepRecord",
        "add",
        "augment",
        "builtin_steps",
        "check_recipe",
        "check_records",
        "equipment",
        "geography",
        "geography_from_census",
        "ports",
        "read_links",
        "run",
        "site_links",
        "sites",
        "sizing",
        "split_capacity",
        "traffic",
        "wiring",
    }
    for name in ("config", "integrated_graph", "log_config", "numeric", "roles"):
        assert find_spec(f"{netlab_topogen.__name__}.{name}") is None
    builtin_steps = scope["builtin_steps"]
    builtins = builtin_steps()
    assert builtins == {
        name: value for name, value in scope.items() if isinstance(value, Step)
    }
    builtins.clear()
    assert builtin_steps()["add"] is scope["add"]


def test_fork_steps_return_full_models_and_ordered_record():
    first, _ = run(GEOGRAPHY, steps=STEPS)
    final, record = run(GEOGRAPHY + LINKS, steps=STEPS)
    assert isinstance(first, Model) and isinstance(final, Model)
    assert model_document(first) == yaml.safe_load(FORK)
    assert model_document(final) == yaml.safe_load(WITH_LINKS)
    assert record == [
        {
            "name": "geography",
            "parameters": {"xb": 30},
            "input_digest": model_digest(b"{}\n"),
            "input_digests": {},
            "output_digest": model_digest(FORK),
        },
        {
            "name": "links",
            "parameters": {"capacity": 10},
            "input_digest": model_digest(FORK),
            "input_digests": {},
            "output_digest": model_digest(WITH_LINKS),
            "failure_pools": {
                "segment": 0,
                "segment_length": 0,
                "metro_cable": 0,
                "port": 0,
                "device": 0,
                "card": 0,
                "fabric": 0,
            },
        },
    ]


def test_each_step_receives_the_previous_steps_model():
    seen = []

    def record(model):
        seen.append(model)
        return model

    steps = {**STEPS, "record": Step(record)}
    final, entries = run(
        [*GEOGRAPHY, {"record": {}}, *LINKS, {"record": {}}], steps=steps
    )
    assert seen[1] is final
    assert model_document(seen[0]) == yaml.safe_load(FORK)
    # A step that returns its input keeps the written digest.
    assert (
        entries[1]["input_digest"] == entries[1]["output_digest"] == model_digest(FORK)
    )


def test_run_itself_builds_no_model_from_a_start():
    start = build_model(yaml.safe_load(FORK))

    def refuse(*_args, **_kwargs):
        pytest.fail("run rebuilt a model the step returned")

    original = netlab_model.build_model

    def links_step(model, *, capacity):
        return original(
            {
                **model_document(model),
                "network": yaml.safe_load(WITH_LINKS)["network"],
            }
        )

    steps = {"links": Step(links_step, reads=("physical",), writes=("network",))}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recipe_module, "build_model", refuse)
        final, (entry,) = run(LINKS, steps=steps, start=start)
    assert entry["input_digest"] == model_digest(FORK)
    assert written(final) == WITH_LINKS


@pytest.mark.parametrize("value", [{}, None, "physical: {}\n"])
def test_a_step_must_return_a_model(value):
    called = []

    def returns(model):
        return value

    def later(model):
        called.append(True)
        return model

    steps = {"returns": Step(returns), "later": Step(later)}
    with pytest.raises(TypeError) as error:
        run([{"returns": {}}, {"later": {}}], steps=steps)
    assert str(error.value) == f"a step must return a Model, got {type(value).__name__}"
    assert error.value.recipe_position == RecipePosition(0, "returns")
    assert error.value.__notes__ == ["recipe[0]['returns']"]
    assert called == []


@pytest.mark.parametrize("operation", ["replace", "remove"])
def test_undeclared_sibling_write_is_refused(operation):
    start = build_model(yaml.safe_load(WITH_LINKS))

    def edit(document):
        if operation == "replace":
            document["network"]["links"]["lab"]["capacity"] = 10.0
        else:
            del document["network"]["links"]
        return document

    recipe = [{"edit": {}}]
    edited, _ = run(
        recipe,
        start=start,
        steps={"edit": Step(replaced(edit), writes=("network.links",))},
    )
    assert written(edited) != WITH_LINKS
    with pytest.raises(ValueError) as error:
        run(
            recipe,
            start=start,
            steps={"edit": Step(replaced(edit), writes=("network.nodes",))},
        )
    assert str(error.value) == "undeclared write to section 'network.links'"
    assert error.value.__notes__ == ["recipe[0]['edit']"]
    assert written(start) == WITH_LINKS


@pytest.mark.parametrize("section", ["physical", None])
def test_undeclared_map_reordering_is_a_write(section):
    start = build_model(yaml.safe_load(WITH_LINKS))

    def reorder(document):
        if section is None:
            return dict(reversed(document.items()))
        document[section] = dict(reversed(document[section].items()))
        return document

    recipe = [{"reorder": {}}]
    changed, _ = run(
        recipe,
        start=start,
        steps={"reorder": Step(replaced(reorder), writes=("physical",))},
    )
    assert written(changed) != WITH_LINKS
    with pytest.raises(ValueError) as error:
        run(recipe, start=start, steps={"reorder": Step(replaced(reorder))})
    assert str(error.value) == "undeclared write to section 'physical'"
    assert error.value.__notes__ == ["recipe[0]['reorder']"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"attrs": {"kind": "metro"}}, {"attrs.kind": "metro"}),
        ({"attrs.kind": "metro"}, {"attrs": {"kind": "metro"}}),
    ],
)
def test_equivalent_spellings_are_allowed_without_writes(before, after):
    start = build_model({"physical": {"A": before}})

    def respell(_model):
        return build_model({"physical": {"A": after}})

    result, (entry,) = run(
        [{"respell": {}}], steps={"respell": Step(respell)}, start=start
    )
    expected = b"physical:\n  A:\n    attrs:\n      kind: metro\n"
    assert written(result) == expected
    assert entry["input_digest"] == entry["output_digest"] == model_digest(expected)


@pytest.mark.parametrize(
    ("before", "after", "old_text", "new_text"),
    [
        (
            1_700_000_000_000_000_256,
            float(1_700_000_000_000_000_256),
            "1700000000000000256",
            "1.7000000000000003e+18",
        ),
        (-0.0, 0.0, "-0.0", "0.0"),
    ],
    ids=["timestamp", "signed-zero"],
)
@pytest.mark.parametrize("writes", [(), ("vars",)], ids=["forbidden", "allowed"])
def test_changing_a_numeric_vars_key_requires_writes(
    before, after, old_text, new_text, writes
):
    assert before == after
    start = build_model({"vars": {"schedule": {before: "east"}}})
    seen = []

    def convert(model):
        return model.with_vars({"schedule": {after: "east"}})

    def observe(model):
        (key,) = model.vars["schedule"]
        seen.append((type(key), str(key)))
        return model

    recipe = [{"convert": {}}, {"observe": {}}]
    steps = {"convert": Step(convert, writes=writes), "observe": Step(observe)}
    original = f"vars:\n  schedule:\n    {old_text}: east\n".encode()
    if writes:
        result, (changed, observed) = run(recipe, steps=steps, start=start)
        expected = f"vars:\n  schedule:\n    {new_text}: east\n".encode()
        assert seen == [(float, new_text)]
        assert written(result) == expected
        assert changed["input_digest"] == model_digest(original)
        assert (
            changed["output_digest"]
            == observed["input_digest"]
            == model_digest(expected)
        )
    else:
        with pytest.raises(ValueError) as error:
            run(recipe, steps=steps, start=start)
        assert str(error.value) == "undeclared write to section 'vars'"
        assert error.value.recipe_position == RecipePosition(0, "convert")
        assert seen == []
    assert written(start) == original


@pytest.mark.parametrize("field", ["reads", "writes", "files"])
def test_step_rejects_a_string_instead_of_names(field):
    assert getattr(Step(keep, **{field: ("network.links",)}), field) == (
        "network.links",
    )
    with pytest.raises(TypeError) as error:
        Step(keep, **{field: "network.links"})
    assert str(error.value) == f"{field} must be a sequence of names, not a string"


def test_declared_child_does_not_grant_an_empty_parent():
    def empty_parent(document):
        return {**document, "network": {}}

    recipe = [{"empty_parent": {}}]
    model, _ = run(
        recipe,
        steps={"empty_parent": Step(replaced(empty_parent), writes=("network",))},
    )
    assert model_document(model) == {"network": {}}
    with pytest.raises(ValueError) as error:
        run(
            recipe,
            steps={
                "empty_parent": Step(replaced(empty_parent), writes=("network.nodes",))
            },
        )
    assert str(error.value) == "undeclared write to section 'network'"
    assert error.value.__notes__ == ["recipe[0]['empty_parent']"]


def test_required_section_is_not_an_implicit_default():
    with pytest.raises(ValueError) as error:
        run(LINKS, steps=STEPS)
    assert str(error.value) == "missing required section 'physical'"
    assert error.value.__notes__ == ["recipe[0]['links']"]
    model, _ = run(LINKS, steps=STEPS, start=build_model(yaml.safe_load(FORK)))
    assert model_document(model) == yaml.safe_load(WITH_LINKS)


def test_required_subsection_is_checked_not_just_its_parent():
    recipe = [{"inspect": {}}]
    steps = {"inspect": Step(keep, reads=("network.links",))}
    start = {"network": {"nodes": {}}}
    with pytest.raises(ValueError) as error:
        run(recipe, steps=steps, start=build_model(start))
    assert str(error.value) == "missing required section 'network.links'"
    assert error.value.__notes__ == ["recipe[0]['inspect']"]
    start["network"]["links"] = {}
    model = build_model(start)
    assert run(recipe, steps=steps, start=model)[0] is model


def test_start_is_a_model_or_omitted():
    model = build_model(yaml.safe_load(FORK))
    assert run([], steps={}, start=model) == (model, [])
    empty, record = run([], steps={})
    assert record == [] and model_document(empty) == {}
    for start in (yaml.safe_load(FORK), "start.yaml", Path("start.yaml")):
        with pytest.raises(TypeError) as error:
            run([], steps={}, start=start)
        assert str(error.value) == f"start must be a Model, got {type(start).__name__}"


def test_an_empty_recipe_does_not_extract_or_write_a_document(monkeypatch):
    start = build_model(yaml.safe_load(FORK))

    def unexpected(_model):
        pytest.fail("an empty recipe needed a document")

    monkeypatch.setattr(recipe_module, "model_document", unexpected)
    monkeypatch.setattr(recipe_module, "write_model", unexpected)
    assert run(iter(()), steps={}, start=start) == (start, [])


def test_steps_that_keep_their_model_reuse_the_written_digest(monkeypatch):
    start = build_model(yaml.safe_load(FORK))
    writes = []

    def written_once(model, *, compact):
        writes.append(model)
        return write_model(model, compact=compact)

    monkeypatch.setattr(recipe_module, "write_model", written_once)
    after, entries = run(
        [{"keep": {}}, {"keep": {}}], steps={"keep": Step(keep)}, start=start
    )
    assert after is start
    assert writes == [start]
    assert [(entry["input_digest"], entry["output_digest"]) for entry in entries] == [
        (model_digest(FORK), model_digest(FORK)),
        (model_digest(FORK), model_digest(FORK)),
    ]


@pytest.mark.parametrize(
    ("entry", "name", "message"),
    [
        ({}, None, "expected one step, got none"),
        (["echo"], None, "expected a mapping naming one step"),
        ({"echo": {}, "other": {}}, None, "expected one step, got echo, other"),
        ({1: {}}, None, "expected a nonempty step name, got 1"),
        ({"other": {}}, "other", "no step definition"),
        ({"echo": None}, "echo", "expected a parameter mapping"),
    ],
)
def test_bad_entry_is_refused_at_its_position_before_the_first_step(
    entry, name, message
):
    def echo(model):
        pytest.fail("a step ran")

    recipe, steps = [{"echo": {}}, entry], {"echo": Step(echo)}
    for check in (
        lambda: check_recipe(recipe, steps),
        lambda: run(recipe, steps=steps),
    ):
        with pytest.raises(ValueError) as error:
            check()
        assert str(error.value) == message
        assert error.value.recipe_position == RecipePosition(1, name)
        assert error.value.__notes__ == ["recipe[1]" + (f"[{name!r}]" if name else "")]


def test_bad_entry_after_a_prefix_keeps_its_position_in_the_whole_recipe():
    first, record = run(GEOGRAPHY, steps=STEPS)
    with pytest.raises(ValueError, match="no step definition") as error:
        run([*LINKS, {"other": {}}], steps=STEPS, start=first, prefix=record)
    assert error.value.recipe_position == RecipePosition(2, "other")


def test_recipe_may_come_from_a_generator():
    entries = ({"echo": {}} for _ in range(2))
    assert len(run(entries, steps={"echo": Step(keep)})[1]) == 2


def test_a_generator_may_reuse_its_parameters_for_the_next_entry():
    seen = []

    def note(model, **parameters):
        seen.append(parameters)
        return model

    def entries():
        parameters = {"options": {"names": []}}
        for name in ("left", "right"):
            parameters["name"] = name
            parameters["options"]["names"].append(name)
            yield {"note": parameters}

    _, record = run(entries(), steps={"note": Step(note)})
    assert seen == [
        {"options": {"names": ["left"]}, "name": "left"},
        {"options": {"names": ["left", "right"]}, "name": "right"},
    ]
    assert [entry["parameters"] for entry in record] == seen


def test_a_parameter_that_cannot_be_copied_is_refused_by_its_own_step():
    entries = [{"echo": {}}, {"echo": {"names": (name for name in "ab")}}]
    with pytest.raises(TypeError) as error:
        run(entries, steps={"echo": Step(keep)})
    assert str(error.value) == "non-file parameters must use plain JSON values"
    assert error.value.recipe_position == RecipePosition(1, "echo")


@pytest.mark.parametrize("recipe", [{"echo": {}}, {"echo"}], ids=["mapping", "set"])
def test_recipe_requires_an_ordered_iterable_of_entries(recipe):
    with pytest.raises(ValueError) as error:
        run(recipe, steps={"echo": Step(keep)})
    assert str(error.value) == "recipe must be an ordered iterable of step entries"


@pytest.mark.parametrize("name", ["", " "], ids=["empty", "whitespace"])
def test_blank_step_name_is_refused_even_when_registered(name):
    with pytest.raises(ValueError) as error:
        run([{name: {}}], steps={name: Step(keep)})
    assert str(error.value) == f"expected a nonempty step name, got {name!r}"
    assert error.value.recipe_position == RecipePosition(0, None)


def test_file_backed_recipe_keeps_digests_without_reparsing_written_yaml(
    tmp_path, monkeypatch
):
    start = tmp_path / "start.yml"
    places = tmp_path / "places.yml"
    demands = tmp_path / "demands.yml"
    network = {"nodes": {"A": {}, "B": {}}}
    physical = {"west": {}, "east": {}}
    offers = {"ab": {"source": "A", "destination": "B", "rate": 3}}
    start.write_bytes(written({"network": network}))
    places.write_bytes(written({"physical": physical}))
    demands.write_bytes(written({"network": network, "demands": offers}))
    expected = [
        {"network": network},
        {"network": network, "physical": physical},
        {"network": network, "physical": physical, "demands": offers},
    ]

    def refuse_reparse(_loader):
        pytest.fail("the recipe reparsed canonical YAML")

    def refuse_staging(_path, _data):
        pytest.fail("the recipe staged a model file")

    initial_model = read_model(start)
    monkeypatch.setattr(yaml.CSafeLoader, "get_single_data", refuse_reparse)
    monkeypatch.setattr(Path, "write_bytes", refuse_staging)
    model, (first, last) = run(
        [{"geography": {"file": places}}, {"traffic": {"file": demands}}],
        steps={"geography": geography_step, "traffic": traffic},
        start=initial_model,
    )
    initial, middle, final = [
        "sha256:"
        + sha256(write_model(build_model(value), compact=True).encode()).hexdigest()
        for value in expected
    ]
    assert model_document(model) == expected[-1]
    assert first["input_digest"] == initial
    assert first["output_digest"] == last["input_digest"] == middle
    assert last["output_digest"] == final
    for record, path in ((first, places), (last, demands)):
        assert record["input_digests"] == {
            "file": "sha256:" + sha256(path.read_bytes()).hexdigest()
        }


def test_repeated_failing_step_keeps_its_type_and_exact_position():
    def echo(model, *, fail=False):
        if fail:
            raise KeyError("inside the step")
        return model

    with pytest.raises(KeyError) as error:
        run([{"echo": {}}, {"echo": {"fail": True}}], steps={"echo": Step(echo)})
    assert error.value.recipe_position == RecipePosition(1, "echo")
    assert error.value.__notes__ == ["recipe[1]['echo']"]


def test_model_refusal_keeps_its_location_and_stops_before_the_next_step():
    called = []

    def wire(document, *, capacity):
        link = {"ends": ["A", "B"]}
        if capacity is not None:
            link["capacity"] = capacity
        return {
            **document,
            "network": {"nodes": {"A": {}, "B": {}}, "links": {"ab": link}},
        }

    def next_step(model):
        called.append(True)
        return model

    steps = {
        "wire": Step(replaced(wire), writes=("network",)),
        "next": Step(next_step),
    }
    with pytest.raises(Refused) as error:
        run([{"wire": {"capacity": None}}, {"next": {}}], steps=steps)
    refusal = "Write capacity on this forwarding link (<records#1>/network/links/ab)"
    assert str(error.value) == refusal
    (issue,) = error.value.refusals
    assert issue.rule == "presence"
    assert tuple(map(str, issue.places)) == ("<records#1>/network/links/ab",)
    assert error.value.recipe_position == RecipePosition(0, "wire")
    assert error.value.__notes__ == ["recipe[0]['wire']"]
    assert called == []
    model, _ = run([{"wire": {"capacity": 10}}, {"next": {}}], steps=steps)
    assert model_document(model)["network"]["links"]["ab"]["capacity"] == 10
    assert called == [True]


def test_step_exception_keeps_its_class_and_earlier_note():
    original = KeyError("no node")
    original.add_note("inside the step")

    def lookup(model):
        raise original

    with pytest.raises(KeyError) as error:
        run([{"lookup": {}}], steps={"lookup": Step(lookup)})
    assert error.value is original
    assert error.value.args == ("no node",)
    assert error.value.__notes__ == ["inside the step", "recipe[0]['lookup']"]


def test_refusal_in_the_final_failure_pools_keeps_places_and_names_the_last_step(
    monkeypatch,
):
    places = (
        netlab_model.Place("model.yml", 2, 4, ("physical", "a")),
        netlab_model.Place("model.yml", 3, 4, ("physical", "b")),
    )
    issue = netlab_model.Refusal("test", "cannot read pool", places)

    def refuse(_model):
        raise Refused((issue,))

    monkeypatch.setattr(recipe_module, "failure_pools", refuse)
    with pytest.raises(Refused) as caught:
        run(
            [{"first": {}}, {"last": {}}],
            steps={"first": Step(keep), "last": Step(keep)},
        )
    assert caught.value.refusals == (issue,)
    assert caught.value.recipe_position == RecipePosition(1, "last")
    assert caught.value.__notes__ == ["recipe[1]['last']"]


def test_input_digest_follows_the_bytes_that_reach_the_step(tmp_path):
    def read_place(document, *, file, options):
        assert type(file) is bytes
        assert options == {"use": ["places", True, None, 1]}
        return {**document, "physical": {file.decode("ascii"): {}}}

    steps = {"read": Step(replaced(read_place), writes=("physical",), files=("file",))}
    source = tmp_path / "source"
    renamed = tmp_path / "different-name"
    options = {"use": ["places", True, None, 1]}
    entries = []
    for path, data in ((source, b"A"), (source, b"B"), (renamed, b"B")):
        path.write_bytes(data)
        model, (entry,) = run(
            [{"read": {"file": path, "options": options}}], steps=steps
        )
        assert model_document(model) == {"physical": {data.decode("ascii"): {}}}
        assert entry["parameters"] == {"options": options}
        assert entry["input_digests"] == {"file": digest(data)}
        entries.append(entry)
    assert entries[0] != entries[1]
    assert entries[1] == entries[2]
    assert json.loads(json.dumps(entries)) == entries
    assert yaml.safe_load(yaml.safe_dump(entries)) == entries
    with pytest.raises(ValueError) as error:
        run([{"read": {}}], steps=steps)
    assert str(error.value) == "input file parameter 'file' requires a path"
    assert error.value.__notes__ == ["recipe[0]['read']"]
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError) as error:
        run([{"read": {"file": missing, "options": options}}], steps=steps)
    assert error.value.filename == str(missing)
    assert error.value.__notes__ == ["recipe[0]['read']"]


def test_parameters_do_not_silently_change_a_map_key_for_the_record():
    steps = {"step": Step(keep)}
    assert run([{"step": {"options": {"1": 10}}}], steps=steps)[1][0]["parameters"] == {
        "options": {"1": 10}
    }
    with pytest.raises(TypeError) as error:
        run([{"step": {"options": {1: 10}}}], steps=steps)
    assert str(error.value) == "non-file parameters must use plain JSON values"
    assert error.value.__notes__ == ["recipe[0]['step']"]


def test_numpy_parameter_scalars_use_the_plain_json_rule():
    seen = []

    def inspect(model, *, value):
        seen.append(value)
        return model

    steps = {"inspect": Step(inspect)}
    for value, error_class in (
        (np.int64(13), TypeError),
        (np.float64(np.inf), ValueError),
    ):
        with pytest.raises(error_class) as error:
            run([{"inspect": {"value": value}}], steps=steps)
        assert str(error.value) == "non-file parameters must use plain JSON values"
        assert error.value.__notes__ == ["recipe[0]['inspect']"]
    assert seen == []
    _, (entry,) = run([{"inspect": {"value": np.float64(1.25)}}], steps=steps)
    assert seen == [1.25] and type(seen[0]) is float
    assert entry["parameters"] == {"value": 1.25}
    assert type(entry["parameters"]["value"]) is float


def test_written_form_preserves_values_types_and_order():
    attrs = {
        "octal": "010",
        "time": "1:30",
        "count": 10,
        "rate": 10.0,
        "edge": True,
        "label": "🌐",
    }
    start = {"physical": {"B": {"attrs": attrs}, "A": {}}}
    recipe = [{"copy": {}}]
    model, (entry,) = run(
        recipe,
        start=build_model(start),
        steps={"copy": Step(replaced(lambda document: document))},
    )
    saved = model_document(model)
    assert list(saved["physical"]) == ["B", "A"]
    actual_attrs = saved["physical"]["B"]["attrs"]
    assert list(actual_attrs.items()) == list(attrs.items())
    assert [type(value) for value in actual_attrs.values()] == [
        str,
        str,
        int,
        float,
        bool,
        str,
    ]
    assert (
        entry["input_digest"] == entry["output_digest"] == model_digest(written(start))
    )


def test_start_from_saved_or_passed_model_yields_the_same_final_bytes(tmp_path):
    first, (previous,) = run(GEOGRAPHY, steps=STEPS)
    path = tmp_path / "prefix.yaml"
    path.write_bytes(written(first))
    full, full_record = run(GEOGRAPHY + LINKS, steps=STEPS)
    for start in (read_model(path), first):
        resumed, record = run(LINKS, steps={"links": STEPS["links"]}, start=start)
        assert written(resumed) == written(full) == WITH_LINKS
        assert record == full_record[1:]
        assert (
            record[0]["input_digest"] == previous["output_digest"] == model_digest(FORK)
        )
        resumed, record = run(
            LINKS, steps={"links": STEPS["links"]}, start=start, prefix=[previous]
        )
        assert written(resumed) == written(full)
        assert record == full_record


def test_a_step_may_replace_the_last_map_read_from_vars():
    # Model then writes `attrs.kind` of every other section as `attrs: {kind: ...}`.
    start = {
        "vars": {"optic": {"component": "Short", "count": 2}},
        "components": {"Short": {"capex": 1, "attrs.size": 2, "attrs": {"kind": "x"}}},
        "physical": {"place": {"attrs.kind": "site"}},
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 1, "hardware": "$optic"}},
        },
    }

    def refit(model, place):
        document = model_document(model)
        document["network"]["links"]["ab"]["hardware"] = {"component": "Short"}
        document["physical"]["place"] = {"attrs": {"kind": place}}
        return build_model(document)

    steps = {"refit": Step(refit, writes=("network.links",))}
    model = build_model(start)
    run([{"refit": {"place": "site"}}], steps=steps, start=model)
    with pytest.raises(ValueError, match="undeclared write to section 'physical'"):
        run([{"refit": {"place": "hub"}}], steps=steps, start=model)


@pytest.mark.parametrize("suffix", [[], LINKS], ids=["empty", "step"])
def test_resume_refuses_start_with_a_different_written_digest(suffix):
    _, prefix = run(GEOGRAPHY, steps=STEPS)
    other, _ = run([{"geography": {"xb": 31}}], steps=STEPS)

    with pytest.raises(ValueError, match="output_digest does not match the model"):
        run(suffix, steps=STEPS, start=other, prefix=prefix)


@pytest.mark.parametrize(
    ("index", "change", "message"),
    [
        (0, {"output_digest": "sha256:" + "0" * 64}, "record[1]['links']: does not"),
        (1, {"input_digest": "sha256:" + "0" * 64}, "record[1]['links']: does not"),
        (0, {"input_digest": "0" * 64}, "is not a SHA-256 digest"),
        (0, {"input_digests": {"file": 1}}, "1 is not a SHA-256 digest"),
        (0, {"input_digests": None}, "input_digests must map names"),
        (0, {"parameters": {1: 2}}, "parameters must map names"),
        (1, {"failure_pools": []}, "failure_pools must map names"),
        (0, {"unused_names": ["cor"]}, "unused_names must map names"),
        (0, {"name": " "}, "record[0]: expected a nonempty step name"),
        (0, {"note": "x"}, "record[0]: unknown field 'note'"),
    ],
)
def test_records_that_do_not_describe_one_recipe_are_refused(index, change, message):
    model, records = run(GEOGRAPHY + LINKS, steps=STEPS)
    digest = model_digest(written(model))
    check_records(records, model_digest=digest)
    records[index] = {**records[index], **change}
    for check in (
        lambda: check_records(records, model_digest=digest),
        lambda: run([], steps=STEPS, start=model, prefix=records),
    ):
        with pytest.raises(ValueError, match=re.escape(message)):
            check()


@pytest.mark.parametrize("kind", [tuple, UserList])
def test_records_may_come_in_any_sequence(kind):
    start, record = run(GEOGRAPHY, steps=STEPS)
    prefix = kind(record)
    check_records(prefix, model_digest=model_digest(FORK))
    _, resumed = run(LINKS, steps=STEPS, start=start, prefix=prefix)
    assert resumed == run(GEOGRAPHY + LINKS, steps=STEPS)[1]


@pytest.mark.parametrize("records", [[], {}, [None]])
def test_missing_records_are_refused(records):
    with pytest.raises(ValueError, match="expected a"):
        check_records(records)


def test_wiring_reads_the_same_nested_tags_full_and_resumed(tmp_path):
    sites = {"network": {"nodes": {"P1": {}, "P2": {}}}}

    def link(document):
        document["network"]["links"] = {
            "P1-P2": {
                "ends": ["P1", "P2"],
                "capacity": 1600,
                "attrs.kind": "intra_metro",
            }
        }
        return document

    def wire(document):
        site_link = document["network"]["links"]["P1-P2"]
        document["network"]["links"] = {
            "w01": {
                "ends": site_link["ends"],
                "capacity": site_link["capacity"],
                "attrs": {"kind": site_link.get("attrs", {}).get("kind", "UNTAGGED")},
            }
        }
        return document

    steps = {
        "link": Step(
            replaced(link), reads=("network.nodes",), writes=("network.links",)
        ),
        "wire": Step(
            replaced(wire), reads=("network.links",), writes=("network.links",)
        ),
    }
    prefix = [{"link": {}}]
    suffix = [{"wire": {}}]
    full, full_record = run(prefix + suffix, start=build_model(sites), steps=steps)
    first, (previous,) = run(prefix, start=build_model(sites), steps=steps)
    saved = tmp_path / "sites.yaml"
    saved.write_bytes(written(first))
    expected = {
        "w01": {
            "ends": ["P1", "P2"],
            "capacity": 1600,
            "attrs": {"kind": "intra_metro"},
        }
    }
    assert model_document(full)["network"]["links"] == expected
    for start in (read_model(saved), first):
        resumed, record = run(suffix, start=start, steps=steps)
        assert model_document(resumed)["network"]["links"] == expected
        assert written(resumed) == written(full)
        assert record == full_record[1:]
        assert (
            record[0]["input_digest"]
            == previous["output_digest"]
            == model_digest(saved.read_bytes())
        )


def test_geography_change_has_a_new_output_digest_and_written_bytes_are_stable():
    results = []
    for xb, expected in ((30, FORK), (31, FORK.replace(b"length: 30", b"length: 31"))):
        model, (entry,) = run([{"geography": {"xb": xb}}], steps=STEPS)
        wired, _ = run(LINKS, start=model, steps=STEPS)
        assert entry["output_digest"] == model_digest(expected)
        assert written(model) == expected
        for output in (model, wired):
            first = written(output)
            assert written(yaml.safe_load(first)) == first
        results.append(entry["output_digest"])
    assert results[0] != results[1]


def test_import_and_recipe_without_either_engine(tmp_path):
    for name in ("netlab_model", "numpy", "yaml"):
        spec = find_spec(name)
        assert spec is not None and spec.origin is not None
        package = Path(spec.origin).parent
        (tmp_path / name).symlink_to(package, target_is_directory=True)
        libraries = package.with_name(f"{name}.libs")
        if libraries.is_dir():
            (tmp_path / libraries.name).symlink_to(libraries, target_is_directory=True)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            """
from importlib.util import find_spec
from pathlib import Path
import sys

sys.path[:0] = sys.argv[1:]
assert find_spec("ngraph") is None
assert find_spec("netgraph_core") is None
assert find_spec("geopandas") is None
assert find_spec("networkx") is None
assert find_spec("pyproj") is None
import netlab_topogen
from netlab_model import build_model, model_document

step = netlab_topogen.Step(
    lambda model: build_model({"physical": {"A": {}}}), writes=("physical",)
)
placed, _ = netlab_topogen.run([{"place": {}}], steps={"place": step})
assert model_document(placed) == {"physical": {"A": {}}}
source = Path(sys.argv[2]) / "geo.yaml"
source.write_bytes(b"physical: {A: {}}\\n")
model, _ = netlab_topogen.run(
    [{"geography": {"file": source}}],
    steps={"geography": netlab_topogen.geography},
)
assert model_document(model) == {"physical": {"A": {}}}
start = {
    "physical": {a: {"attrs.kind": "metro"} for a in ("A", "B")},
    "network": {
        "nodes": {a: {"location": a, "attrs.role": "pop"} for a in ("A", "B")},
        "links": {
            "ab": {"ends": ["A", "B"], "attrs.kind": "inter_metro_corridor", "capacity": 1}
        },
    },
    "demands": {"default": {"demands": {"d": {"source": "A", "destination": "B", "rate": 3}}}},
}
sized, _ = netlab_topogen.run(
    [{"sizing": {"headroom": 1}}],
    steps={"sizing": netlab_topogen.sizing},
    start=build_model(start),
)
result = model_document(sized)
assert result["network"]["links"]["ab"]["capacity"] == 3
del result["demands"]
wired, _ = netlab_topogen.run(
    [{"wiring": {}}], steps={"wiring": netlab_topogen.wiring}, start=build_model(result)
)
holder = model_document(wired)["network"]["links"]["ab"]
assert "capacity" not in holder and holder["links"]["w01"]["capacity"] == 3
""",
            str(ROOT),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_docs_recipe_example():
    page = (ROOT / "docs" / "recipes.md").read_text(encoding="utf-8")
    example = (
        page.split("## Model recipes", 1)[1]
        .split("```python\n", 1)[1]
        .split("```", 1)[0]
    )
    exec(compile(example, str(ROOT / "docs" / "recipes.md"), "exec"), {})


def test_recipe_checks_assembly_without_repeating_the_step(monkeypatch):
    monkeypatch.setenv("CI", "true")
    start = build_model({})
    calls = []

    def change(model):
        assert model is start
        calls.append("step")
        return build_model({"physical": {"a": {}}})

    _, trace = run(
        [{"change": {}}],
        start=start,
        steps={"change": Step(change, writes=("physical",))},
    )
    assert calls == ["step"]
    assert (
        trace[0]["output_digest"]
        == "sha256:" + sha256(b'{"physical":{"a":{}}}').hexdigest()
    )


def test_recipe_releases_a_start_model_that_a_step_replaced():
    initial = []
    counts = []

    def change(model):
        initial.append(model)
        return build_model({"physical": {"a": {}}})

    def observe(model):
        # The test's own reference stays, so compare with the count after the run.
        counts.append(sys.getrefcount(initial[0]))
        return model

    run(
        [{"change": {}}, {"observe": {}}],
        start=build_model({"physical": {"b": {}}}),
        steps={
            "change": Step(change, writes=("physical",)),
            "observe": Step(observe),
        },
    )
    assert counts == [sys.getrefcount(initial[0])]


def test_unknown_option_names_the_registered_step_and_its_parameters():
    def custom(model, count=1, *, label=None):
        pytest.fail("invalid options reached the step")

    steps = {"keep": Step(keep), "copies": Step(custom)}
    assert steps["copies"].option_names() == ("count", "label")
    assert Step(lambda model, **options: model).option_names() is None
    with pytest.raises(TypeError) as error:
        run([{"keep": {"any": 1}}, {"copies": {"cout": 2}}], steps=steps)
    assert (
        str(error.value) == "unknown option 'cout'. Step 'copies' accepts count, label."
    )
    assert error.value.recipe_position == RecipePosition(1, "copies")


def test_unknown_file_option_is_reported_before_reading_the_file():
    with pytest.raises(TypeError) as error:
        run([{"map": {"fiel": "map.yaml"}}], steps={"map": geography_step})
    assert str(error.value) == "unknown option 'fiel'. Step 'map' accepts file."


def test_unknown_add_option_keeps_the_location_of_the_section():
    with pytest.raises(Refused) as error:
        run([{"add": {"netwrok": {}}}], steps={"add": recipe_module.add})
    (issue,) = error.value.refusals
    assert issue.rule == "unknown-key"
    assert (
        issue.message
        == "unknown option 'netwrok'. Step 'add' accepts file, "
        + ", ".join(netlab_model.MODEL_SECTIONS)
        + "."
    )
    assert issue.places[0].key_path == (
        "recipe",
        netlab_model.Index(0),
        "add",
        "netwrok",
    )
