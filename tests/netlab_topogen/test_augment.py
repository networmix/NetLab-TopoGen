"""Raise the capacity of chosen links between sizing and wiring."""

from pathlib import Path

import pytest
from netlab_model import build_model, model_cost, model_document

from netlab_topogen import (
    RecipePosition,
    add,
    augment,
    equipment,
    ports,
    run,
    sizing,
    wiring,
)
from netlab_topogen._recipe import _run_steps

ROOT = Path(__file__).resolve().parents[2]
STEPS = {
    "add": add,
    "augment": augment,
    "equipment": equipment,
    "ports": ports,
    "sizing": sizing,
    "wiring": wiring,
}
AB = {"ends": ["A", "B"]}


def _corridor(a, b, via, capacity=800, metric=7):
    return {
        "ends": [f"{a}/pop", f"{b}/pop"],
        "capacity": capacity,
        "metric": metric,
        "via": via,
        "attrs.kind": "inter_metro_corridor",
    }


def _network(**links):
    """Two routes from A to B and one from B to C, with 1,000 Gb/s from A to C."""
    links = links or {
        "ab-north": _corridor("A", "B", "north"),
        "ab-south": _corridor("A", "B", "south"),
        "bc": _corridor("B", "C", "east"),
    }
    return {
        "components": {
            "Router": {"capex": 100, "power": 0, "power_max": 0},
            "Optic": {
                "attrs.capacity": 800,
                "capex": 5,
                "power": 0,
                "power_max": 0,
            },
        },
        "physical": {
            **{city: {"attrs.kind": "metro"} for city in "ABC"},
            "north": {"ends": ["A", "B"], "length": 10},
            "south": {"ends": ["A", "B"], "length": 10},
            "east": {"ends": ["B", "C"], "length": 10},
        },
        "network": {
            "nodes": {
                city: {
                    "nodes": {"pop": {"location": f"/{city}", "attrs.role": "pop"}},
                }
                for city in "ABC"
            },
            "links": links,
        },
        "demands": {
            "default": {
                "demands": {
                    "ac": {"source": "A/pop", "destination": "C/pop", "rate": 1000}
                }
            }
        },
    }


def _run(recipe, document=None):
    return run(recipe, steps=STEPS, start=build_model(document or _network()))


def _capacities(model):
    links = model_document(model)["network"]["links"]
    return {name: link["capacity"] for name, link in links.items()}


SIZED = {"sizing": {"headroom": 1, "quantum": 800}}


def test_a_factor_raises_only_the_chosen_sized_links():
    sized, _ = _run([SIZED])
    # 1,000 Gb/s split over two routes is 500 on each, and 1,000 beyond B.
    assert _capacities(sized) == {"ab-north": 800, "ab-south": 800, "bc": 1600}
    raised, record = _run([SIZED, {"augment": {"links": [{"match": AB, "factor": 2}]}}])
    expected = model_document(sized)
    for name in ("ab-north", "ab-south"):
        expected["network"]["links"][name]["capacity"] = 1600
    assert model_document(raised) == expected
    assert "augmented_links" not in record[0]
    assert record[1]["augmented_links"] == {
        "ab-north": {"before": 800, "after": 1600},
        "ab-south": {"before": 800, "after": 1600},
    }


def test_a_carrier_chooses_one_of_two_routes():
    match = {**AB, "via": "south"}
    raised, record = _run(
        [SIZED, {"augment": {"links": [{"match": match, "factor": 3}]}}]
    )
    assert _capacities(raised) == {"ab-north": 800, "ab-south": 2400, "bc": 1600}
    assert list(record[1]["augmented_links"]) == ["ab-south"]


def test_each_run_starts_from_the_sized_capacity():
    recipe = [SIZED, {"augment": {"links": [{"match": AB, "factor": 2}]}}]
    first, whole = _run(recipe)
    sized, prefix = _run(recipe[:1])
    for _ in range(2):
        resumed, record = _run_steps(
            recipe[1:], steps=STEPS, start=sized, prefix=prefix
        )
        assert _capacities(resumed) == _capacities(first)
        assert record[1]["output_digest"] == whole[1]["output_digest"]
        assert record[1]["augmented_links"] == whole[1]["augmented_links"]


def test_an_empty_list_changes_nothing():
    model, record = _run([SIZED, {"augment": {"links": []}}])
    assert record[1]["output_digest"] == record[1]["input_digest"]
    assert record[1]["augmented_links"] == {}
    assert _capacities(model) == _capacities(_run([SIZED])[0])


@pytest.mark.parametrize(
    ("capacity", "factor", "expected"),
    [
        (6400, 1.5, 9600),
        # 10 * 1.1 in binary arithmetic is 11.000000000000002.
        (10, 1.1, 11),
        (0.5, 4, 2),
        ({"A/pop": 100, "B/pop": 0}, 1.25, {"A/pop": 125, "B/pop": 0}),
        ("$rate", 2, 80),
    ],
)
def test_a_factor_uses_written_decimals_and_each_direction(capacity, factor, expected):
    document = _network(ab=_corridor("A", "B", "north", capacity))
    document["vars"] = {"rate": 40}
    model, record = _run(
        [{"augment": {"links": [{"match": AB, "factor": factor}]}}], document
    )
    assert _capacities(model) == {"ab": expected}
    before = 40 if capacity == "$rate" else capacity
    assert record[0]["augmented_links"] == {"ab": {"before": before, "after": expected}}


@pytest.mark.parametrize(
    ("links", "message"),
    [
        ({"match": AB, "factor": 2}, "links must be a list of entries"),
        ([{"match": AB}], "links[0] must have exactly 'match' and 'factor'"),
        (
            [{"match": AB, "factor": 2, "add": 5}],
            "links[0] must have exactly 'match' and 'factor'",
        ),
        *(
            (
                [{"match": AB, "factor": factor}],
                f"links[0]: factor {factor!r} must be a finite number above 1",
            )
            for factor in (1, 0.5, -2, True, "2", None)
        ),
        (
            [{"match": {"ends": ["A", "C"]}, "factor": 2}],
            "links[0]: match {'ends': ['A', 'C']} selects no link",
        ),
        (
            [{"match": {"ends": ["A", "Z"]}, "factor": 2}],
            "links[0].match.ends[1]: address: 'Z' names no record",
        ),
        (
            [
                {"match": {**AB, "via": "south"}, "factor": 2},
                {"match": AB, "factor": 3},
            ],
            "links[1]: link 'ab-south' is already augmented. Select each link once",
        ),
        (
            [{"match": {"ends": ["B", "C"]}, "factor": 1.0001}],
            "links[0]: link 'bc': capacity 1600 times 1.0001 is not a whole number "
            "of model units",
        ),
    ],
)
def test_refusals_name_the_entry_and_the_link(links, message):
    with pytest.raises(ValueError) as error:
        _run([SIZED, {"augment": {"links": links}}])
    assert str(error.value) == message
    assert error.value.recipe_position == RecipePosition(1, "augment")


def test_two_steps_cannot_raise_one_link():
    north = {"augment": {"links": [{"match": {**AB, "via": "north"}, "factor": 2}]}}
    south = {"augment": {"links": [{"match": {**AB, "via": "south"}, "factor": 2}]}}
    both = {"augment": {"links": [{"match": AB, "factor": 2}]}}
    model, _ = _run([SIZED, north, south])
    assert _capacities(model) == {"ab-north": 1600, "ab-south": 1600, "bc": 1600}
    with pytest.raises(ValueError) as error:
        _run([SIZED, south, both])
    assert str(error.value) == (
        "link 'ab-south' is already augmented by recipe entry 2. Select each link once"
    )
    assert error.value.recipe_position == RecipePosition(2, "augment")


def test_a_link_without_a_capacity_of_its_own_is_refused():
    document = _network()
    raise_ab = [{"augment": {"links": [{"match": AB, "factor": 2}]}}]
    links = document["network"]["links"]
    links["ab-north"]["capacity"] = 0
    with pytest.raises(ValueError, match="link 'ab-north' has zero capacity"):
        _run(raise_ab, document)
    del links["ab-north"]["capacity"]
    document["rules"] = [{"links": "ab-north", "set": {"capacity": 800}}]
    with pytest.raises(ValueError, match="link 'ab-north': write its capacity on"):
        _run(raise_ab, document)
    links["ab-north"].update(capacity=800, count=2)
    del document["rules"]
    with pytest.raises(ValueError, match=r"link 'ab-north\[1\]': augment raises one"):
        _run(raise_ab, document)
    links["ab-north"].pop("count")
    del document["demands"]
    assert _capacities(_run(raise_ab, document)[0])["ab-north"] == 1600
    with pytest.raises(ValueError, match="Run it before wiring"):
        _run([{"wiring": {}}, *raise_ab], document)


def test_added_lines_are_equipped_and_follow_the_route():
    design = [
        {"wiring": {"wire_capacity": 800}},
        {
            "equipment": {
                "platforms": {"core": "Router"},
                "optics": {"core->core": "Optic"},
            }
        },
        {"ports": {}},
    ]
    document = _network()
    del document["demands"]
    match = {**AB, "via": "south"}
    before, _ = _run(design, document)
    after, _ = _run(
        [{"augment": {"links": [{"match": match, "factor": 3}]}}, *design], document
    )
    # Two more 800 Gb/s lines, each with an optic at both ends.
    assert model_cost(after).capex - model_cost(before).capex == 2 * 2 * 5
    links = after.links
    rows = links.rows([f"ab-south/w0{i}" for i in (1, 2, 3)])
    assert links.effective("capacity").value.decode(rows) == [800] * 3
    assert links.effective("metric").value.decode(rows) == [7] * 3
    for row in rows:
        (circuit,) = links.circuit_carriers(row)
        assert after.physical.addresses[circuit.named].startswith("south/port:")


def test_docs_augment_example():
    path = ROOT / "docs" / "recipes.md"
    section = path.read_text(encoding="utf-8").split(
        "## Raise the capacity of chosen links", 1
    )[1]
    namespace = {}
    for block in section.split("\n## ", 1)[0].split("```python\n")[1:]:
        code = block.split("```", 1)[0]
        exec(compile(code, str(path), "exec"), namespace)
    assert _capacities(namespace["wider"]) == {"ab": 12800}
    assert _capacities(namespace["parallel"]) == {"ab": 6400, "ab-2": 6400}
