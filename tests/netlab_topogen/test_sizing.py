"""Check site-link provisioning through the model recipe API."""

import json
from copy import deepcopy
from itertools import permutations
from pathlib import Path

import pytest
from netlab_model import (
    Model,
    Refused,
    build_model,
    model_document,
    resolved_network,
)

from netlab_topogen import Step, add, run, sites, sizing
from netlab_topogen._site_routes import domains_of
from netlab_topogen._site_split import _recorded

ROOT = Path(__file__).resolve().parents[2]
STEPS = {"sizing": sizing, "sites": sites, "add": add}


def _demand(source, destination, rate):
    return {"source": source, "destination": destination, "rate": rate}


def _link(a, b, *, metric=1, base=10, kind="inter_metro_corridor"):
    return {
        "ends": [f"/{a}", f"/{b}"],
        "metric": metric,
        "capacity": base,
        "attrs": {"kind": kind},
    }


def _document(links, demands, *, metros="AB", pops=1):
    model, _ = run(
        [{"sites": {"pops": pops, "dc_at": list(metros)}}],
        steps=STEPS,
        start=build_model(
            {
                "physical": {
                    m: {"attrs": {"kind": "metro", "radius": 10}} for m in metros
                }
            }
        ),
    )
    document = model_document(model)
    document["network"]["links"] = links
    document["demands"] = {"default": {"demands": demands}}
    return document


def _size(document, **params):
    return run([{"sizing": params}], steps=STEPS, start=build_model(document))


def _capacities(value):
    model = value if isinstance(value, Model) else build_model(value)
    rows = range(len(model.links))
    return dict(
        zip(
            model.links.address(rows),
            model.links.effective("capacity").value.decode(rows),
            strict=True,
        )
    )


def _asymmetric(base=10):
    return _document(
        {"ab": _link("A/pop[1]", "B/pop[1]", base=base)},
        {
            "out": _demand("A/pop[1]", "B/pop[1]", 2500),
            "back": _demand("B/pop[1]", "A/pop[1]", 1000),
        },
    )


@pytest.mark.parametrize(
    "shape",
    [
        "mixed",
        "count-only",
        "overridden",
        "multi-end",
        "scoped",
        "scoped-only",
        "untagged",
    ],
)
def test_refuses_unsupported_site_link_declarations_before_routing(shape):
    start = _asymmetric()
    if shape == "multi-end":
        start = _document(
            {"ab": _link("A/pop[1]", "B/pop[1]")},
            {"out": _demand("A/pop[1]", "B/pop[1]", 2500)},
            pops=2,
        )
    links = start["network"]["links"]
    if shape in ("mixed", "count-only", "overridden"):
        links["second"] = deepcopy(links["ab"])
        if shape == "mixed":
            links["third"] = deepcopy(links["ab"])
            expected = dict.fromkeys(links, 1084)
        else:
            expected = dict.fromkeys(links, 1625)
        assert _capacities(_size(start)[0]) == expected
        links["ab"]["count"] = 2
        del links["second"]
        name = "ab[1]"
        if shape == "overridden":
            links.update({"ab[1]": {"capacity": 10}, "ab[2]": {"capacity": 10}})
    elif shape == "multi-end":
        assert _capacities(_size(start)[0]) == {"ab": 3250}
        links["ab"]["ends"][0] = ["/A/pop[1]", "/A/pop[2]"]
        assert list(build_model(start).links.addresses) == ["ab", "ab"]
        name = "ab"
    else:
        links["dc1"] = _link("A/dc", "A/pop[1]", kind="dc_to_pop")
        assert _capacities(_size(start)[0]) == {"ab": 3250, "dc1": 3900}
        if shape == "untagged":
            del links["dc1"]["attrs"]
            name = "dc1"
        else:
            start["network"]["nodes"]["A"]["links"] = {"dc1": links.pop("dc1")}
            if shape == "scoped-only":
                del start["network"]["links"]
            name = "A/dc1"

    assert name in _capacities(start)
    original = deepcopy(start)
    remedy = (
        "expected a site link kind from site_links"
        if shape == "untagged"
        else "sizing supports one named link per declaration at the top level"
    )
    with pytest.raises(ValueError) as error:
        _size(start)
    assert str(error.value) == f"link {name!r}: {remedy}"
    assert start == original


def test_corridor_metric_must_be_one_positive_integer_for_both_directions():
    start = _asymmetric()
    link = start["network"]["links"]["ab"]
    link["metric"] = 7
    assert _capacities(_size(start)[0]) == {"ab": 3250}
    link["metric"] = {"A/pop[1]": 1, "B/pop[1]": 7}
    build_model(start)
    with pytest.raises(ValueError) as error:
        _size(start)
    assert str(error.value) == (
        "link 'ab': Each corridor must have one positive integer metric "
        "shared by both directions."
    )


def test_fractional_kept_base_is_refused_by_name_without_rounding():
    start = _asymmetric(3250.5)
    assert _capacities(_size(start, keep_base=False)[0]) == {"ab": 3250}
    message = "link 'ab': kept base capacity must be a whole number of model units"
    for headroom in (1.3, 2):
        with pytest.raises(ValueError) as error:
            _size(start, headroom=headroom)
        assert str(error.value) == message
    for demand in start["demands"]["default"]["demands"].values():
        demand["rate"] = 0
    for keep_base in (True, False):
        with pytest.raises(ValueError) as error:
            _size(start, keep_base=keep_base)
        assert str(error.value) == message


def test_peak_headroom_and_explicit_quantum():
    start = _asymmetric()
    sized, (first,) = _size(start, headroom=1.3, quantum=3200)
    expected = deepcopy(start)
    expected["network"]["links"]["ab"]["capacity"] = 6400
    assert model_document(sized) == expected and _capacities(sized) == {"ab": 6400}
    assert start == _asymmetric()
    assert first["input_digest"] != first["output_digest"]
    assert first["parameters"] == {"headroom": 1.3, "quantum": 3200}
    start["network"]["links"]["ab"]["ends"].reverse()
    assert _capacities(_size(start, headroom=1.3, quantum=3200)[0]) == {"ab": 6400}


@pytest.mark.parametrize(
    ("peak", "quantum", "expected"),
    [(2501, 0, 3252), (2500, 0, 3250), (2500, 3200, 6400)],
)
def test_whole_unit_rounding_at_the_quantum_boundary(peak, quantum, expected):
    document = _document(
        {"ab": _link("A/pop[1]", "B/pop[1]")},
        {"out": _demand("A/pop[1]", "B/pop[1]", peak)},
    )
    assert _capacities(_size(document, headroom=1.3, quantum=quantum)[0]) == {
        "ab": expected
    }


def test_base_minimum_is_applied_after_quantization():
    assert _capacities(_size(_asymmetric(9600), headroom=1.3, quantum=3200)[0]) == {
        "ab": 9600
    }
    assert _capacities(_size(_asymmetric(6500), headroom=1.3, quantum=3200)[0]) == {
        "ab": 6500
    }
    assert _capacities(_size(_asymmetric(9600), quantum=3200, keep_base=False)[0]) == {
        "ab": 6400
    }


def test_without_quantum_provisions_one_whole_model_unit_per_third():
    start = _document(
        {name: _link("A/pop[1]", "B/pop[1]") for name in ("a", "b", "c")},
        {"d": _demand("A/pop[1]", "B/pop[1]", 1)},
    )
    expected = dict.fromkeys(("a", "b", "c"), 1)
    assert _capacities(_size(start, headroom=1, keep_base=False)[0]) == expected
    start["units"] = {"rate": "Mb/s"}
    assert (
        _capacities(_size(start, headroom=1, quantum=0, keep_base=False)[0]) == expected
    )


def test_parallel_links_split_locally_not_equally_over_complete_paths():
    links = {
        f"{a}{b}{i}": _link(f"{a}/pop[1]", f"{b}/pop[1]")
        for a, b, count in (("A", "B", 2), ("A", "C", 1), ("B", "D", 1), ("C", "D", 3))
        for i in range(count)
    }
    start = _document(links, {"d": _demand("A/pop[1]", "D/pop[1]", 120)}, metros="ABCD")
    sized, _ = _size(start, headroom=1.5, quantum=10)
    assert _capacities(sized) == {
        "AB0": 60,
        "AB1": 60,
        "AC0": 60,
        "BD0": 120,
        "CD0": 20,
        "CD1": 20,
        "CD2": 20,
    }


@pytest.mark.parametrize("metric,expected", [(2, (60, 60, 60)), (3, (10, 120, 120))])
def test_metric_and_equal_cost_routes_with_different_hop_counts(metric, expected):
    start = _document(
        {
            "ab": _link("A/pop[1]", "B/pop[1]", metric=metric),
            "ac": _link("A/pop[1]", "C/pop[1]"),
            "cb": _link("C/pop[1]", "B/pop[1]"),
        },
        {
            "first": _demand("A/pop[1]", "B/pop[1]", 50),
            "second": _demand("A/pop[1]", "B/pop[1]", 70),
            "reverse": _demand("B/pop[1]", "A/pop[1]", 20),
        },
        metros="ABC",
    )
    assert _capacities(_size(start, headroom=1, keep_base=False)[0]) == dict(
        zip(("ab", "ac", "cb"), expected, strict=True)
    )


@pytest.mark.parametrize(
    "rate,expected", [(3199.9, 3200), (3200, 3200), (3200.1, 6400)]
)
def test_quantum_boundaries(rate, expected):
    start = _asymmetric()
    start["demands"]["default"]["demands"]["out"]["rate"] = rate
    assert _capacities(_size(start, headroom=1, quantum=3200)[0]) == {"ab": expected}


@pytest.mark.parametrize(("second", "budget"), [(0.9, 1), (0.9000000000000001, 2)])
def test_the_exact_decimal_sum_of_model_rates_at_a_budget_boundary(second, budget):
    start = _asymmetric()
    demands = start["demands"]["default"]["demands"]
    demands["out"]["rate"], demands["back"]["rate"] = 0.1, 0
    demands["extra"] = dict(demands["out"], rate=second)
    # 0.1 + 0.9 is exactly 1; the second case is 1 + 10**-16.
    assert _capacities(_size(start, headroom=1, keep_base=False)[0]) == {"ab": budget}


def test_kept_base_preserves_the_exact_decimal_value_of_a_model_float():
    start = _asymmetric(1e23)
    assert _capacities(_size(start)[0]) == {"ab": 10**23}


def test_quantum_is_in_the_models_unit_and_can_be_fractional():
    start = _asymmetric()
    demands = start["demands"]["default"]["demands"]
    demands["out"]["rate"], demands["back"]["rate"] = 0.91, 0.1
    assert _capacities(_size(start, headroom=1, quantum=0.1, keep_base=False)[0]) == {
        "ab": 1
    }
    start["units"] = {"rate": "Mb/s"}
    demands["out"]["rate"], demands["back"]["rate"] = 910, 100
    assert _capacities(_size(start, headroom=1, quantum=100, keep_base=False)[0]) == {
        "ab": 1000
    }


def test_local_links_use_each_pops_sized_egress_including_unused_corridors():
    start = _document(
        {
            "ab": _link("A/pop[1]", "B/pop[1]", base=100),
            "ac": _link("A/pop[1]", "C/pop[1]", base=200),
            "ab2": _link("A/pop[2]", "B/pop[2]", base=80),
            "dc1": _link("A/dc", "A/pop[1]", kind="dc_to_pop"),
            "dc2": _link("A/pop[2]", "A/dc", kind="dc_to_pop"),
            "intra": _link("A/pop[1]", "A/pop[2]", kind="intra_metro"),
            "other": _link("B/pop[1]", "B/device", kind="unrelated", base=17),
        },
        {
            "local": _demand("A/dc", "A/pop[1]", 500),
            "zero": _demand("A/pop[1]", "B/pop[1]", 0),
        },
        metros="ABC",
        pops=2,
    )
    start["network"]["nodes"]["B"]["nodes"]["device"] = {}
    sized, _ = _size(start, quantum=10, keep_base=False)
    assert _capacities(sized) == {
        "ab": 100,
        "ac": 200,
        "ab2": 80,
        "dc1": 650,
        "dc2": 100,
        "intra": 70,
        "other": 17,
    }


def test_holders_and_their_children_are_not_sized():
    start = _asymmetric()
    wire = _link("A/pop[1]", "B/pop[1]", base=1600, metric=2)
    holder = {
        "ends": ["A", "B"],
        "attrs": {"kind": "inter_metro_corridor"},
        "links": {"w1": wire, "w2": deepcopy(wire)},
    }
    start["network"]["links"]["holder"] = holder
    sized, _ = _size(start, headroom=1.3, quantum=3200)
    document = model_document(sized)
    assert document["network"]["links"]["holder"] == holder
    assert _capacities(sized) == {
        "ab": 6400,
        "holder": 3200,
        "holder/w1": 1600,
        "holder/w2": 1600,
    }
    wire["metric"] = 1
    with pytest.raises(ValueError, match="holder/w1.*explicitly"):
        _size(start)
    document["network"]["links"]["holder"]["capacity"] = 3200
    with pytest.raises(Refused, match="A holder writes no capacity"):
        build_model(document)


def test_disconnected_demand_refuses_without_mutating_the_document():
    start = _document(
        {"ab": _link("A/pop[1]", "B/pop[1]")},
        {"offered": _demand("A/dc", "C/dc", 5)},
        metros="ABC",
    )
    before = deepcopy(start)
    with pytest.raises(
        ValueError, match="no site route from 'A/dc' to 'C/dc'"
    ) as error:
        _size(start)
    assert error.value.__notes__ == ["recipe[0]['sizing']"]
    assert start == before
    start["demands"]["default"]["demands"]["offered"]["rate"] = 0
    assert _capacities(_size(start)[0]) == {"ab": 10}


def test_selects_matrix_and_reads_its_effective_scale():
    start = _asymmetric()
    start["demands"]["choice"] = {
        "scale": 2.5,
        "demands": {"d": _demand("/B/pop[1]", "A/pop[1]", 5)},
    }
    assert _capacities(
        _size(start, matrix="choice", headroom=1, keep_base=False)[0]
    ) == {"ab": 13}
    with pytest.raises(ValueError, match="unknown demand matrix 'other'"):
        _size(start, matrix="other")
    start["demands"]["choice"] = {
        "demands": {"d": {**_demand("A/pop[1]", "B/pop[1]", 5), "count": 0}}
    }
    with pytest.raises(ValueError, match="demand matrix 'choice' is empty"):
        _size(start, matrix="choice")


@pytest.mark.parametrize(("scale", "budget"), [(0.1, 1), (0.10000000000000002, 2)])
def test_written_model_scale_at_the_whole_demand_boundary(scale, budget):
    start = _asymmetric()
    start["demands"]["default"] = {
        "scale": scale,
        "demands": {"d": _demand("A/pop[1]", "B/pop[1]", 10)},
    }
    # Ten times the first scale is exactly 1; the second gives 1 + 2 * 10**-16.
    assert _capacities(_size(start, headroom=1, quantum=1, keep_base=False)[0]) == {
        "ab": budget
    }


@pytest.mark.parametrize(
    "params,message,kind",
    [
        ({"matrix": False}, "matrix must be a nonempty", ValueError),
        ({"headroom": 0.9}, "headroom must be finite and at least 1", ValueError),
        ({"quantum": -1}, "quantum must be finite and at least 0", ValueError),
        ({"dc_to_pop_factor": True}, "dc_to_pop_factor must be finite", ValueError),
        (
            {"intra_metro_factor": "small"},
            "intra_metro_factor must be finite",
            ValueError,
        ),
        ({"keep_base": 1}, "keep_base must be a boolean", ValueError),
        (
            {"split_over_pops": "equal"},
            "split_over_pops must be 'ecmp' or 'even', got 'equal'",
            ValueError,
        ),
        (
            {"enabled": False},
            "unknown option 'enabled'. Step 'sizing' accepts matrix, quantum, "
            "headroom, dc_to_pop_factor, intra_metro_factor, keep_base, "
            "split_over_pops.",
            TypeError,
        ),
    ],
)
def test_invalid_parameters(params, message, kind):
    start = _asymmetric()
    assert _capacities(_size(start)[0]) == {"ab": 3250}
    with pytest.raises(kind, match=message):
        _size(start, **params)


def test_refuses_a_zero_corridor_metric_and_wrong_corridor_role():
    start = _asymmetric()
    assert _capacities(_size(start)[0]) == {"ab": 3250}
    link = start["network"]["links"]["ab"]
    link["metric"] = 0
    with pytest.raises(
        ValueError,
        match="link 'ab': Each corridor must have one positive integer metric",
    ):
        _size(start)
    link["metric"] = 1
    link["ends"][1] = "B/dc"
    with pytest.raises(ValueError, match="link 'ab' has invalid ends"):
        _size(start)
    start["network"]["links"] = {}
    with pytest.raises(ValueError, match="no inter-metro corridor links to size"):
        _size(start)


def test_chain_budgets_derived_by_hand():
    links = {
        f"{a}{b}{i}": _link(f"{a}/pop[{i}]", f"{b}/pop[{i}]")
        for a, b in (("A", "B"), ("B", "C"))
        for i in (1, 2)
    }
    for a in "ABC":
        links[f"{a}-intra"] = _link(f"{a}/pop[1]", f"{a}/pop[2]", kind="intra_metro")
        for i in (1, 2):
            links[f"{a}-dc{i}"] = _link(f"{a}/dc", f"{a}/pop[{i}]", kind="dc_to_pop")
    demands = {
        a + b: _demand(f"{a}/dc", f"{b}/dc", 15000) for a, b in permutations("ABC", 2)
    }
    sized, _ = _size(_document(links, demands, metros="ABC", pops=2), quantum=3200)
    assert _capacities(sized) == {
        "AB1": 22400,
        "AB2": 22400,
        "BC1": 22400,
        "BC2": 22400,
        "A-intra": 19200,
        "B-intra": 38400,
        "C-intra": 19200,
        "A-dc1": 28800,
        "A-dc2": 28800,
        "B-dc1": 54400,
        "B-dc2": 54400,
        "C-dc1": 28800,
        "C-dc2": 28800,
    }


def test_docs_sizing_example():
    path = ROOT / "docs" / "recipes.md"
    section = path.read_text(encoding="utf-8").split(
        "## Size site links from traffic", 1
    )[1]
    code = section.split("```python\n", 1)[1].split("```", 1)[0]
    namespace = {}
    exec(compile(code, str(path), "exec"), namespace)
    assert _capacities(namespace["sized"]) == {"ab": 6400}


def test_a_kept_sending_end_minimum_is_not_reduced():
    start = _asymmetric()
    start["network"]["links"]["ab"]["capacity"] = {"A/pop[1]": 10, "B/pop[1]": 9600}
    assert _capacities(_size(start, quantum=3200)[0]) == {"ab": 9600}


def test_fractional_quantum_must_produce_a_whole_budget():
    start = _asymmetric()
    demands = start["demands"]["default"]["demands"]
    demands["out"]["rate"], demands["back"]["rate"] = 0.21, 0
    assert _capacities(_size(start, headroom=1, keep_base=False)[0]) == {"ab": 1}
    with pytest.raises(
        ValueError, match="link 'ab': budget must be a whole number of model units"
    ):
        _size(start, headroom=1, quantum=0.1, keep_base=False)


def test_demand_requires_one_resolved_site_at_each_end():
    start = _asymmetric()
    assert _capacities(_size(start)[0]) == {"ab": 3250}
    out = start["demands"]["default"]["demands"]["out"]
    out.update(source=["A/dc", "A/pop[1]"], mode="pairwise")
    with pytest.raises(
        ValueError, match="demand 'default/out' must have one site at each end"
    ):
        _size(start)


def test_sizing_follows_the_nearer_pop_even_with_two_equal_corridors():
    links = {f"line{i}": _link(f"A/pop[{i}]", f"B/pop[{i}]") for i in (1, 2)}
    for city in "AB":
        for i in (1, 2):
            links[f"{city}{i}"] = _link(
                f"{city}/dc", f"{city}/pop[{i}]", kind="dc_to_pop", metric=i
            )
    start = _document(links, {"d": _demand("A/dc", "B/dc", 100)}, pops=2)
    start["domains"] = {
        "wan": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}
    }
    assert _capacities(_size(start, headroom=1, dc_to_pop_factor=0)[0]) == {
        "A1": 100,
        "B1": 100,
        "line1": 100,
        "A2": 10,
        "B2": 10,
        "line2": 10,
    }
    start["domains"]["wan"]["forwarding"]["routing"] = "centralized_te"
    even = {**dict.fromkeys(("A1", "B1", "A2", "B2"), 50), "line1": 50, "line2": 50}
    sized, (record,) = _size(
        start, headroom=1, dc_to_pop_factor=0, split_over_pops="even"
    )
    assert _capacities(sized) == even
    assert record["assumptions"] == {"split_over_pops": "even"}


def test_even_split_uses_only_pops_with_the_shortest_route_between_cities():
    links = {
        "near": _link("A/pop[1]", "B/pop[1]", metric=5),
        "far": _link("A/pop[2]", "B/pop[2]", metric=6),
        "cross": _link("B/pop[1]", "B/pop[2]", kind="intra_metro", metric=9),
    }
    for city in "AB":
        for i in (1, 2):
            links[f"{city}{i}"] = _link(
                f"{city}/dc", f"{city}/pop[{i}]", kind="dc_to_pop", metric=4 - i
            )
    start = _document(links, {"d": _demand("A/dc", "B/dc", 100)}, pops=2)
    options = {"dc_to_pop_factor": 0, "intra_metro_factor": 0, "headroom": 1}
    sized, _ = _size(start, split_over_pops="even", **options)
    # The direct link into B's data centre beats the detour over its other PoP.
    assert _capacities(sized) == {
        **dict.fromkeys(links, 10),
        **dict.fromkeys(("A1", "near", "B1"), 100),
    }


EXACT = {"headroom": 1, "dc_to_pop_factor": 0, "intra_metro_factor": 0}


def _two_cities(pops, *, rate=24, **more):
    """Every PoP of A has an equal corridor to B, and a longer link to its DC."""
    links = {
        f"p{i}": _link(f"A/pop[{i}]", f"B/pop[{i}]", metric=3, base=1)
        for i in range(1, pops + 1)
    }
    for city in "AB":
        for i in range(1, pops + 1):
            links[f"{city}{i}"] = _link(
                f"{city}/dc", f"{city}/pop[{i}]", kind="dc_to_pop", metric=4 * i, base=1
            )
    return _document(links | more, {"d": _demand("A/dc", "B/dc", rate)}, pops=pops)


def _some(model, *names):
    capacities = _capacities(model)
    return tuple(capacities[name] for name in names)


def test_even_split_counts_pops_and_not_the_links_to_them():
    second = _link("A/dc", "A/pop[1]", kind="dc_to_pop", base=1)
    sized, _ = _size(_two_cities(3, A1b=second), split_over_pops="even", **EXACT)
    assert _some(sized, "p1", "p2", "p3") == (8, 8, 8)
    assert _some(sized, "A1", "A1b", "A2", "A3") == (4, 4, 8, 8)


def test_even_split_uses_a_pop_that_needs_another_link_within_a_city():
    start = _two_cities(2, across=_link("B/pop[1]", "B/pop[2]", kind="intra_metro"))
    links = start["network"]["links"]
    # The corridors are equally long. Only the way within B differs.
    del links["B2"]
    sized, _ = _size(start, split_over_pops="even", **EXACT)
    assert _some(sized, "p1", "p2", "across", "B1") == (12, 12, 12, 24)
    # The same within A: its DC reaches the second PoP over the first one.
    del links["A2"]
    links["behind"] = _link("A/pop[1]", "A/pop[2]", kind="intra_metro", base=1)
    sized, _ = _size(start, split_over_pops="even", **EXACT)
    assert _some(sized, "p1", "p2", "A1", "behind") == (12, 12, 24, 12)


def test_even_split_gives_the_capacities_of_the_interconnect_study():
    # 25 US cities with two PoPs each, seed 11. The last column is the capacity that
    # the study was made with, when sizing routed between whole cities.
    data = json.loads((Path(__file__).parent / "us25_two_pops.json").read_text())
    nodes, links, expected = {}, {}, {}
    for a, b, metric, base, capacity in data["links"]:
        name = f"{a}:{b}".translate(str.maketrans("/", "-", "[]"))
        inside = a.split("/")[0] == b.split("/")[0]
        kind = "dc_to_pop" if a.endswith("/dc") else "intra_metro"
        links[name] = _link(
            a,
            b,
            metric=metric,
            base=base,
            kind=kind if inside else "inter_metro_corridor",
        )
        expected[name] = capacity
        nodes |= dict.fromkeys((a.split("/")[0], b.split("/")[0]))
    with_dc = data["cities_with_dc"]
    model, _ = run(
        [{"sites": {"pops": 2, "dc_at": with_dc}}],
        steps=STEPS,
        start=build_model(
            {
                "physical": {
                    city: {"attrs": {"kind": "metro", "radius": 10}} for city in nodes
                }
            }
        ),
    )
    start = model_document(model)
    start["network"]["links"] = links
    start["demands"] = {
        "default": {
            "demands": {
                f"{a}-{b}": _demand(f"{a}/dc", f"{b}/dc", rate)
                for one, other, rate in data["rates"]
                for a, b in ((one, other), (other, one))
            }
        }
    }
    study = {
        "headroom": 1.3,
        "quantum": 3200,
        "dc_to_pop_factor": 1.1,
        "intra_metro_factor": 0.8,
    }
    assert _capacities(_size(start, split_over_pops="even", **study)[0]) == expected
    ecmp = _capacities(_size(start, **study)[0])
    assert ecmp["atlanta-dc:atlanta-pop1"] == 60800
    assert ecmp["atlanta-dc:atlanta-pop2"] == 25600


CONTROLLER = {"routing": "centralized_te"}
WEIGHTED = {"routing": "shortest_paths", "multipath": False}
MESHES = {
    "forwarding": {"routing": "shortest_paths"},
    "meshes": {"all": {"demands": "**", "count": 1, "routing": "centralized_te"}},
}


@pytest.mark.parametrize(
    ("domain", "message"),
    [
        ({"forwarding": CONTROLLER}, "routing 'centralized_te'"),
        ({"forwarding": WEIGHTED}, "without equal shares over all shortest paths"),
        (MESHES, "has meshes"),
    ],
)
@pytest.mark.parametrize("later", [False, True])
def test_other_routing_needs_a_stated_split(domain, message, later):
    start = _asymmetric()
    domains = {"wan": {"nodes": "**", **domain}}
    recipe = [{"add": {"domains": domains}}]

    def size(**params):
        steps = [{"sizing": params}]
        entries = steps + recipe if later else recipe + steps
        return run(entries, steps=STEPS, start=build_model(start))

    with pytest.raises(ValueError, match="domain 'wan' has") as error:
        size()
    assert message in str(error.value)
    assert "split_over_pops: even" in str(error.value)
    assert error.value.__notes__ == [f"recipe[{0 if later else 1}]['sizing']"]
    # A step that has returned can only be refused by the type of the error.
    assert isinstance(error.value, Refused) is later
    for split in ("even", "ecmp"):
        _, record = size(split_over_pops=split)
        entry = record[0 if later else 1]
        assert entry["assumptions"] == {"split_over_pops": split}


def test_a_later_controller_is_found_in_a_continued_run():
    model, record = _size(_asymmetric())
    assert record[0]["assumptions"] == {"split_over_pops": "ecmp"}

    def go_on(nodes):
        domains = {"wan": {"nodes": nodes, "forwarding": CONTROLLER}}
        entry = {"add": {"domains": domains}}
        run([entry], steps=STEPS, start=model, prefix=record)

    with pytest.raises(ValueError, match="sizing assumes ECMP") as error:
        go_on("A/**")
    assert error.value.__notes__ == ["recipe[0]['sizing']"]
    # The data centre sends none of the traffic that was sized.
    go_on("A/dc")


def test_a_later_ecmp_domain_fits_the_assumption():
    domain = {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}
    recipe = [{"sizing": {}}, {"add": {"domains": {"wan": domain}}}]
    run(recipe, steps=STEPS, start=build_model(_asymmetric()))


def _then(start, domains, **options):
    recipe = [{"sizing": {**EXACT, **options}}, {"add": {"domains": domains}}]
    return run(recipe, steps=STEPS, start=build_model(start))


def test_a_later_controller_in_a_transit_city_needs_a_stated_split():
    start = _document(
        {
            "ab": _link("A/pop[1]", "B/pop[1]"),
            "one": _link("B/pop[1]", "B/pop[2]", kind="intra_metro"),
            "two": _link("B/pop[1]", "B/pop[2]", kind="intra_metro"),
            "bc": _link("B/pop[2]", "C/pop[1]"),
        },
        {"d": _demand("A/pop[1]", "C/pop[1]", 24)},
        metros="ABC",
        pops=2,
    )
    domains = {
        city: {"nodes": f"{city}/**", "forwarding": {"routing": "shortest_paths"}}
        for city in "AC"
    }
    middle = {"nodes": "B/**", "transit": True}
    domains["B"] = {**middle, "forwarding": {"routing": "shortest_paths"}}
    _then(start, domains)
    domains["B"] = {**middle, "forwarding": CONTROLLER}
    with pytest.raises(ValueError, match="domain 'B' has routing 'centralized_te'"):
        _then(start, domains)
    _then(start, domains, split_over_pops="ecmp")


def test_a_later_controller_where_no_traffic_starts_or_passes_is_accepted():
    start = _two_cities(1)
    back = _demand("B/dc", "A/dc", 0)
    start["demands"]["default"]["demands"]["back"] = back
    domains = {"end": {"nodes": "B/dc", "forwarding": CONTROLLER}}
    _then(start, domains)
    back["rate"] = 1
    with pytest.raises(ValueError, match="domain 'end' has"):
        _then(start, domains)


def test_later_open_r_is_refused_only_if_it_divides_the_traffic_in_another_way():
    start = _two_cities(2)
    domains = {"all": {"nodes": "**", "forwarding": {"routing": "open_r"}}}
    assert _some(_then(start, domains)[0], "p1", "p2") == (24, 1)
    start["network"]["links"]["A1"]["metric"] = {"A/dc": 1, "A/pop[1]": 100}
    with pytest.raises(ValueError, match="Declare them before sizing") as error:
        _then(start, domains)
    assert error.value.__notes__ == ["recipe[0]['sizing']"]
    recipe = [{"add": {"domains": domains}}, {"sizing": EXACT}]
    sized, _ = run(recipe, steps=STEPS, start=build_model(start))
    assert _some(sized, "p1", "p2") == (1, 24)


def test_later_domains_that_close_a_way_are_refused():
    links = {
        "ab": _link("A/pop[1]", "B/pop[1]"),
        "bc": _link("B/pop[1]", "C/pop[1]"),
        "ac": _link("A/pop[1]", "C/pop[1]", metric=5),
    }
    demands = {"d": _demand("A/pop[1]", "C/pop[1]", 24)}
    start = _document(links, demands, metros="ABC")
    policy = {"forwarding": {"routing": "shortest_paths"}}
    domains = {city: {"nodes": f"{city}/**", **policy} for city in "ABC"}
    with pytest.raises(ValueError, match="in another way than sizing assumed"):
        _then(start, domains)
    domains["B"]["transit"] = True
    _then(start, domains)


def test_a_later_rule_that_gives_a_domain_a_controller_is_refused():
    start = _two_cities(3)
    start["domains"] = {"all": {"nodes": "**"}}
    rule = {"domains": "all", "set": {"forwarding": CONTROLLER}}
    later = {"add": {"rules": [rule]}}
    for recipe in ([{"sizing": EXACT}, later], [later, {"sizing": EXACT}]):
        with pytest.raises(ValueError, match="domain 'all' has routing 'centralized"):
            run(recipe, steps=STEPS, start=build_model(start))
    stated = {"sizing": {**EXACT, "split_over_pops": "even"}}
    sized, _ = run([stated, later], steps=STEPS, start=build_model(start))
    assert _some(sized, "p1", "p2", "p3") == (8, 8, 8)


def test_a_run_that_continues_from_a_checkpoint_knows_the_domains_of_sizing():
    start = _two_cities(2)
    start["network"]["links"]["A1"]["metric"] = {"A/dc": 1, "A/pop[1]": 100}
    domains = {"all": {"nodes": "**", "forwarding": {"routing": "open_r"}}}
    seen = []
    with pytest.raises(ValueError, match="in another way than sizing assumed"):
        run(
            [{"sizing": EXACT}, {"add": {"domains": domains}}],
            steps=STEPS,
            start=build_model(start),
            checkpoint=lambda model, record: seen.append((model, record[:])),
        )
    model, record = seen[-1]
    with pytest.raises(ValueError, match="in another way than sizing assumed"):
        run([], steps=STEPS, start=model, prefix=record)


def _shut(model):
    document = model_document(model)
    del document["network"]["links"]["p1"]
    return build_model(document)


@pytest.mark.parametrize(
    "step",
    [
        {"add": {"rules": [{"links": "A2", "set": {"metric": 1}}]}},
        {"add": {"rules": [{"links": "A1", "set": {"metric": 0}}]}},
        {"add": {"rules": [{"demands": "default/d", "set": {"scale": 2}}]}},
        {"shut": {}},
    ],
)
def test_a_later_change_of_the_network_or_the_demand_is_accepted(step):
    start = _two_cities(2)
    for i in (1, 2):
        del start["network"]["links"][f"A{i}"]["metric"]
    start["domains"] = {"all": {"nodes": "**", "forwarding": {"routing": "open_r"}}}
    steps = {**STEPS, "shut": Step(_shut, writes=("network.links",))}
    _, record = run([{"sizing": EXACT}, step], steps=steps, start=build_model(start))
    assert record[0]["assumptions"]["domains"] == {
        "all": {
            "nodes": ["A/dc", "A/pop[1]", "A/pop[2]", "B/dc", "B/pop[1]", "B/pop[2]"],
            "transit": False,
            "open_r": True,
        }
    }


def test_routers_that_replace_a_site_stay_in_its_domains():
    model = build_model(
        {
            "network": {
                "nodes": {"A": {"nodes": {"r1": {}, "r2": {}}}, "B": {}, "C": {}},
                "links": {},
            },
            "domains": {
                "one": {"nodes": ["A/**"], "forwarding": WEIGHTED},
                "two": {"nodes": ["B"], "forwarding": WEIGHTED},
            },
        }
    )
    now = domains_of(model, resolved_network(model))
    then = {
        "one": {"nodes": ["A"], "transit": False, "open_r": False},
        "two": {"nodes": ["B"], "transit": False, "open_r": False},
    }
    assert _recorded(then, now) == now


def test_disconnected_dc_cannot_borrow_a_route_from_its_pop():
    start = _document(
        {"ab": _link("A/pop[1]", "B/pop[1]")},
        {"d": _demand("A/dc", "B/pop[1]", 1)},
    )
    with pytest.raises(ValueError, match="A/dc.*B/pop"):
        _size(start)


def test_sizing_honours_the_load_on_a_transfer_between_pops():
    start = _document(
        {
            "ab": _link("A/pop[1]", "B/pop[1]"),
            "transfer": _link("A/pop[2]", "A/pop[1]", kind="intra_metro"),
        },
        {"out": _demand("A/pop[2]", "B/pop[1]", 120)},
        pops=2,
    )
    start["domains"] = {"label": {"nodes": "**"}}
    sized, _ = _size(start, headroom=1, intra_metro_factor=0)
    assert _capacities(sized) == {"ab": 120, "transfer": 120}
    start["demands"]["default"]["exclude"] = {"links": "transfer"}
    with pytest.raises(ValueError, match="without path exclusions"):
        _size(start)


@pytest.mark.parametrize(
    "policy",
    [{"multipath": False}, {"parallel_edges": False}, {"allocation": "weighted"}],
)
def test_sizing_refuses_non_ecmp_shortest_paths(policy):
    start = _asymmetric()
    start["domains"] = {
        "wan": {"nodes": "**", "forwarding": {"routing": "shortest_paths", **policy}}
    }
    with pytest.raises(ValueError, match="ECMP"):
        _size(start)


@pytest.mark.parametrize("transit", [None, False, True])
def test_transit_depends_on_both_endpoints_of_each_demand(transit):
    start = _document(
        {
            "ab": _link("A/pop[1]", "B/pop[1]"),
            "bc": _link("B/pop[1]", "C/pop[1]"),
            "ac": _link("A/pop[1]", "C/pop[1]", metric=3),
            "access": _link("B/dc", "B/pop[1]", kind="dc_to_pop"),
        },
        {
            "through": _demand("A/pop[1]", "C/pop[1]", 1000),
            "from_b": _demand("B/dc", "C/pop[1]", 50),
            "to_b": _demand("A/pop[1]", "B/dc", 30),
        },
        metros="ABC",
    )
    start["domains"] = {
        city: {"nodes": f"{city}/**", "forwarding": {"routing": "shortest_paths"}}
        for city in "ABC"
    }
    if transit is not None:
        start["domains"]["B"]["transit"] = transit
    sized, _ = _size(start, headroom=1, dc_to_pop_factor=0)
    assert _capacities(sized) == {
        "ab": 1030 if transit else 30,
        "bc": 1050 if transit else 50,
        "ac": 10 if transit else 1000,
        "access": 50,
    }


@pytest.mark.parametrize(
    "policy",
    [
        {"drain": {"soft": {"metric": 1000}, "hard": "exclude"}},
        {"transit": True},
        {"forwarding": {"routing": "open_r", "admission": "none"}},
    ],
)
def test_healthy_ecmp_accepts_equivalent_domain_settings(policy):
    start = _asymmetric()
    start["domains"] = {
        "wan": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}, **policy}
    }
    assert _capacities(_size(start)[0]) == {"ab": 3250}


@pytest.mark.parametrize("metric", [2, 3])
def test_refuse_an_unsized_link_on_any_used_shortest_path(metric):
    start = _asymmetric()
    network = start["network"]
    network["nodes"]["ix"] = {}
    links = network["links"]
    links["ab"]["metric"] = metric
    links["ax"] = {"ends": ["A/pop[1]", "ix"], "capacity": 10}
    assert _capacities(_size(start)[0])["ab"] == 3250
    links["bx"] = {"ends": ["B/pop[1]", "ix"], "capacity": 10, "metric": 3}
    assert _capacities(_size(start)[0])["ab"] == 3250
    links["bx"]["metric"] = 1
    with pytest.raises(ValueError, match="bx.*A/pop.*explicitly"):
        _size(start)


def test_open_r_uses_the_larger_metric_and_requires_both_directions():
    start = _asymmetric()
    network = start["network"]
    network["nodes"]["ix"] = {}
    links = network["links"]
    links["ab"]["metric"] = 3
    links["ax"] = {"ends": ["A/pop[1]", "ix"], "capacity": 10}
    links["bx"] = {
        "ends": ["B/pop[1]", "ix"],
        "capacity": 10,
        "metric": {"B/pop[1]": 5, "ix": 1},
    }
    start["domains"] = {
        "wan": {"nodes": "**", "forwarding": {"routing": "open_r", "admission": "none"}}
    }
    assert _capacities(_size(start)[0])["ab"] == 3250
    links["bx"]["metric"] = 1
    links["bx"]["capacity"] = {"B/pop[1]": 0, "ix": 10}
    assert _capacities(_size(start)[0])["ab"] == 3250
    start["domains"]["wan"]["forwarding"] = {"routing": "shortest_paths"}
    with pytest.raises(ValueError, match="ax.*explicitly"):
        _size(start)


def test_local_metrics_are_read_from_the_sending_end():
    links = {f"line{i}": _link(f"A/pop[{i}]", f"B/pop[{i}]") for i in (1, 2)}
    for city in "AB":
        for i in (1, 2):
            dc, pop = f"{city}/dc", f"{city}/pop[{i}]"
            links[f"{city}{i}"] = _link(
                dc,
                pop,
                kind="dc_to_pop",
                metric={dc: i, pop: 3 - i} if city == "A" else 1,
            )
    start = _document(
        links,
        {"out": _demand("A/dc", "B/dc", 100), "back": _demand("B/dc", "A/dc", 50)},
        pops=2,
    )
    assert _capacities(_size(start, headroom=1, dc_to_pop_factor=0)[0]) == {
        "A1": 100,
        "B1": 100,
        "line1": 100,
        "A2": 50,
        "B2": 50,
        "line2": 50,
    }
