"""Test model-language traffic at the recipe boundary."""

import importlib
import random
import subprocess
import sys
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from itertools import permutations
from math import ulp
from pathlib import Path

import numpy as np
import pytest
import yaml
from netlab_model import Refused, ask, build_model, model_document, write_model
from pyproj import Transformer

from netlab_topogen import run, sites, sizing, traffic

ROOT = Path(__file__).resolve().parents[2]
STEPS = {"sites": sites, "traffic": traffic}
DEFAULT = {"model": "uniform", "seed": 11, "rate_per_power": 1}


def site_model(names="ABC", points=None, *, projection="EPSG:5070"):
    physical = {name: {"attrs": {"kind": "metro"}} for name in names}
    if points is not None:
        geographic = Transformer.from_crs(projection, "EPSG:4326", always_xy=True)
        for (x, y), place in zip(points, physical.values(), strict=True):
            lon, lat = geographic.transform(x, y)
            place["attrs"].update(lat=lat, lon=lon)
    model, _ = run(
        [{"sites": {"pops": 1, "dc_at": list(names)}}],
        steps=STEPS,
        start=build_model({"physical": physical}),
    )
    return model_document(model)


def _connect_dcs(start, cities):
    start["network"]["links"].update(
        {
            f"access{c}": {
                "ends": [f"{c}/dc", f"{c}/pop[1]"],
                "attrs.kind": "dc_to_pop",
                "capacity": 1,
            }
            for c in cities
        }
    )


def generate_model(document, dc_power, **kwargs):
    return run(
        [{"traffic": {**DEFAULT, "dc_power": dc_power, **kwargs}}],
        steps=STEPS,
        start=build_model(document),
    )


def generate(document, dc_power, **kwargs):
    model, records = generate_model(document, dc_power, **kwargs)
    return model_document(model), records


def power(names="ABC", mw=110):
    return {f"{name}/dc": mw for name in names}


def matrix(document, name="default"):
    return list(document["demands"][name]["demands"].values())


def rates(rows):
    return {(r["source"], r["destination"], r["priority"]): r["rate"] for r in rows}


def both(a, b, rate, priority=0):
    return {
        (f"{a}/dc", f"{b}/dc", priority): rate,
        (f"{b}/dc", f"{a}/dc", priority): rate,
    }


def test_uniform_six_directed_demands_of_100():
    start = site_model()
    before = deepcopy(start)
    mw = {"A/dc": 100, "B/dc": 200, "C/dc": 300}
    document, (record,) = generate(start, mw)
    expected = {(a, b, 0): 100 for a, b in permutations(mw, 2)}
    assert rates(matrix(document)) == expected
    assert (
        len(matrix(document)) == 6 and sum(r["rate"] for r in matrix(document)) == 600
    )
    for row in matrix(document):
        assert row == {
            "source": row["source"],
            "destination": row["destination"],
            "priority": 0,
            "rate": 100,
        }
    assert {k: v for k, v in document.items() if k != "demands"} == before == start
    assert record["parameters"] == DEFAULT | {"dc_power": mw}
    assert record["input_digests"] == {}


def test_uniform_reports_rates_in_the_documents_unit_and_splits_by_priority():
    start = site_model("AB")
    start["units"] = {"rate": "Mb/s"}
    document, _ = generate(
        start,
        {"A/dc": 0.1, "B/dc": 0.2},
        rate_per_power=100,
        priority_ratios={"5": 0.2, "1": 0.8, "0": 0},
    )
    rows = matrix(document)
    # 0.03 Gb/s = 30 Mb/s, dividing two directions yields 15 before weighting.
    assert rates(rows) == both("A", "B", 12, 1) | both("A", "B", 3, 5)
    assert [row["priority"] for row in rows] == [1, 1, 5, 5]
    assert document["units"] == start["units"]


def test_without_pair_sets_each_direction_and_priority_is_a_demand():
    start, shares = site_model("ABC"), {"0": 0.25, "2": 0.75}
    flat, _ = generate(start, power("ABC"), priority_ratios=shares)
    sets, _ = generate(start, power("ABC"), priority_ratios=shares, pair_sets=True)
    ways = [(a, b) for a in "ABC" for b in "ABC" if a != b]
    demands = flat["demands"]["default"]["demands"]
    assert [
        (name, row["source"], row["destination"], row["priority"])
        for name, row in demands.items()
    ] == [
        (f"pair-{index}", f"{a}/dc", f"{b}/dc", priority)
        for index, (priority, (a, b)) in enumerate(
            ((priority, way) for priority in (0, 2) for way in ways), 1
        )
    ]
    # Both ways of writing hold the same demands.
    grouped = [
        row
        for pair in sets["demands"]["default"]["demands"].values()
        for row in pair["demands"].values()
    ]
    assert sorted(map(str, grouped)) == sorted(map(str, demands.values()))


def test_each_pair_is_a_set_of_both_directions_and_every_priority():
    document, _ = generate(
        site_model("ABC"),
        power("ABC"),
        priority_ratios={"0": 0.25, "2": 0.75},
        pair_sets=True,
    )
    pairs = document["demands"]["default"]["demands"]
    ends = {"pair-1": "AB", "pair-2": "AC", "pair-3": "BC"}
    assert pairs.keys() == ends.keys()
    for name, (a, b) in ends.items():
        assert {
            key: (row["source"], row["destination"], row["priority"])
            for key, row in pairs[name]["demands"].items()
        } == {
            f"{way}-p{priority}": (f"{x}/dc", f"{y}/dc", priority)
            for way, x, y in (("there", a, b), ("back", b, a))
            for priority in (0, 2)
        }


def test_a_rule_on_the_pairs_draws_one_factor_for_each_pair():
    document, _ = generate(
        site_model("ABC"),
        power("ABC"),
        priority_ratios={"0": 0.25, "2": 0.75},
        pair_sets=True,
    )
    scale = {"mean": 1, "distribution": "lognormal", "sigma": 0.3}
    document["rules"] = [{"demands": "default/*", "set": {"scale": scale}}]
    document["domains"] = {
        "all": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}
    }
    document["questions"] = {
        "placed": {
            "type": "placement",
            "demands": "default",
            "iterations": 3,
            "seed": 1,
        }
    }
    request = ask(build_model(document), "placed")
    assert [drawn.address for drawn in request.demands.drawn_scales] == [
        "default/pair-1",
        "default/pair-2",
        "default/pair-3",
    ]
    names = request.model.demands.address(request.demands.rows)
    for case in (1, 2, 3):
        factors = {}
        for name, amount, mean in zip(
            names,
            request.case_amounts(0, case),
            request.case_amounts(0, 0),
            strict=True,
        ):
            factors.setdefault(name.rpartition("/")[0], set()).add(amount / mean)
        assert len(factors) == 3 and all(len(found) == 1 for found in factors.values())
        assert len(set.union(*factors.values())) == 3


@pytest.mark.parametrize("model", ["uniform", "gravity", "random_hose"])
def test_generated_pair_rate_preserves_wide_decimal_recipe_power(model):
    start = site_model("AB", points=((0, 0), (1000, 0)))
    document, _ = generate(start, power("AB", 1e23), model=model)
    # The single pair carries the two equal DC offers, half in each direction.
    assert rates(matrix(document)) == both("A", "B", 10**23)


@pytest.mark.parametrize("model", ["uniform", "gravity", "random_hose"])
@pytest.mark.parametrize(
    ("params", "expected", "budget"),
    [
        ({"rate_per_power": 0.07}, {0: 7}, 7),
        ({"priority_ratios": {"0": 0.07, "1": 0.93}}, {0: 7, 1: 93}, 100),
    ],
)
def test_single_pair_decimal_rates_and_sized_budget_agree_across_models(
    model, params, expected, budget
):
    start = site_model("AB", ((0, 0), (1000, 0)))
    start["network"]["links"] = {
        "ab": {
            "ends": ["A/pop[1]", "B/pop[1]"],
            "attrs.kind": "inter_metro_corridor",
            "capacity": 1,
        }
    }
    _connect_dcs(start, "AB")
    document, _ = generate(start, power("AB", 100), model=model, **params)
    # One pair, split symmetrically: 100 * 0.07 is 7, and 100 * 0.93 is 93.
    assert rates(matrix(document)) == {
        key: rate
        for priority, offered in expected.items()
        for key, rate in both("A", "B", offered, priority).items()
    }
    sized, _ = run(
        [{"sizing": {"headroom": 1, "quantum": 1}}],
        steps={"sizing": sizing},
        start=build_model(document),
    )
    assert model_document(sized)["network"]["links"]["ab"]["capacity"] == budget


@pytest.mark.parametrize("model", ["gravity", "random_hose"])
def test_pair_quantum_uses_exact_decimal_steps(model):
    start = site_model("AB", ((0, 0), (1000, 0)))
    document, _ = generate(
        start,
        power("AB", 0.15),
        model=model,
        rounding=0.1,
        rounding_policy="ceil",
    )
    # Exactly three 0.1-unit steps cover the pair's total of 0.3.
    assert rates(matrix(document)) == both("A", "B", 0.15)


@pytest.mark.parametrize(
    ("powers", "rate", "alpha", "expected"),
    [
        ((0.1, 0.2, 0.3), 1100, 1, (60, 90, 180)),
        ((0.01, 0.04, 0.09), 1100, 0.5, (14, 21, 42)),
        ((0.00032, 0.00243, 0.03125), 31000, 0.2, (102, 170, 255)),
    ],
)
def test_rational_gravity_weights_preserve_whole_budgets(powers, rate, alpha, expected):
    start = site_model("ABC", ((0, 0), (200, 0), (400, 0)))
    start["network"]["links"] = {
        a + b: {
            "ends": [f"{a}/pop[1]", f"{b}/pop[1]"],
            "attrs.kind": "inter_metro_corridor",
            "capacity": 1,
        }
        for a, b in (("A", "B"), ("A", "C"), ("B", "C"))
    }
    _connect_dcs(start, "ABC")
    document, _ = generate(
        start,
        {f"{site}/dc": mw for site, mw in zip("ABC", powers, strict=True)},
        model="gravity",
        rate_per_power=rate,
        gravity={"alpha": alpha, "beta": 1},
    )
    sized, _ = run(
        [{"sizing": {"headroom": 1, "quantum": 1}}],
        steps={"sizing": sizing},
        start=build_model(document),
    )
    sized = model_document(sized)
    # All distances clamp to 1 km. The first two cases divide 330 and 77
    # in the ratio 2:3:6. The fifth roots .2/.3/.5 divide 527 in the ratio
    # 6:10:15.
    assert {
        name: link["capacity"]
        for name, link in sized["network"]["links"].items()
        if not name.startswith("access")
    } == dict(zip(("AB", "AC", "BC"), expected, strict=True))
    ab, ac, bc = expected
    assert rates(matrix(document)) == (
        both("A", "B", ab) | both("A", "C", ac) | both("B", "C", bc)
    )


def test_gravity_normalizes_rational_weights_and_exact_binary_jitter(monkeypatch):
    start = site_model("ABC", ((0, 0), (10000, 0), (30000, 0)))
    draws = iter((0.1, 0.2, 0.7))
    monkeypatch.setattr(random.Random, "lognormvariate", lambda *args: next(draws))
    document, _ = generate(
        start,
        power("ABC", 1),
        model="gravity",
        rate_per_power=7,
        gravity={"jitter_stddev": 0.2},
    )
    # Equal input power, distances 10/30/20 km, and the three fixed draws.
    # There are 21 units to distribute in both directions together.
    ab = Fraction(1, 10) * Fraction(0.1)
    ac = Fraction(1, 30) * Fraction(0.2)
    bc = Fraction(1, 20) * Fraction(0.7)
    half_per_weight = Fraction(21, 2) / (ab + ac + bc)
    assert rates(matrix(document)) == (
        both("A", "B", float(ab * half_per_weight))
        | both("A", "C", float(ac * half_per_weight))
        | both("B", "C", float(bc * half_per_weight))
    )


def test_random_hose_adds_fitted_directions_before_exact_normalization(monkeypatch):
    start = site_model("ABC", ((0, 0), (1000, 0), (2000, 0)))
    module = importlib.import_module("netlab_topogen._traffic")

    def fitted(_weights, margins):
        assert margins.tolist() == [0.3, 0.35, 0.35]
        return np.array([[0, 0.1, 0.2], [0.2, 0, 0.15], [0.1, 0.25, 0]])

    monkeypatch.setattr(module, "_fit_random_hose", fitted)
    document, _ = generate(
        start,
        {"A/dc": 3, "B/dc": 3.5, "C/dc": 3.5},
        model="random_hose",
        rate_per_power=1.3,
    )
    # This numerical fit sums nominally to one. The binary values do not.
    # Sum each direction as a fraction before sharing the exact offer of 13.
    ab = Fraction(0.1) + Fraction(0.2)
    bc = Fraction(0.15) + Fraction(0.25)
    half_per_weight = Fraction(13, 2) / (2 * ab + bc)
    assert rates(matrix(document)) == (
        both("A", "B", float(ab * half_per_weight))
        | both("A", "C", float(ab * half_per_weight))
        | both("B", "C", float(bc * half_per_weight))
    )


@pytest.mark.parametrize("model", ["uniform", "gravity", "random_hose"])
def test_empty_inventory_writes_no_demands(model):
    start = site_model("A")
    del start["network"]["nodes"]["A"]["nodes"]["dc"]
    doc, _ = generate(start, {}, model=model)
    assert doc["demands"] == {}


@pytest.mark.parametrize("model", ["uniform", "random_hose"])
def test_zero_offer_writes_no_demands(model):
    assert generate(site_model("A"), power("A", 0), model=model)[0]["demands"] == {}


def test_uniform_refuses_positive_offer_from_one_dc():
    assert generate(site_model("A"), power("A", 0))[0]["demands"] == {}
    with pytest.raises(ValueError, match="requires at least two DCs") as error:
        generate(site_model("A"), power("A"))
    assert error.value.__notes__ == ["recipe[0]['traffic']"]


@pytest.mark.parametrize(
    ("mw", "message"),
    [
        ({"A/dc": 1}, "missing power for DCs: \\['B/dc'\\]"),
        (power("ABC"), "nodes that are not DCs: \\['C/dc'\\]"),
        ({"A/dc": 1, "B/dc": 2, "B/pop[1]": 3}, "nodes that are not DCs"),
        ({"A/dc": 1, "B/dc": -1}, "must be a finite nonnegative number"),
        ({"A/dc": 1, "B/dc": True}, "must be a finite nonnegative number"),
    ],
)
def test_power_map_must_name_all_and_only_dcs(mw, message):
    start = site_model("AB")
    before = deepcopy(start)
    assert rates(matrix(generate(start, power("AB", 6))[0])) == both("A", "B", 6)
    with pytest.raises(ValueError, match=message):
        generate(start, mw)
    assert start == before


def test_gravity_reads_centre_distance_not_route_or_site_link_length():
    for x, expected_ac, expected_ab, expected_bc in [
        (200000, 33, 66, 66),
        (300000, 30, 90, 45),
    ]:
        start = site_model(points=[(0, 0), (100000, 0), (x, 0)])
        # The carrier geometry can meander so both sets of routes can be 300 km.
        start["physical"]["ac"] = {"ends": ["A", "C"], "length": 300}
        start["network"]["links"] = {
            "ac": {"ends": ["A/dc", "C/dc"], "metric": 999, "capacity": 12}
        }
        doc, _ = generate(start, power(), model="gravity")
        expected = (
            both("A", "C", expected_ac)
            | both("A", "B", expected_ab)
            | both("B", "C", expected_bc)
        )
        assert rates(matrix(doc)) == pytest.approx(expected)
        distances = {
            frozenset((r["source"], r["destination"])): r["attrs"]["euclidean_distance"]
            for r in matrix(doc)
        }
        assert distances == {
            frozenset(("A/dc", "B/dc")): 100,
            frozenset(("A/dc", "C/dc")): x // 1000,
            frozenset(("B/dc", "C/dc")): x // 1000 - 100,
        }
        assert doc["network"]["links"] == start["network"]["links"]


def test_gravity_projects_geographic_degrees_without_census_metadata():
    start = site_model("AB")
    # At 23 degrees north the Albers cone radius is about 9,948 km and
    # the angle between these meridians is about 0.0105 radians.
    # Their projected chord is about 104.5 km, so ceil gives 105.
    start["physical"]["A"]["attrs"].update(lat=23, lon=-96)
    start["physical"]["B"]["attrs"].update(lat=23, lon=-95)
    document, _ = generate(start, power("AB"), model="gravity")
    assert rates(matrix(document)) == both("A", "B", 110)
    assert {row["attrs"]["euclidean_distance"] for row in matrix(document)} == {105}


def test_gravity_uses_the_census_projection_and_rounding_parameters():
    # Inverse Web Mercator labels the endpoints in degrees, not in metres.
    start = site_model("AB", [(0, 0), (200000.04, 0)], projection="EPSG:3857")
    args = {"model": "gravity", "target_crs": "EPSG:3857"}
    rounded, _ = generate(start, power("AB"), **args)
    precise, _ = generate(start, power("AB"), coordinate_precision=2, **args)
    assert {row["attrs"]["euclidean_distance"] for row in matrix(rounded)} == {200}
    assert {row["attrs"]["euclidean_distance"] for row in matrix(precise)} == {201}


@pytest.mark.parametrize("model", ["gravity", "random_hose"])
def test_distance_models_take_the_nearest_enclosing_metro(model):
    start = site_model("AIB", [(0, 0), (100000, 0), (200000, 0)])
    physical = start["physical"]
    inner = physical.pop("I")
    physical["A"].setdefault("physical", {}).update({"inner": inner})
    inner["physical"] = {"site": {"physical": {"room": {}}}}
    physical["B"].setdefault("physical", {}).setdefault("dc", {})
    nodes = start["network"]["nodes"]
    del nodes["I"]
    nodes["A"]["nodes"]["dc"]["location"] = "A/inner/site/room"
    nodes["B"]["nodes"]["dc"]["location"] = "B/dc"
    # At the outer centre A the distance would be 200 km, at the site it is unset.
    same, _ = generate(start, power("AB"), model=model)
    assert rates(matrix(same)) == both("A", "B", 110)
    assert {row["attrs"]["euclidean_distance"] for row in matrix(same)} == {100}
    physical["outside"] = {"physical": {"site": {}}}
    nodes["A"]["nodes"]["dc"]["location"] = "outside/site"
    with pytest.raises(ValueError, match="'A/dc' has no enclosing metro place"):
        generate(start, power("AB"), model=model)


def test_gravity_retains_union_of_top_partners():
    start = site_model(points=[(0, 0), (100000, 0), (300000, 0)])
    document, _ = generate(
        start, power(), model="gravity", gravity={"max_partners_per_dc": 1}
    )
    # A and B choose each other; C chooses B. Relative kept weights 1 and 1/2.
    assert rates(matrix(document)) == both("A", "B", 110) | both("B", "C", 55)


def test_gravity_uses_both_dc_masses_and_the_distance_exponent():
    start = site_model(points=[(0, 0), (100000, 0), (200000, 0)])
    document, _ = generate(
        start,
        {"A/dc": 2, "B/dc": 4, "C/dc": 6},
        model="gravity",
        gravity={"alpha": 2, "beta": 2},
    )
    # Unnormalized weights after cancelling their common denominator:
    # AB = 4*16, AC = 4*36/4, BC = 16*36. Split the rate of 12 two ways.
    expected = (
        both("A", "B", 6 * 64 / 676)
        | both("A", "C", 6 * 36 / 676)
        | both("B", "C", 6 * 576 / 676)
    )
    assert rates(matrix(document)) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("policy", "ac", "other"), [("floor", 3, 7), ("nearest", 3, 7), ("ceil", 4, 7)]
)
def test_rounding_uses_pair_quantum_and_distributes_positive_residual(
    policy, ac, other
):
    start = site_model(points=[(0, 0), (100000, 0), (200000, 0)])
    # Pair totals are 13.2, 6.6 and 13.2 before quantization.
    document, _ = generate(
        start,
        power(mw=11),
        model="gravity",
        rounding=2,
        rounding_policy=policy,
    )
    assert rates(matrix(document)) == both("A", "C", ac) | both("A", "B", other) | both(
        "B", "C", other
    )


def test_minimum_distance_and_same_metro_exclusion():
    start = site_model("AB", [(0, 0), (100000, 0)])
    start["physical"]["A"].setdefault("physical", {}).update({"second": {}})
    start["physical"]["A"]["physical"].setdefault("dc", {})
    start["network"]["nodes"]["A"]["nodes"]["dc"]["location"] = "A/dc"
    start["network"]["nodes"]["A"]["nodes"]["second"] = {
        "location": "A/second",
        "attrs": {"role": "dc"},
    }
    mw = power("AB", 10) | {"A/second": 10}
    options = {"min_distance": 100}
    doc, _ = generate(start, mw, model="gravity", gravity=options)
    assert rates(matrix(doc)) == {(a, b, 0): 5 for a, b in permutations(mw, 2)}
    assert {r["attrs"]["euclidean_distance"] for r in matrix(doc)} == {100}
    doc, _ = generate(
        start, mw, model="gravity", gravity=options | {"exclude_same_metro": True}
    )
    assert rates(matrix(doc)) == both("A", "B", 7.5) | {
        ("A/second", "B/dc", 0): 7.5,
        ("B/dc", "A/second", 0): 7.5,
    }


@pytest.mark.parametrize("model", ["gravity", "random_hose"])
def test_distance_models_refuse_missing_metro_coordinates(model):
    start = site_model("AB", [(0, 0), (100000, 0)])
    assert len(matrix(generate(start, power("AB"), model=model)[0])) == 2
    del start["physical"]["B"]["attrs"]["lon"]
    with pytest.raises(
        ValueError, match="'B' must state valid attrs.lat and attrs.lon"
    ):
        generate(start, power("AB"), model=model)


def test_traffic_uses_the_sites_metro_selector(monkeypatch):
    module = importlib.import_module("netlab_topogen._traffic")
    start = site_model("AB", [(0, 0), (100000, 0)])
    monkeypatch.setattr(module, "_metro_places", lambda model: ["A"])
    with pytest.raises(ValueError, match="DC 'B/dc' has no enclosing metro place"):
        generate(start, power("AB"), model="gravity")


def test_random_hose_boundary_star_matches_margins_and_refuses_infeasible():
    start = site_model(points=[(0, 0), (100000, 0), (200000, 0)])
    doc, _ = generate(start, {"A/dc": 17, "B/dc": 14, "C/dc": 3}, model="random_hose")
    assert rates(matrix(doc)) == both("A", "B", 14) | both("A", "C", 3)
    with pytest.raises(ValueError, match="one DC exceeds all peers combined"):
        generate(start, {"A/dc": 4, "B/dc": 1, "C/dc": 1}, model="random_hose")
    with pytest.raises(ValueError, match="one DC exceeds all peers combined"):
        generate(
            start,
            {"A/dc": 1.0000000000000002, "B/dc": 0.5, "C/dc": 0.5},
            model="random_hose",
        )


@pytest.mark.parametrize("tilt", [0, 1])
def test_random_hose_excludes_same_metro_and_refuses_infeasible_margins(tilt):
    start = site_model("AB", [(0, 0), (100000, 0)])
    start["network"]["nodes"]["A"]["nodes"]["second"] = {
        "location": "A",
        "attrs": {"role": "dc"},
    }
    options = {"tilt_exponent": tilt, "exclude_same_metro": True}
    with pytest.raises(
        ValueError, match=r"metro 'A' exceeds all other metros combined"
    ):
        generate(
            start,
            {"A/dc": 3, "A/second": 1, "B/dc": 2},
            model="random_hose",
            random_hose=options,
        )
    doc, _ = generate(
        start,
        {"A/dc": 3, "A/second": 1, "B/dc": 4},
        model="random_hose",
        random_hose=options,
    )
    assert rates(matrix(doc)) == both("A", "B", 3) | {
        ("A/second", "B/dc", 0): 1,
        ("B/dc", "A/second", 0): 1,
    }


@pytest.mark.parametrize("tilt", [0, 1])
@pytest.mark.parametrize("largest", [30, 29.99999999999])
def test_random_hose_keeps_the_star_at_and_near_the_margin_boundary(tilt, largest):
    start = site_model("ABCD")
    for i, name in enumerate("ABCD"):
        start["physical"][name]["attrs"].update(lat=35 + i, lon=-100 + 2 * i)
    offered = power("ABCD", 10) | {"A/dc": largest}
    options = {"tilt_exponent": tilt}
    baseline, _ = generate(
        start, offered, model="random_hose", seed=3, random_hose=options
    )
    excluded, _ = generate(
        start,
        offered,
        model="random_hose",
        seed=3,
        random_hose=options | {"exclude_same_metro": True},
    )
    each = float((Fraction(str(largest)) + 30) / 6)
    expected = both("A", "B", each) | both("A", "C", each) | both("A", "D", each)
    assert rates(matrix(excluded)) == rates(matrix(baseline)) == expected


def test_random_hose_near_star_ignores_a_zero_margin_dc_in_the_largest_metro():
    start = site_model("ABCD", [(0, 0), (100000, 0), (200000, 0), (300000, 0)])
    start["network"]["nodes"]["A"]["nodes"]["idle"] = {
        "location": "A",
        "attrs": {"role": "dc"},
    }
    offered = power("ABCD", 10) | {"A/dc": 29.99999999999, "A/idle": 0}
    baseline, _ = generate(start, offered, model="random_hose")
    excluded, _ = generate(
        start, offered, model="random_hose", random_hose={"exclude_same_metro": True}
    )
    assert rates(matrix(excluded)) == rates(matrix(baseline))


@pytest.mark.parametrize("tilt", [0, 1])
def test_random_hose_fits_a_balanced_metro_near_the_single_dc_boundary(tilt):
    metros = {"a": "A", "b": "M", "c": "M", "d": "D"}
    start = {
        "physical": {
            metro: {"attrs": {"kind": "metro", "lat": 35 + i, "lon": -100 + 2 * i}}
            for i, metro in enumerate("ADM")
        },
        "network": {
            "nodes": {
                dc: {"location": metro, "attrs.role": "dc"}
                for dc, metro in metros.items()
            }
        },
    }
    offered = {"a": 29.999999999999, "b": 15, "c": 15, "d": 1e-12}
    document, _ = generate(
        start,
        offered,
        model="random_hose",
        seed=1,
        random_hose={"exclude_same_metro": True, "tilt_exponent": tilt},
    )
    rows = matrix(document)
    assert len(rows) == 8
    for row in rows:
        assert {metros[row["source"]], metros[row["destination"]]} in (
            {"A", "M"},
            {"D", "M"},
        )
    for field in ("source", "destination"):
        observed = [
            sum(row["rate"] for row in rows if row[field] == dc) for dc in offered
        ]
        np.testing.assert_allclose(
            observed,
            list(offered.values()),
            rtol=1e-9,
            atol=sum(offered.values()) * 1e-12,
        )


def test_random_hose_same_metro_exclusion_can_fit_a_small_peer_at_the_margin_boundary():
    start = site_model("ABC", [(0, 0), (100000, 0), (200000, 0)])
    start["network"]["nodes"]["A"]["nodes"]["second"] = {
        "location": "A",
        "attrs": {"role": "dc"},
    }
    offered = {"A/dc": 9.999999999999, "A/second": 1e-12, "B/dc": 5, "C/dc": 5}
    doc, _ = generate(
        start, offered, model="random_hose", random_hose={"exclude_same_metro": True}
    )
    rows = matrix(doc)
    assert len(rows) == 8
    for dc, rate in offered.items():
        assert sum(row["rate"] for row in rows if row["source"] == dc) == pytest.approx(
            rate, rel=1e-9, abs=1e-25
        )


def test_random_hose_never_fits_same_metro_pairs_with_room_on_other_peers():
    start = site_model("ABC", [(0, 0), (100000, 0), (200000, 0)])
    start["network"]["nodes"]["A"]["nodes"]["second"] = {
        "location": "A",
        "attrs": {"role": "dc"},
    }
    offered = {"A/dc": 2, "A/second": 2, "B/dc": 4, "C/dc": 4}
    doc, _ = generate(
        start, offered, model="random_hose", random_hose={"exclude_same_metro": True}
    )
    rows = matrix(doc)
    assert len(rows) == 10
    for row in rows:
        assert row["source"].split("/")[0] != row["destination"].split("/")[0]
    for dc, rate in offered.items():
        assert sum(row["rate"] for row in rows if row["source"] == dc) == pytest.approx(
            rate
        )


@pytest.mark.parametrize("model", ["gravity", "random_hose"])
@pytest.mark.parametrize("alias", [False, True])
def test_distance_and_rounding_use_model_units(model, alias):
    start = site_model("AB", [(0, 0), (100050, 0)])
    for length, rate, distance, scale in (
        ("km", "Gb/s", 101, 1),
        ("m", "Mb/s", 100050, 1000),
    ):
        start["vars"] = {"distance_unit": length, "bandwidth_unit": rate}
        start["units"] = (
            {"length": "$distance_unit", "rate": "$bandwidth_unit"}
            if alias
            else {"length": length, "rate": rate}
        )
        doc, _ = generate(
            start,
            power("AB", 1),
            model=model,
            rate_per_power=1.6 * scale,
            rounding=scale,
            **{model: {"min_distance": 5 * scale}},
        )
        assert rates(matrix(doc)) == both("A", "B", 1.5 * scale)
        assert {row["attrs"]["euclidean_distance"] for row in matrix(doc)} == {distance}


def test_random_hose_seeded_samples_are_repeatable_symmetric_and_keep_margins():
    start = site_model("ABCD", [(0, 0), (100000, 0), (200000, 0), (300000, 0)])
    args = {"model": "random_hose", "samples": 2, "matrix": "sample"}
    given, _ = generate(start, power("ABCD", 30), **args)
    assert given == generate(start, power("ABCD", 30), **args)[0]
    other, _ = generate(start, power("ABCD", 30), **args, seed=12)
    assert list(given["demands"]) == list(other["demands"]) == ["sample_1", "sample_2"]
    for name in given["demands"]:
        distribution = rates(matrix(given, name))
        assert distribution != rates(matrix(other, name))
        assert len(distribution) == 12
        for (a, b, priority), volume in distribution.items():
            assert a != b and priority == 0 and volume > 0
            assert distribution[b, a, priority] == volume
        for dc in power("ABCD"):
            assert sum(
                v for (a, _, _), v in distribution.items() if a == dc
            ) == pytest.approx(30)
    assert rates(matrix(given, "sample_1")) != rates(matrix(given, "sample_2"))


def test_gravity_jitter_seed_changes_rates_not_total():
    start = site_model(points=[(0, 0), (100000, 0), (200000, 0)])
    args = {"model": "gravity", "gravity": {"jitter_stddev": 0.4}}
    first, _ = generate(start, power(), **args)
    second, _ = generate(start, power(), **args, seed=12)
    assert first == generate(start, power(), **args)[0]
    assert rates(matrix(first)) != rates(matrix(second))
    for doc in (first, second):
        assert sum(r["rate"] for r in matrix(doc)) == pytest.approx(330)


@pytest.mark.parametrize("seed", [11, 12])
def test_three_equal_dc_margins_fix_every_directed_random_hose_demand(seed):
    # Three symmetric margins of 150 W * 200 units/W fix each direction to 15000.
    names = "ABC"
    start = site_model(names, [(0, 0), (300000, 0), (600000, 0)])
    document, _ = generate(
        start,
        power(names, 150),
        model="random_hose",
        seed=seed,
        rate_per_power=200,
        rounding=100,
        random_hose={
            "tilt_exponent": 0.5,
            "beta": 1.0,
            "min_distance": 200,
            "carve_top_k": 3,
        },
    )
    demands = matrix(document)
    assert len(demands) == 6
    assert {
        (d["source"], d["destination"]): (
            d["priority"],
            d["rate"],
            d["attrs"]["euclidean_distance"],
        )
        for d in demands
    } == {
        (f"{a}/dc", f"{b}/dc"): (0, 15000, 300 * abs(ord(a) - ord(b)))
        for a, b in permutations(names, 2)
    }


# Seeded bidirectional rates in DC address order.
# Each tuple stores the pair, distance, and rates for priorities 0 and 2.
SEEDED_DRAWS = {
    ("gravity", 11): (
        ("AB", 100, 5.857791653419793, 15.652363769508474),
        ("AC", 203, 1.951751996719314, 5.009118507032939),
        ("BC", 105, 5.61381113593342, 20.120320743647245),
        ("BD", 340, 0.42206279082551446, 1.6737542218980352),
        ("CD", 256, 1.1545824231019586, 2.5444427579133038),
    ),
    ("gravity", 12): (
        ("AB", 100, 6.721039201185195, 20.74244510901587),
        ("AC", 203, 1.8017573928674038, 3.8472028401530007),
        ("BC", 105, 4.836156847284375, 16.33190928808552),
        ("BD", 340, 0.39697532460617413, 1.7002601320081148),
        ("CD", 256, 1.2440712340568527, 2.3781826307374985),
    ),
    ("random_hose", 11): (
        ("AB", 100, 3.252574138401768, 9.757722415205304),
        ("AD", 415, 4.247425863634815, 12.742277590904445),
        ("BC", 105, 4.247425861598232, 12.742277584794696),
        ("CD", 256, 3.252574136365186, 9.757722409095557),
    ),
    ("random_hose", 12): (
        ("AB", 100, 5.334954127868779, 16.004862383606337),
        ("AD", 415, 2.1650458706743514, 6.495137612023054),
        ("BC", 105, 2.1650458721312207, 6.495137616393662),
        ("CD", 256, 5.334954129325649, 16.004862387976946),
    ),
}


@pytest.mark.parametrize(("model", "seed"), SEEDED_DRAWS)
def test_seeded_weighting_uses_address_order(model, seed):
    names = "DBAC"
    start = site_model(names, [(330000, 250000), (100000, 0), (0, 0), (200000, 30000)])
    params = (
        {"gravity": {"beta": 2.0, "max_partners_per_dc": 2, "jitter_stddev": 0.2}}
        if model == "gravity"
        else {"random_hose": {"tilt_exponent": 0.5, "beta": 2.0, "carve_top_k": 2}}
    )
    params.update(model=model, seed=seed, priority_ratios={"0": 0.25, "2": 0.75})
    first, _ = generate(start, power(names, 30), **params)
    expected = [
        (f"{a}/dc", f"{b}/dc", priority, km, (p0 if priority == 0 else p2))
        for priority in (0, 2)
        for pair, km, p0, p2 in SEEDED_DRAWS[model, seed]
        for a, b in (pair, pair[::-1])
    ]
    actual = [
        (
            row["source"],
            row["destination"],
            row["priority"],
            row["attrs"]["euclidean_distance"],
            row["rate"],
        )
        for row in matrix(first)
    ]
    assert [row[:4] for row in actual] == [row[:4] for row in expected]
    # The reference normalizes and sums in binary floats. The recipe uses exact
    # intermediates, so compare the written results within eight ulps.
    for got, want in zip(actual, expected, strict=True):
        assert abs(got[4] - want[4]) <= 8 * ulp(want[4]), (got, want)

    for section in (start["physical"], start["network"]["nodes"]):
        reordered = dict(reversed(list(section.items())))
        section.clear()
        section.update(reordered)
    second, _ = generate(start, power(names[::-1], 30), **params)
    assert matrix(first) == matrix(second)


@pytest.mark.parametrize(
    ("params", "error", "message"),
    [
        ({"model": "other"}, ValueError, "unknown traffic model"),
        ({"seed": True}, ValueError, "seed must be an integer"),
        ({"priority_ratios": {"0": 0.5}}, ValueError, "sum to 1"),
        ({"pair_sets": 1}, ValueError, "pair_sets must be a boolean"),
        (
            {"model": "random_hose", "samples": 0},
            ValueError,
            "samples must be a positive integer",
        ),
        (
            {"model": "gravity", "gravity": {"min_distance": 0}},
            ValueError,
            "positive number",
        ),
        (
            {"model": "random_hose", "random_hose": {"exclude_same_metro": 1}},
            ValueError,
            "must be a boolean",
        ),
        (
            {"preset": "TE_MAXFLOW_UNLIM"},
            TypeError,
            "unknown option 'preset'. Step 'traffic' accepts file, model, seed, "
            "dc_power, rate_per_power, matrix, pair_sets, priority_ratios, samples, "
            "rounding, rounding_policy, gravity, random_hose, target_crs, "
            "coordinate_precision.",
        ),
    ],
)
def test_generation_rejects_bad_options(params, error, message):
    start = site_model("AB", [(0, 0), (100000, 0)])
    assert rates(matrix(generate(start, power("AB"))[0])) == both("A", "B", 110)
    with pytest.raises(error, match=message):
        generate(start, power("AB"), **params)


def test_frozen_matrix_restores_byte_equal_demands_and_records_file_contents(tmp_path):
    empty = site_model()
    empty["network"]["links"] = {"ab": {"ends": ["A/dc", "B/dc"], "capacity": 10}}
    start, _ = generate(empty, power(mw=20), matrix="outdated")
    start["network"]["links"]["ab"]["capacity"] = 20
    before = deepcopy(start)
    generated, _ = generate_model(empty, power(mw=1))
    saved = write_model(generated)
    path = tmp_path / "matrix.yml"
    path.write_text(saved, encoding="utf-8")
    restored_model, (record,) = run(
        [{"traffic": {"file": path}}], steps=STEPS, start=build_model(start)
    )
    _, separator, saved_demands = saved.encode().partition(b"\ndemands:\n")
    assert separator and saved_demands
    _, separator, restored_demands = (
        write_model(restored_model).encode().partition(b"\ndemands:\n")
    )
    assert separator and restored_demands == saved_demands
    restored = model_document(restored_model)
    assert list(restored["demands"]) == ["default"]
    assert restored["network"]["links"]["ab"]["capacity"] == 20
    assert start == before and list(start["demands"]) == ["outdated"]
    assert record["input_digests"] == {
        "file": "sha256:" + sha256(saved.encode()).hexdigest()
    }
    assert record["parameters"] == {}
    assert rates(matrix(restored)) == {
        (a, b, 0): float(Fraction(1, 2)) for a, b in permutations(power(), 2)
    }
    copy = tmp_path / "copied.yml"
    copy.write_text(saved, encoding="utf-8")
    renamed, (same,) = run(
        [{"traffic": {"file": copy}}], steps=STEPS, start=build_model(start)
    )
    assert (model_document(renamed), same) == (restored, record)
    copy.write_text(saved + "# annotation\n", encoding="utf-8")
    annotated, (different,) = run(
        [{"traffic": {"file": copy}}], steps=STEPS, start=build_model(start)
    )
    assert (
        model_document(annotated) == restored
        and different["input_digests"] != record["input_digests"]
    )


def test_frozen_matrix_cannot_mix_generation_arguments_or_replace_other_sections(
    tmp_path,
):
    start = site_model("AB")
    generated, _ = generate(start, power("AB"))
    path = tmp_path / "matrix.yml"
    generated["network"]["nodes"]["extra"] = {}
    path.write_text(write_model(build_model(generated)), encoding="utf-8")
    restored, _ = run(
        [{"traffic": {"file": path}}], steps=STEPS, start=build_model(start)
    )
    restored = model_document(restored)
    assert restored["demands"] == generated["demands"]
    assert restored["network"] == start["network"]
    with pytest.raises(ValueError, match="cannot be combined"):
        run(
            [{"traffic": {"file": path, "seed": 11}}],
            steps=STEPS,
            start=build_model(start),
        )
    with pytest.raises(ValueError, match="traffic rate unit"):
        run(
            [{"traffic": {"file": path}}],
            steps=STEPS,
            start=build_model(start | {"units": {"rate": "Mb/s"}}),
        )
    with pytest.raises(Refused, match="destination"):
        run(
            [{"traffic": {"file": path}}],
            steps=STEPS,
            start=build_model(site_model("A")),
        )


def test_frozen_matrix_locates_a_bad_source_file(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("demands:\n  a: {}\n  a: {}\n", encoding="utf-8")
    with pytest.raises(Refused, match="duplicate YAML key") as error:
        run(
            [{"traffic": {"file": path}}],
            steps=STEPS,
            start=build_model(site_model("A")),
        )
    assert str(path) in str(error.value)
    assert error.value.__notes__ == ["recipe[0]['traffic']"]


@pytest.mark.parametrize(
    ("saved_rate", "target_rate", "compatible"),
    [
        ((None, None), ("Gb/s", None), True),
        (("Gb/s", None), (None, None), True),
        (("Mb/s", "saved"), ("Mb/s", "target"), True),
        (("Mb/s", "bw"), ("Mb/s", "bw"), True),
        (("Mb/s", "bw"), ("Mb/s", None), True),
        (("Mb/s", "bw"), ("Gb/s", "bw"), False),
        (("Mb/s", None), ("Gb/s", None), False),
    ],
)
def test_frozen_matrix_compares_resolved_rate_units(
    tmp_path, saved_rate, target_rate, compatible
):
    def with_rate(rate, alias):
        if alias is not None:
            return {"units": {"rate": "$" + alias}, "vars": {alias: rate}}
        return {"units": {"rate": rate}} if rate is not None else {}

    start = site_model("AB")
    row = {"source": "A/dc", "destination": "B/dc", "rate": 1}
    demands = {"ab": row}
    donor = build_model(start | with_rate(*saved_rate) | {"demands": demands})
    path = tmp_path / "matrix.yml"
    path.write_text(write_model(donor), encoding="utf-8")
    recipe = [{"traffic": {"file": path}}]
    recipient = build_model(start | with_rate(*target_rate))
    if compatible:
        restored, _ = run(recipe, steps=STEPS, start=recipient)
        assert model_document(restored)["demands"] == demands
    else:
        with pytest.raises(
            ValueError, match="traffic rate unit 'Mb/s'.*'Gb/s'"
        ) as error:
            run(recipe, steps=STEPS, start=recipient)
        assert str(path) in str(error.value)


@pytest.mark.parametrize("kind", ["rate", "selector", "blueprint", "expand"])
def test_frozen_matrix_refuses_nonliteral_demands(tmp_path, kind):
    start = site_model("AB")
    row = {"source": "A/dc", "destination": "B/dc", "rate": 1}
    donor = start | {"demands": {"set": {"demands": {"ab": row}}}}
    recipient = dict(start)
    if kind == "rate":
        row["rate"] = "$budget"
        donor["vars"] = {"budget": 1}
        recipient["vars"] = {"budget": 9}
    elif kind == "selector":
        row["source"] = {"nodes": ["$sender"]}
        donor["vars"] = recipient["vars"] = {"sender": "A/dc"}
    elif kind == "blueprint":
        donor["demands"] = {"set": {"blueprint": "fixed"}}
        donor["blueprints"] = recipient["blueprints"] = {
            "fixed": {"demands": {"ab": row}}
        }
    else:
        row["expand"] = {"vars": [{"n": [1, 2]}]}
    path = tmp_path / "matrix.yml"
    path.write_text(write_model(build_model(donor)), encoding="utf-8")
    model = build_model(recipient)
    before = write_model(model)
    with pytest.raises(ValueError, match="materialize the matrix first") as error:
        run([{"traffic": {"file": path}}], steps=STEPS, start=model)
    assert str(path) in str(error.value)
    assert error.value.__notes__ == ["recipe[0]['traffic']"]
    assert write_model(model) == before


@pytest.mark.parametrize(
    ("attrs", "on_set", "saved_length", "target_length", "compatible"),
    [
        ({"attrs": {"euclidean_distance": 1}}, False, "m", "km", False),
        ({"attrs.euclidean_distance": 0}, False, "m", "km", False),
        ({"attrs.euclidean_distance": 1}, True, "m", "km", False),
        ({"attrs": {"euclidean_distance": 1}}, False, "m", "m", True),
        ({"attrs.euclidean_distance": 1}, False, None, "km", True),
        ({}, False, "m", "km", True),
    ],
)
def test_frozen_matrix_compares_length_units_only_with_distance(
    tmp_path, attrs, on_set, saved_length, target_length, compatible
):
    start = site_model("AB")
    row = {"source": "A/dc", "destination": "B/dc", "rate": 1}
    demand_set = {"demands": {"ab": row}}
    (demand_set if on_set else row).update(attrs)
    source = start | {"demands": {"set": demand_set}}
    if saved_length is not None:
        source["units"] = {"length": saved_length}
    donor = build_model(source)
    path = tmp_path / "matrix.yml"
    # Keep dotted input dotted on disk so the model-file reader normalizes it.
    path.write_text(yaml.safe_dump(source), encoding="utf-8")
    recipient = build_model(
        start | {"units": {"length": "$length"}, "vars": {"length": target_length}}
    )
    recipe = [{"traffic": {"file": path}}]
    if compatible:
        restored, _ = run(recipe, steps=STEPS, start=recipient)
        assert model_document(restored)["demands"] == model_document(donor)["demands"]
    else:
        with pytest.raises(
            ValueError, match="traffic length unit.*euclidean_distance"
        ) as error:
            run(recipe, steps=STEPS, start=recipient)
        assert str(path) in str(error.value)


def test_frozen_matrix_applies_recipient_rules_to_literal_demands(tmp_path):
    start = site_model("AB")
    row = {
        "source": {"nodes": ["A/dc"]},
        "destination": "B/dc",
        "rate": 1,
        "attrs": {"blueprint": "label", "expand": "label", "price$": 2},
    }
    demands = {"expand": {"demands": {"blueprint": row}}}
    donor = build_model(
        start
        | {
            "units": {"length": "m"},
            "demands": demands,
            "rules": [
                {
                    "demands": "expand",
                    "set": {"priority": 2, "attrs.euclidean_distance": 5},
                }
            ],
        }
    )
    path = tmp_path / "matrix.yml"
    path.write_text(write_model(donor), encoding="utf-8")
    recipient = build_model(
        start
        | {
            "units": {"length": "km"},
            "demands": {"expand": {"demands": {"old": row | {"rate": 9}}}},
            "rules": [{"demands": "expand", "set": {"priority": 4}}],
        }
    )
    restored, _ = run([{"traffic": {"file": path}}], steps=STEPS, start=recipient)
    assert model_document(restored)["demands"] == demands
    table = restored.demands
    assert table.effective("priority").value.decode(
        table.rows(["expand/blueprint"])
    ) == [4]


def test_frozen_matrix_reads_only_the_hashed_snapshot(tmp_path, monkeypatch):
    start = site_model("AB")
    original, _ = generate_model(start, power("AB"))
    path = tmp_path / "matrix.yaml"
    saved = write_model(original).encode()
    path.write_bytes(saved)

    read_bytes = Path.read_bytes
    captured = []

    def replace_after_read(source):
        data = read_bytes(source)
        if source == path:
            captured.append(data)
            path.write_text("demands: {}", encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    result, (record,) = run(
        [{"traffic": {"file": path}}], steps=STEPS, start=build_model(start)
    )
    assert model_document(result) == model_document(original)
    assert record["input_digests"] == {"file": "sha256:" + sha256(saved).hexdigest()}
    assert captured == [saved]


def test_docs_traffic_example(tmp_path, monkeypatch):
    section = (
        (ROOT / "docs" / "recipes.md")
        .read_text(encoding="utf-8")
        .split("## Generate or replay traffic\n", 1)[1]
    )
    code = section.split("```python\n", 1)[1].split("\n```", 1)[0]
    monkeypatch.chdir(tmp_path)
    namespace = {}
    exec(compile(code, str(ROOT / "docs" / "recipes.md"), "exec"), namespace)
    assert sum(r["rate"] for r in matrix(model_document(namespace["model"]))) == 600
    assert (
        yaml.safe_load((tmp_path / "matrix.yaml").read_text())["demands"]
        == model_document(namespace["restored"])["demands"]
    )


def test_traffic_declares_the_physical_and_network_inputs():
    assert traffic.reads == ("physical", "network.nodes")
    start = site_model("AB")
    assert rates(matrix(generate(start, power("AB"))[0])) == both("A", "B", 110)
    del start["physical"]
    # Leave a valid network that has no location dependencies.
    start["network"]["nodes"] = {name: {"attrs.role": "dc"} for name in "AB"}
    with pytest.raises(ValueError, match="missing required section 'physical'"):
        generate(start, {"A": 1, "B": 1})


def test_geography_extra_required_only_for_distance_models():
    child = r"""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

class NoExtras:
    block_projection = True

    def find_spec(self, name, *_):
        if name == "pyproj" and self.block_projection:
            raise ModuleNotFoundError("No module named 'pyproj'", name=name)
        if name.split(".")[0] in {"ngraph", "netgraph_core"}:
            raise AssertionError(f"Imported an engine: {name}")

guard = NoExtras()
sys.meta_path.insert(0, guard)
from netlab_topogen import run, traffic
from netlab_model import build_model, model_document, write_model

start = build_model({
    "physical": {
        "A": {"attrs": {"kind": "metro", "lat": 23, "lon": -96}},
        "B": {"attrs": {"kind": "metro", "lat": 23, "lon": -95}},
    },
    "network": {"nodes": {
        name: {"location": name, "attrs": {"role": "dc"}} for name in "AB"
    }},
})
def generate(**params):
    return run([{"traffic": params}], steps={"traffic": traffic}, start=start)[0]

params = {"dc_power": {"A": 1, "B": 1}, "rate_per_power": 1, "seed": 0}
uniform = generate(model="uniform", **params)
with TemporaryDirectory() as directory:
    file = Path(directory) / "matrix.yaml"
    file.write_text(write_model(uniform), encoding="utf-8")
    assert model_document(generate(file=file)) == model_document(uniform)
for model in ("gravity", "random_hose"):
    try:
        generate(model=model, **params)
    except ValueError as exc:
        assert "require the geography extra: install netlab-topogen[geography]" in str(exc)
    else:
        raise AssertionError(model)
guard.block_projection = False
for model in ("gravity", "random_hose"):
    document = model_document(generate(model=model, **params))
    rows = document["demands"]["default"]["demands"].values()
    assert len(rows) == 2 and {row["rate"] for row in rows} == {1}
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", child],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr + result.stdout
