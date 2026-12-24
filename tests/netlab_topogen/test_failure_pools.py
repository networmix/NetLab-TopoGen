"""Check the failure-law measurements in generated build records."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
import yaml
from netlab_model import (
    Refused,
    ask,
    build_model,
    cause_labels,
    model_document,
    select,
    write_model,
)

from netlab_topogen import (
    RecipePosition,
    Step,
    equipment,
    ports,
    run,
    site_links,
    sites,
    wiring,
)
from tests.netlab_topogen.test_ports import _stub
from tests.netlab_topogen.test_site_blueprints import CLOS, CUSTOM, DRAGONFLY, SINGLE
from tests.netlab_topogen.test_sites import TOY
from tests.netlab_topogen.test_wiring import KIND, TOY_CLOS

KEEP = {"keep": Step(lambda model: model)}

# The law's selectors, written independently of the generator.
POOL_SELECTORS = {
    "segment": {"physical": "**", "match": {"attrs.kind": "segment"}},
    "metro_cable": {"physical": "**", "match": {"attrs.kind": "metro_cable"}},
    "port": {"physical": "**", "match": {"attrs.kind": "port"}},
    "device": {"nodes": "**", "match": {"attrs.role": ["core", "leaf", "spine"]}},
    "card": {"physical": "**", "match": {"attrs.kind": "card"}},
    "fabric": {"links": "**", "match": {"attrs.kind": "fabric"}},
}


def _expect_pools(
    entry, *, segment, segment_length, metro_cable, port, device, card, fabric
):
    observed = entry["failure_pools"]
    expected = {
        "segment": segment,
        "segment_length": segment_length,
        "metro_cable": metro_cable,
        "port": port,
        "device": device,
        "card": card,
        "fabric": fabric,
    }
    assert observed.keys() == expected.keys()
    for pool, value in expected.items():
        assert observed[pool] == value, (
            f"failure pool {pool}: expected {value}, got {observed[pool]}"
        )


def _assert_named_failure_sets(document, observed):
    copy = deepcopy(document)
    failures = copy.setdefault("failures", {})
    sets = {pool: {**selection, "any": 1} for pool, selection in POOL_SELECTORS.items()}
    nonempty = {pool: rule for pool, rule in sets.items() if observed[pool]}
    failures.update(nonempty)
    model = build_model(copy)
    for pool, rule in nonempty.items():
        (row,) = model.failures.rows([pool])
        targets = model.failures.relation(next(iter(rule))).targets_at(int(row))
        assert len(targets) == observed[pool], pool
    for pool in sets.keys() - nonempty.keys():
        with pytest.raises(Refused) as refused:
            build_model({**copy, "failures": {**failures, pool: sets[pool]}})
        (issue,) = refused.value.refusals
        assert (issue.rule, issue.elements) == ("selection-finds-nothing", (pool,))


def _stub_with_holder(single):
    start = _stub(single=single)
    nodes = start["network"]["nodes"]
    # Even a holder with a matching role is not a failure target.
    nodes["P"]["attrs.role"] = "core"
    moved = {"D": "D/r", "T": "T/r"}
    for holder, role in (("D", "dc"), ("T", "transit")):
        nodes[holder]["nodes"] = {"r": {"attrs.role": role}}
    if single:
        nodes["P"]["nodes"] = {
            "core": {"attrs.role": "core", "hardware": nodes["P"].pop("hardware")}
        }
        moved["P"] = "P/core"
    else:
        for role, device in nodes["P"]["nodes"].items():
            device["attrs.role"] = role
    for link in start["network"]["links"].values():
        link["ends"] = [moved.get(node, node) for node in link["ends"]]
    start["demands"]["d"].update(source="D/r", destination="T/r")
    return start


@pytest.mark.parametrize(
    ("single", "device", "card", "fabric", "plain"),
    [(True, 1, 6, 0, 2), (False, 4, 0, 4, 5)],
    ids=["single-router", "two-by-two-clos"],
)
def test_stub_records_failure_pools(single, device, card, fabric, plain):
    start = _stub_with_holder(single)
    start["failures"] = {"cut": {"nodes": "P/**", "any": 1}}
    original = deepcopy(start)
    port_settings = {"ports_per_card": {"CoreRouter": 4}} if single else {}
    model, (entry,) = run(
        [{"ports": port_settings}],
        steps={"ports": ports},
        start=build_model(start),
    )
    document = model_document(model)
    _expect_pools(
        entry,
        segment=2,
        segment_length=40,
        metro_cable=1,
        port=8,
        device=device,
        card=card,
        fabric=fabric,
    )
    _assert_named_failure_sets(document, entry["failure_pools"])
    assert start == original
    assert document["failures"] == original["failures"]
    assert (
        entry["output_digest"]
        == "sha256:" + sha256(write_model(model, compact=True).encode()).hexdigest()
    )

    (row,) = model.failures.rows(["cut"])
    picked = model.nodes.address(model.failures.relation("nodes").targets_at(int(row)))
    assert picked == (
        ["P/core"] if single else ["P/leaf[1]", "P/leaf[2]", "P/spine[1]", "P/spine[2]"]
    )
    selected = model.nodes.address(select(model, {"nodes": "P/**"}).rows)
    assert len(selected) == plain
    assert set(selected) == {"P", *picked}
    tagged = select(
        model, {"nodes": "**", "match": {"attrs.role": ["core", "leaf", "spine"]}}
    )
    assert model.nodes.address(tagged.rows) == selected


@pytest.mark.parametrize(
    ("design", "port", "device", "card", "fabric"),
    [
        (SINGLE, 14, 6, 6, 0),
        ("toy_clos", 14, 18, 2, 16),
        (CLOS, 112, 120, 0, 384),
        (DRAGONFLY, 147, 126, 0, 252),
        (CUSTOM, 112, 96, 0, 240),
    ],
    ids=["single-router", "two-by-two-clos", "clos", "dragonfly", "custom-g4"],
)
def test_toy_records_failure_pools(design, port, device, card, fabric):
    start = yaml.safe_load(TOY)
    start["blueprints"] = {
        "toy_clos": {
            **TOY_CLOS,
            "nodes": {
                name: {**node, "attrs.role": name}
                for name, node in TOY_CLOS["nodes"].items()
            },
        }
    }
    start["components"] = {"CoreRouter": {"capex": 1}}
    plan = {"pop": design}
    if design == "toy_clos":
        plan["at"] = ["A", "B"]
    has_core = design in (SINGLE, "toy_clos")
    platforms = {"core": "CoreRouter"} if has_core else {}
    cards = {"CoreRouter": 32} if has_core else {}
    model, record = run(
        [
            {"sites": {"pops": 2, "dc_at": ["A", "B"]}},
            {"site_links": {"intra_metro": 1600, "dc_to_pop": 1600, KIND: 800}},
            {"wiring": plan},
            {"equipment": {"platforms": platforms}},
            {"ports": {"ports_per_card": cards}},
        ],
        steps=dict(
            sites=sites,
            site_links=site_links,
            wiring=wiring,
            equipment=equipment,
            ports=ports,
        ),
        start=build_model(start),
    )
    document = model_document(model)
    _expect_pools(
        record[-1],
        segment=4,
        segment_length=1300,
        metro_cable=7,
        port=port,
        device=device,
        card=card,
        fabric=fabric,
    )
    _assert_named_failure_sets(document, record[-1]["failure_pools"])
    assert all("failure_pools" not in entry for entry in record[:-1])
    assert "failures" not in document
    assert json.loads(json.dumps(record)) == record


def test_segment_length_excludes_access_and_sums_written_decimals():
    start = {
        "units": {"length": "m"},
        "physical": {
            "A": {},
            "X": {},
            "B": {},
            "ax": {"ends": ["A", "X"], "length": 0.1, "attrs": {"kind": "segment"}},
            "xb": {"ends": ["X", "B"], "length": 0.2, "attrs": {"kind": "segment"}},
            "access": {"ends": ["A", "X"], "length": 4, "attrs": {"kind": "access"}},
            "ab": {"segments": ["ax", "xb"]},
        },
    }
    model, (entry,) = run([{"keep": {}}], steps=KEEP, start=build_model(start))
    _expect_pools(
        entry,
        segment=2,
        segment_length=0.3,
        metro_cable=0,
        port=0,
        device=0,
        card=0,
        fabric=0,
    )
    assert model_document(model) == start


def _segment_document():
    return {
        "physical": {
            "A": {},
            "B": {},
            "ab": {"ends": ["A", "B"], "attrs.kind": "segment"},
        }
    }


def test_missing_segment_length_identifies_the_final_recipe_entry():
    with pytest.raises(ValueError) as caught:
        run(
            [{"first": {}}, {"keep": {}}],
            steps={"first": KEEP["keep"], **KEEP},
            start=build_model(_segment_document()),
        )
    assert caught.value.args == ("segment pool: 'ab' needs a length",)
    assert caught.value.recipe_position == RecipePosition(1, "keep")
    assert caught.value.__notes__ == ["recipe[1]['keep']"]


def test_segment_without_length_names_the_pool_and_carrier():
    start = _segment_document()
    with pytest.raises(ValueError) as caught:
        run([{"keep": {}}], steps=KEEP, start=build_model(start))
    assert caught.value.args == ("segment pool: 'ab' needs a length",)
    assert caught.value.recipe_position == RecipePosition(0, "keep")
    assert caught.value.__notes__ == ["recipe[0]['keep']"]
    start["physical"]["ab"]["length"] = 0
    _, (entry,) = run([{"keep": {}}], steps=KEEP, start=build_model(start))
    _expect_pools(
        entry,
        segment=1,
        segment_length=0,
        metro_cable=0,
        port=0,
        device=0,
        card=0,
        fabric=0,
    )


@pytest.mark.parametrize(("kind", "fabric"), [("fabric", 1), (KIND, 0)])
def test_link_kind_from_rule_resolves_with_other_pools_empty(kind, fabric):
    start = {
        "network": {
            "nodes": {"A": {"attrs": {"role": "core"}}, "B": {}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 7}},
        },
        "rules": [{"links": "ab", "set": {"attrs": {"kind": kind}}}],
    }
    _, (entry,) = run([{"keep": {}}], steps=KEEP, start=build_model(start))
    _expect_pools(
        entry,
        segment=0,
        segment_length=0,
        metro_cable=0,
        port=0,
        device=1,
        card=0,
        fabric=fabric,
    )


def test_failure_pool_uses_tags_from_the_users_failure_sets():
    start = {
        "physical": {"port": {"count": 2}},
        "network": {
            "nodes": {name: {"attrs.role": "core"} for name in ("a", "b")},
        },
        "failures": {
            "both": {"nodes": "*", "any": 2},
            "city-ports": {
                "physical": "**",
                "match": {"attrs.kind": "port"},
                "probability": 1,
            },
        },
        "rules": [
            {
                "expand": {"vars": [{"size": {"failures": "*", "group_by": "any"}}]},
                "physical": "port[$size]",
                "set": {"attrs.kind": "port"},
            },
        ],
    }
    original = deepcopy(start)
    model, (entry,) = run([{"keep": {}}], steps=KEEP, start=build_model(start))
    assert start == original
    assert write_model(model) == write_model(build_model(original))
    (row,) = model.failures.rows(["city-ports"])
    targets = model.failures.relation("physical").targets_at(int(row))
    assert model.physical.address(targets) == ["port[2]"]
    _expect_pools(
        entry,
        segment=0,
        segment_length=0,
        metro_cable=0,
        port=1,
        device=2,
        card=0,
        fabric=0,
    )


def test_record_keeps_a_wildcard_failure_question_runnable():
    start = _stub()
    start["failures"] = {"cut": {"nodes": "P"}}
    start["questions"] = {
        "q": {"type": "placement", "demands": "d", "failures": ["*"]},
    }
    model, (entry,) = run([{"keep": {}}], steps=KEEP, start=build_model(start))
    assert write_model(model) == write_model(build_model(start))
    (study,) = ask(model, "q").studies
    assert study.name == "cut"
    assert tuple(cause_labels(model, cause) for cause in study.cases.causes) == (
        (),
        (("cut", "P"),),
    )
    assert entry["failure_pools"]["segment_length"] == 40


def test_fabric_failure_pool_omits_a_tagged_link_holder():
    fabric = {"ends": ["A", "B"], "attrs.kind": "fabric"}
    start = {
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {
                "pair": {
                    **fabric,
                    "links": {"wire": {**fabric, "capacity": 1}},
                },
            },
        },
    }
    model, (entry,) = run([{"keep": {}}], steps=KEEP, start=build_model(start))
    selection = POOL_SELECTORS["fabric"]
    assert model.links.address(select(model, selection).rows) == ["pair", "pair/wire"]
    assert entry["failure_pools"]["fabric"] == 1
    _assert_named_failure_sets(model_document(model), entry["failure_pools"])
