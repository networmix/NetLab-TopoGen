"""Model declarations introduced between recipe steps."""

from hashlib import sha256

import pytest
from netlab_model import (
    Index,
    Refused,
    build_model,
    model_document,
    read_document,
    write_model,
)

from netlab_topogen import RecipePosition, Step, add, run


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
    from netlab_topogen._add import Origins
    from netlab_topogen._recipe import _run_steps

    path = tmp_path / "first.yaml"
    path.write_text("physical:\n  a: {}")
    start = build_model({})
    origins = Origins(start)
    steps = {"add": add}
    prefix = [{"add": {"file": path}}]
    model, trace = _run_steps(prefix, steps=steps, start=start, origins=origins)
    with pytest.raises(Refused) as exc:
        _run_steps(
            [{"add": {"physical": {"a": {}}}}],
            steps=steps,
            start=model,
            prefix=trace,
            origins=origins,
        )
    before, after = exc.value.refusals[0].places
    assert (before.source, before.line) == (str(path), 2)
    assert after.key_path == ("recipe", Index(1), "add", "physical", "a")
