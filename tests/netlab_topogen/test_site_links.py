"""Check the model network made by the site-links step."""

from copy import deepcopy
from fractions import Fraction
from pathlib import Path

import pytest
import yaml
from netlab_model import (
    Refused,
    ask,
    build_model,
    cause_labels,
    model_document,
    read_model,
    select,
    write_model,
)

from netlab_topogen import geography, run, site_links, sites
from tests.netlab_topogen.test_sites import TOY

STEPS = {"geography": geography, "sites": sites, "site_links": site_links}
CAPACITIES = {"intra_metro": 1600, "dc_to_pop": 1600, "inter_metro_corridor": 800}
STEP = {"site_links": CAPACITIES}


@pytest.fixture
def toy(tmp_path):
    path = tmp_path / "toy.geo.yaml"
    path.write_text(TOY, encoding="utf-8")
    recipe = [
        {"geography": {"file": path}},
        {"sites": {"pops": 2, "dc_at": ["A", "B"]}},
    ]
    return run([*recipe, STEP], steps=STEPS)[0]


def rows(model):
    document = model_document(model)
    return {
        (tuple(end.lstrip("/") for end in link["ends"]), link["via"].lstrip("/")): (
            link["attrs"]["kind"],
            link["capacity"],
            model.links.effective("metric").value.decode(model.links.rows([name]))[0],
        )
        for name, link in document["network"]["links"].items()
    }


def test_toy_has_thirteen_plain_links_with_the_recipe_capacities(toy):
    model = toy
    expected = {
        (
            (f"{metro}/pop[1]", f"{metro}/pop[2]"),
            f"{metro}/cable:pop%5B1%5D:pop%5B2%5D",
        ): ("intra_metro", 1600, 32)
        for metro in ("A", "B", "C")
    }
    expected.update(
        {
            ((f"{metro}/dc", f"{metro}/pop[{i}]"), f"{metro}/cable:dc:pop%5B{i}%5D"): (
                "dc_to_pop",
                1600,
                metric,
            )
            for metro in ("A", "B")
            for i, metric in ((1, 1), (2, 32))
        }
    )
    expected.update(
        {
            ((f"{a}/pop[{i}]", f"{b}/pop[{i}]"), corridor): (
                "inter_metro_corridor",
                800,
                metric,
            )
            for a, b, corridor, metric in (
                ("A", "B", "ab", 400),
                ("A", "C", "ac", 500),
                ("B", "C", "bc", 500),
            )
            for i in (1, 2)
        }
    )
    assert rows(model) == expected
    assert len(model.links) == 13


def test_toy_has_seven_cables_with_their_own_site_ends(toy):
    model = toy
    physical = model.physical
    cables = select(model, {"physical": "**", "match": {"attrs.kind": "metro_cable"}})
    expected = {
        f"{metro}/cable:pop%5B1%5D:pop%5B2%5D": (f"{metro}/pop[1]", f"{metro}/pop[2]")
        for metro in ("A", "B", "C")
    }
    expected.update(
        {
            f"{metro}/cable:dc:pop%5B{i}%5D": (f"{metro}/dc", f"{metro}/pop[{i}]")
            for metro in ("A", "B")
            for i in (1, 2)
        }
    )
    assert (
        dict(
            zip(
                physical.address(cables.rows),
                physical.effective("ends").value.decode(cables.rows),
                strict=True,
            )
        )
        == expected
    )
    places = ["A/dc", "A/pop[1]", "A/pop[2]", "C/pop[2]"]
    assert model.nodes.column("location").decode(model.nodes.rows(places)) == places


def failed_links(network_model, carrier):
    model = build_model(
        {
            **model_document(network_model),
            "domains": {
                "backbone": {
                    "nodes": "**",
                    "forwarding": {
                        "routing": "centralized_te",
                        "admission": "controlled",
                        "source_allocation": "optimized",
                    },
                }
            },
            "demands": {"d": {"source": "A/dc", "destination": "B/dc", "rate": 1}},
            "failures": {"cut": {"physical": carrier}},
            "questions": {
                "q": {"type": "placement", "demands": "**", "failures": ["cut"]}
            },
        }
    )
    (study,) = ask(model, "q").studies
    cases = study.cases
    labels = [cause_labels(model, cause) for cause in cases.causes]
    cut = labels.index((("cut", carrier),))
    return set(model.links.address(cases.links.targets_at(cut)))


def test_cutting_shared_segment_removes_both_corridors_but_not_bc(toy):
    assert failed_links(toy, "s-ax") == {
        "link:A%2Fpop%5B1%5D:B%2Fpop%5B1%5D:ab",
        "link:A%2Fpop%5B2%5D:B%2Fpop%5B2%5D:ab",
        "link:A%2Fpop%5B1%5D:C%2Fpop%5B1%5D:ac",
        "link:A%2Fpop%5B2%5D:C%2Fpop%5B2%5D:ac",
    }


def test_cutting_a_cable_removes_only_its_junction(toy):
    assert failed_links(toy, "A/cable:dc:pop%5B1%5D") == {"link:A%2Fdc:A%2Fpop%5B1%5D"}


def test_model_requires_capacity_on_a_site_link(toy):
    name = "link:A%2Fpop%5B1%5D:A%2Fpop%5B2%5D"
    links = toy.links
    assert links.effective("capacity").value.decode(links.rows([name])) == [1600]
    document = model_document(toy)
    del document["network"]["links"][name]["capacity"]
    with pytest.raises(Refused, match="Write capacity on this forwarding link"):
        build_model(document)


def two_places(length1, length2=None):
    physical = {
        "A": {"attrs": {"kind": "metro"}},
        "B": {"attrs": {"kind": "metro"}},
        "X": {},
        "s": {"ends": ["X", "B"], "length": length1, "attrs": {"kind": "segment"}},
        "ax": {"ends": ["A", "X"], "length": 0, "attrs": {"kind": "access"}},
        "ab": {"segments": ["ax", "s"]},
    }
    if length2 is not None:
        physical["s2"] = {"ends": ["A", "B"], "length": length2}
        physical["ab2"] = {"ends": ["A", "B"], "segments": ["s2"]}
    return physical


@pytest.mark.parametrize(
    ("unit", "segment", "access", "length", "metric"),
    [
        ("km", 30, 0.125, 30.125, 31),
        ("m", 30000, 125, 30125, 31),
        ("$metres", 1500, 0, 1500, 2),
        ("km", 0, 0, 0, 1),
        ("km", 30, 1, 31, 31),
        # 1000 + 10**-15 metres is above 1 km, though a float sum loses the access length.
        ("m", 1000, 1e-15, 1000 + Fraction(1, 10**15), 2),
    ],
)
def test_corridor_metric_rounds_effective_length_in_km(
    unit, segment, access, length, metric
):
    physical = two_places(segment)
    physical["ax"]["length"] = access
    model, _ = run(
        [{"sites": {"pops": 1, "dc_at": []}}, STEP],
        steps=STEPS,
        start=build_model(
            {"physical": physical, "units": {"length": unit}, "vars": {"metres": "m"}}
        ),
    )
    document = model_document(model)
    assert rows(model) == {
        (("A/pop[1]", "B/pop[1]"), "ab"): ("inter_metro_corridor", 800, metric)
    }
    assert model.physical.effective("length").value.decode(
        model.physical.rows(["ab"])
    ) == [length]
    assert document["physical"] == {
        **physical,
        **{
            metro: {**physical[metro], "physical": {"pop": {"count": 1}}}
            for metro in ("A", "B")
        },
    }


def test_parallel_corridors_can_tie_after_rounding():
    model, _ = run(
        [{"sites": {"pops": 1, "dc_at": []}}, STEP],
        steps=STEPS,
        start=build_model({"physical": two_places(30.125, 30.75)}),
    )
    assert rows(model) == {
        (("A/pop[1]", "B/pop[1]"), "ab"): ("inter_metro_corridor", 800, 31),
        (("A/pop[1]", "B/pop[1]"), "ab2"): ("inter_metro_corridor", 800, 31),
    }


def test_metro_cable_metric_uses_the_written_decimal_length_in_metres():
    model, _ = run(
        [{"sites": {"pops": 2, "dc_at": []}}, STEP],
        steps=STEPS,
        start=build_model(
            {
                "physical": {
                    "A": {"attrs.kind": "metro", "attrs.radius": 3.18309886182527e16}
                },
                "units": {"length": "m"},
            }
        ),
    )
    cable = "A/cable:pop%5B1%5D:pop%5B2%5D"
    # The binary arc is eight metres above this exact integer number of km.
    # The written length, 9.9999999999603e+16 m, is exactly on the boundary.
    (length,) = model.physical.effective("length").value.decode(
        model.physical.rows([cable])
    )
    assert Fraction(str(length)) == 99_999_999_999_603_000
    assert rows(model) == {
        (("A/pop[1]", "A/pop[2]"), cable): ("intra_metro", 1600, 99_999_999_999_603)
    }


def test_unequal_pop_counts_nested_metro_and_distinct_capacities(tmp_path):
    physical = two_places(1)
    physical["region"] = {"physical": {"A": physical.pop("A")}}
    physical["ax"]["ends"][0] = "/region/A"
    metro = physical["region"]["physical"]["A"]
    metro["attrs"]["radius"] = 10
    metro["physical"] = {"existing-place": {}, "x": {}, "z": {}, "d": {}}
    physical["B"]["physical"] = {"q": {}}
    a = "region/A"
    network = {
        "nodes": {
            "region": {
                "nodes": {
                    "A": {
                        "nodes": {
                            "z": {"location": f"/{a}/z", "attrs": {"role": "pop"}},
                            "x": {"location": f"/{a}/x", "attrs": {"role": "pop"}},
                            "d": {"location": f"/{a}/d", "attrs": {"role": "dc"}},
                        }
                    }
                }
            },
            "B": {"nodes": {"q": {"location": "/B/q", "attrs": {"role": "pop"}}}},
            "unused": {},
        },
        "links": {"before": {"ends": [f"{a}/x", f"{a}/z"], "capacity": 9}},
    }
    recipe = [
        {
            "site_links": {
                "intra_metro": 0.25,
                "dc_to_pop": 1.5,
                "inter_metro_corridor": 3,
            }
        }
    ]
    start = {"physical": physical, "network": network}
    before = deepcopy(start)
    model, record = run(recipe, start=build_model(start), steps=STEPS)
    assert start == before
    document = model_document(model)
    assert document["network"]["nodes"] == network["nodes"]
    assert document["network"]["links"]["before"] == network["links"]["before"]
    assert (
        document["physical"]["region"]["physical"]["A"]["physical"]["existing-place"]
        == {}
    )
    generated = {
        frozenset(link["ends"]): link["capacity"]
        for name, link in document["network"]["links"].items()
        if name != "before"
    }
    assert generated == {
        frozenset((f"/{a}/x", f"/{a}/z")): 0.25,
        frozenset((f"/{a}/d", f"/{a}/x")): 1.5,
        frozenset((f"/{a}/d", f"/{a}/z")): 1.5,
        frozenset((f"/{a}/x", "/B/q")): 3,
    }
    path = tmp_path / "start.yaml"
    path.write_text(write_model(build_model(start)), encoding="utf-8")
    again, again_record = run(recipe, start=read_model(path), steps=STEPS)
    assert (model_document(again), again_record) == (document, record)
    assert record[0]["parameters"] == recipe[0]["site_links"]


def test_no_pops_produces_no_links_or_cables():
    recipe = [{"sites": {"pops": 0, "dc_at": ["A"]}}]
    start = {"physical": two_places(1)}
    model, _ = run(recipe, start=build_model(start), steps=STEPS)
    after, _ = run([STEP], start=model, steps=STEPS)
    assert model_document(after) == model_document(model)


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"dc_to_pop": 0}, "dc_to_pop must be a finite positive capacity"),
        ({"dc_to_pop": -1}, "dc_to_pop must be a finite positive capacity"),
        ({"intra_metro": True}, "intra_metro must be a finite positive capacity"),
        (
            {"inter_metro_corridor": "800"},
            "inter_metro_corridor must be a finite positive capacity",
        ),
        (
            {"inter_metro_corridor": float("inf")},
            "non-file parameters must use plain JSON values",
        ),
    ],
)
def test_invalid_capacities_are_refused_even_when_unused(parameters, message):
    recipe = [{"sites": {"pops": 0, "dc_at": []}}]
    start = {"physical": two_places(1)}
    model, _ = run(recipe, start=build_model(start), steps=STEPS)
    after, _ = run([STEP], start=model, steps=STEPS)
    assert model_document(after) == model_document(model)
    with pytest.raises(ValueError, match=message) as error:
        run([{"site_links": {**CAPACITIES, **parameters}}], start=model, steps=STEPS)
    assert error.value.__notes__ == ["recipe[0]['site_links']"]


def test_link_step_refuses_sites_at_the_metro_or_outside_one():
    model, _ = run(
        [{"sites": {"pops": 1, "dc_at": []}}],
        start=build_model({"physical": {"A": {"attrs.kind": "metro"}}}),
        steps=STEPS,
    )
    after, _ = run([STEP], start=model, steps=STEPS)
    assert model_document(after) == model_document(model)
    start = model_document(model)
    start["network"]["nodes"]["A"]["nodes"]["pop[1]"]["location"] = "/A"
    with pytest.raises(
        ValueError, match="must be located at its same-named physical place"
    ):
        run([STEP], start=build_model(start), steps=STEPS)
    start["network"]["nodes"]["A"]["nodes"]["pop[1]"]["location"] = "/A/pop[1]"
    del start["physical"]["A"]["attrs"]
    with pytest.raises(ValueError, match="must be inside a named metro"):
        run([STEP], start=build_model(start), steps=STEPS)


def test_a_used_corridor_without_length_is_refused():
    recipe = [{"sites": {"pops": 1, "dc_at": []}}, STEP]
    start = {"physical": two_places(1)}
    model, _ = run(recipe, start=build_model(start), steps=STEPS)
    assert len(model_document(model)["network"]["links"]) == 1
    del start["physical"]["s"]["length"]
    with pytest.raises(ValueError, match="'ab' needs a measured length"):
        run(recipe, start=build_model(start), steps=STEPS)


@pytest.mark.parametrize("kind", ["physical", "link"])
def test_name_collision_does_not_replace_an_existing_record(kind):
    model, _ = run(
        [{"sites": {"pops": 2, "dc_at": []}}],
        start=build_model(yaml.safe_load(TOY)),
        steps=STEPS,
    )
    assert model_document(run([STEP], start=model, steps=STEPS)[0])["network"]["links"]
    start = model_document(model)
    if kind == "physical":
        start["physical"]["A"]["physical"]["cable:pop%5B1%5D:pop%5B2%5D"] = {}
    else:
        start["network"]["links"] = {
            "link:A%2Fpop%5B1%5D:A%2Fpop%5B2%5D": {
                "ends": ["A/pop[1]", "A/pop[2]"],
                "capacity": 9,
            }
        }
    before = deepcopy(start)
    start_model = build_model(start)
    with pytest.raises(ValueError, match=f"generated {kind} .*already exists"):
        run([STEP], start=start_model, steps=STEPS)
    assert model_document(start_model) == before


def test_docs_site_links_example():
    path = Path(__file__).resolve().parents[2] / "docs" / "recipes.md"
    section = path.read_text(encoding="utf-8").split("## Connect sites", 1)[1]
    code = section.split("```python\n", 1)[1].split("```", 1)[0]
    namespace = {}
    exec(compile(code, str(path), "exec"), namespace)
    assert rows(namespace["model"]) == {
        (("A/pop[1]", "B/pop[1]"), "ab"): ("inter_metro_corridor", 800, 31)
    }


def test_shorter_ring_arc_connects_all_four_pop_pairs():
    model, _ = run(
        [{"sites": {"pops": 4, "dc_at": []}}, STEP],
        steps=STEPS,
        start=build_model(
            {"physical": {"A": {"attrs.kind": "metro", "attrs.radius": 10}}}
        ),
    )
    assert rows(model) == {
        ((f"A/pop[{i}]", f"A/pop[{j}]"), f"A/cable:pop%5B{i}%5D:pop%5B{j}%5D"): (
            "intra_metro",
            1600,
            metric,
        )
        for i, j, metric in [
            (1, 2, 16),
            (1, 3, 32),
            (1, 4, 16),
            (2, 3, 16),
            (2, 4, 32),
            (3, 4, 16),
        ]
    }


@pytest.mark.parametrize(
    ("unit", "radius", "scale"), [("km", 43.9, 1), ("m", 43900, 1000)]
)
def test_chicago_local_metrics_follow_unrounded_cable_lengths(unit, radius, scale):
    model, _ = run(
        [{"sites": {"pops": 2, "dc_at": ["Chicago"]}}, STEP],
        steps=STEPS,
        start=build_model(
            {
                "physical": {
                    "Chicago": {"attrs.kind": "metro", "attrs.radius": radius}
                },
                "units": {"length": unit},
            }
        ),
    )
    physical = model.physical
    names = [
        "Chicago/cable:pop%5B1%5D:pop%5B2%5D",
        "Chicago/cable:dc:pop%5B1%5D",
        "Chicago/cable:dc:pop%5B2%5D",
    ]
    assert physical.effective("length").value.decode(
        physical.rows(names)
    ) == pytest.approx([137.91591749259192 * scale, 0, 137.91591749259192 * scale])
    expected = [
        (("Chicago/pop[1]", "Chicago/pop[2]"), ("intra_metro", 1600, 138)),
        (("Chicago/dc", "Chicago/pop[1]"), ("dc_to_pop", 1600, 1)),
        (("Chicago/dc", "Chicago/pop[2]"), ("dc_to_pop", 1600, 138)),
    ]
    assert rows(model) == {
        (ends, name): value for (ends, value), name in zip(expected, names, strict=True)
    }


def test_one_pop_and_one_dc_have_a_zero_length_cable():
    model, _ = run(
        [{"sites": {"pops": 1, "dc_at": ["A"]}}, STEP],
        steps=STEPS,
        start=build_model({"physical": {"A": {"attrs.kind": "metro"}}}),
    )
    via = "A/cable:dc:pop%5B1%5D"
    assert rows(model) == {(("A/dc", "A/pop[1]"), via): ("dc_to_pop", 1600, 1)}
    table = model.physical
    cable = select(model, {"physical": "**", "match": {"attrs.kind": "metro_cable"}})
    assert table.address(cable.rows) == [via]
    assert table.effective("length").value.decode(cable.rows) == [0]


@pytest.mark.parametrize("radius", [None, 0, -1, True, "10"])
def test_a_ring_requires_a_positive_numeric_radius(radius):
    recipe = [{"sites": {"pops": 2, "dc_at": []}}, STEP]
    attrs = {"kind": "metro", "radius": 10}
    start = {"physical": {"A": {"attrs": attrs}}}
    model, _ = run(recipe, steps=STEPS, start=build_model(start))
    assert len(model_document(model)["network"]["links"]) == 1
    if radius is None:
        del attrs["radius"]
    else:
        attrs["radius"] = radius
    with pytest.raises(ValueError, match="'A' needs a finite positive attrs.radius"):
        run(recipe, steps=STEPS, start=build_model(start))


def test_an_unrelated_metro_does_not_rename_links_or_cables():
    recipe = [{"sites": {"pops": 2, "dc_at": ["A"]}}, STEP]
    physical = yaml.safe_load(TOY)["physical"]
    model, _ = run(recipe, steps=STEPS, start=build_model({"physical": physical}))
    before = model_document(model)
    physical["000"] = {"attrs.kind": "metro", "attrs.radius": 20}
    model, _ = run(recipe, steps=STEPS, start=build_model({"physical": physical}))
    after = model_document(model)
    previous = before["network"]["links"]
    assert len(after["network"]["links"]) == len(previous) + 1
    assert {name: after["network"]["links"][name] for name in previous} == previous
    assert all(
        after["physical"][name] == before["physical"][name] for name in ("A", "B", "C")
    )


def test_link_identity_escapes_colons_and_percent_sequences():
    model, _ = run(
        [{"sites": {"pops": 1, "dc_at": ["A:B", "A%3AB"]}}, STEP],
        steps=STEPS,
        start=build_model(
            {"physical": {name: {"attrs.kind": "metro"} for name in ("A:B", "A%3AB")}}
        ),
    )
    assert set(model_document(model)["network"]["links"]) == {
        "link:A%3AB%2Fdc:A%3AB%2Fpop%5B1%5D",
        "link:A%253AB%2Fdc:A%253AB%2Fpop%5B1%5D",
    }


def test_all_three_capacities_must_be_named():
    start, _ = run(
        [{"sites": {"pops": 1, "dc_at": []}}],
        steps=STEPS,
        start=build_model({"physical": two_places(1)}),
    )
    linked, _ = run([STEP], steps=STEPS, start=start)
    assert len(model_document(linked)["network"]["links"]) == 1
    for name in CAPACITIES:
        incomplete = {key: value for key, value in CAPACITIES.items() if key != name}
        with pytest.raises(TypeError, match=f"missing .*{name!r}"):
            run([{"site_links": incomplete}], steps=STEPS, start=start)


def test_reversing_corridor_ends_does_not_rename_the_link():
    physical = two_places(30)
    physical["ab"]["ends"] = ["A", "B"]
    recipe = [{"sites": {"pops": 1, "dc_at": []}}, STEP]
    model, _ = run(recipe, start=build_model({"physical": physical}), steps=STEPS)
    before = model_document(model)
    physical["ab"]["ends"].reverse()
    physical["ab"]["segments"].reverse()
    model, _ = run(recipe, start=build_model({"physical": physical}), steps=STEPS)
    after = model_document(model)
    name = "link:A%2Fpop%5B1%5D:B%2Fpop%5B1%5D:ab"
    assert list(before["network"]["links"]) == list(after["network"]["links"]) == [name]
    assert before["network"]["links"][name]["ends"] == ["/A/pop[1]", "/B/pop[1]"]
    assert after["network"]["links"][name]["ends"] == ["/B/pop[1]", "/A/pop[1]"]


def test_dc_attachment_with_bracketing_pops():
    model, _ = run(
        [{"sites": {"pops": 4, "dc_at": []}}],
        start=build_model(
            {"physical": {"A": {"attrs.kind": "metro", "attrs.radius": 10}}}
        ),
        steps=STEPS,
    )
    start = model_document(model)
    for name in ("d0", "d1", "d2"):
        start["physical"]["A"]["physical"][name] = {}
        start["network"]["nodes"]["A"]["nodes"][name] = {
            "location": f"/A/{name}",
            "attrs": {"role": "dc"},
        }
    model, _ = run([STEP], steps=STEPS, start=build_model(start))
    # Three DC positions are 0, 4/3 and 8/3 on the ring with PoPs at 0, 1, 2, 3.
    expected = {"d0": [1, 16, 32, 16], "d1": [16, 1, 1, 16], "d2": [16, 16, 1, 1]}
    assert {
        (a, b): metric
        for ((a, b), _), (kind, _, metric) in rows(model).items()
        if kind == "dc_to_pop"
    } == {
        (f"A/{dc}", f"A/pop[{i}]"): metric
        for dc, metrics in expected.items()
        for i, metric in enumerate(metrics, 1)
    }
