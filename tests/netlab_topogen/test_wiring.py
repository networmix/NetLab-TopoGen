"""Check wires, budgets and device addresses through model recipes."""

from collections import Counter
from copy import deepcopy
from importlib.resources import files
from itertools import combinations, product
from pathlib import Path
from random import Random

import networkx as nx
import pytest
import yaml
from netlab_model import (
    Model,
    Refused,
    ask,
    attach,
    build_model,
    cause_labels,
    installed_equipment,
    model_cost,
    model_document,
    read_model,
    resolved_network,
    write_model,
)

from netlab_topogen import (
    equipment,
    run,
    site_links,
    sites,
    sizing,
    traffic,
    wiring,
)
from tests.netlab_topogen.five_metros import (
    BUILT_METROS,
    CORRIDORS,
    METROS,
    five_metro_sites,
)
from tests.netlab_topogen.test_site_blueprints import (
    CLOS,
    CUSTOM,
    DRAGONFLY,
    SINGLE,
    _devices,
)
from tests.netlab_topogen.test_sites import TOY

KIND = "inter_metro_corridor"
STEPS = {
    "sites": sites,
    "site_links": site_links,
    "traffic": traffic,
    "sizing": sizing,
    "wiring": wiring,
}
TOY_CLOS = {
    "nodes": {
        "leaf": {"count": 2, "attrs.edge": True},
        "spine": {"count": 2, "attrs.edge": False},
    },
    "links": {
        "fabric": {
            "ends": ["leaf", "spine"],
            "capacity": 1600,
            "attrs.kind": "fabric",
        }
    },
}
PAIR = {
    "nodes": {
        "r": {"count": 2, "attrs.edge": True},
    }
}


def _wire(start, **params):
    model = start if isinstance(start, Model) else build_model(start)
    return run([{"wiring": params}], steps=STEPS, start=model)


def _site_link(a, b, capacity):
    return {"ends": [a, b], "capacity": capacity, "metric": 5, "attrs.kind": KIND}


def _pair(capacity=11, ends=("A", "B")):
    return {
        "network": {
            "nodes": {side: {"attrs.role": "pop"} for side in "AB"},
            "links": {"ab": _site_link(*ends, capacity)},
        },
        "blueprints": {"pair": PAIR},
        "units": {"resolution": 1},
    }


def _values(model, field, names):
    table = model.links
    return dict(
        zip(names, table.effective(field).value.decode(table.rows(names)), strict=True)
    )


def _wired_ab(model):
    names = [name for name in model.links.addresses if name.startswith("ab/")]
    return _values(model, "capacity", names)


def test_engine_locates_wire_capacity_below_fixed_resolution():
    start = _pair({"A": 7, "B": 0})
    start["units"] = {"resolution": 4, "precision": 0.125}
    wired, _ = _wire(start, pop="pair")
    document = model_document(wired)
    assert document["units"] == {"resolution": 4, "precision": 0.125}
    document["domains"] = {
        "net": {"nodes": "**", "forwarding": {"routing": "centralized_te"}}
    }
    document["demands"] = {
        "d": {"source": "A/r[2]", "destination": "B/r[2]", "rate": 3}
    }
    document["questions"] = {"fit": {"type": "placement", "demands": "d"}}
    request = ask(build_model(document), "fit")
    assert list(request.network.capacity.from_a.values()) == [4, 3]
    assert list(request.network.capacity.from_b.values()) == [0, 0]

    frontend = pytest.importorskip("ngraph.frontend")
    with pytest.raises(Refused) as refused:
        frontend.run(request, workers=1)
    (issue,) = refused.value.refusals
    assert issue.rule == "engine-refused"
    assert issue.message == (
        "capacity 3 on 'ab/w02' from 'A/r[2]' is below one unit of the quantum 4 "
        "(units.resolution); write resolution: 2 or finer, or use auto; "
        "at resolution 2 this capacity reads as 2"
    )
    assert tuple(place.key_path for place in issue.places) == (
        ("network", "links", "ab", "links", "w02", "capacity", "A/r[2]"),
    )

    document["units"]["resolution"] = 2
    model = build_model(document)
    request = ask(model, "fit")
    (study,) = attach(model, request, frontend.run(request, workers=1)).studies
    assert study.leaf_value("offered", 0) == [4]
    assert study.leaf_value("delivered", 0) == [2]


def _wires_over(model, carrier):
    (row,) = model.physical.rows([carrier])
    carrier_links = model.links.relation("runs_over")
    forwards = model.links.column("forwards")
    return {
        name
        for i, name in enumerate(model.links.addresses)
        if forwards.value_at(i) and row in carrier_links.targets_at(i)
    }


def _failed_wires(model, target):
    (study,) = ask(model, "check").studies
    cases = study.cases
    labels = [cause_labels(model, cause) for cause in cases.causes]
    loss = labels.index((("cut", target),))
    forwards = model.links.column("forwards")
    return {
        model.links.addresses[row]
        for row in cases.links.targets_at(loss)
        if forwards.value_at(row)
    }


def _ends(model, names):
    return dict(
        zip(
            names,
            zip(
                _values(model, "end_a", names).values(),
                _values(model, "end_b", names).values(),
                strict=True,
            ),
            strict=True,
        )
    )


def test_inherited_location_selects_the_same_design():
    expected = {
        f"ab/w{i:02d}": (f"M/A/leaf[{i}]", f"M/B/leaf[{i}]") for i in range(1, 17)
    }
    leaves = {
        f"M/{site}/{kind}[{i}]"
        for site, (kind, count) in product("AB", (("leaf", 16), ("spine", 4)))
        for i in range(1, count + 1)
    }
    for explicit in (True, False):
        start = _pair(3200, ("M/A", "M/B"))
        start["physical"] = {"M": {"attrs.kind": "metro"}}
        nodes = start["network"]["nodes"]
        start["network"]["nodes"] = {"M": {"location": "M", "nodes": nodes}}
        if explicit:
            for site in nodes.values():
                site["location"] = "/M"
        model, _ = _wire(start, pop=CLOS, at=["M"])
        assert set(model.nodes.address(resolved_network(model).leaves)) == leaves
        assert _ends(model, sorted(_wired_ab(model))) == expected


def test_edge_marks_from_rules_and_from_devices_give_the_same_pairs():
    expected = {"ab/w01": ("A/p", "B/p"), "ab/w02": ("A/q", "B/q")}
    for marks in ("explicit", "mixed", "rule"):
        start = _pair(12)
        for side, node in start["network"]["nodes"].items():
            node.update(location=side)
            node["attrs.mark_for_wiring"] = True
        start["physical"] = {
            "A": {},
            "B": {},
            "cable": {"ends": ["A", "B"], "length": 1},
        }
        start["blueprints"]["flags"] = {
            "nodes": {
                "p": {"attrs.edge": True} if marks != "rule" else {},
                "q": {"attrs.edge": True}
                if marks == "explicit"
                else {"attrs.mark_for_wiring": True},
            }
        }
        if marks == "explicit":
            start["network"]["links"]["ab"]["via"] = "/cable"
        else:
            rule = {"nodes": "**", "set": {"attrs.edge": True}}
            if marks == "mixed":
                rule["match"] = {"attrs.mark_for_wiring": True}
            start["rules"] = [rule, {"links": "ab", "set": {"via": "/cable"}}]
        model, _ = _wire(start, pop="flags")
        leaves = resolved_network(model).leaves
        assert model.nodes.effective("attrs.edge").value.decode(leaves) == [True] * 4
        assert _ends(model, sorted(_wired_ab(model))) == expected
        assert _wired_ab(model) == {"ab/w01": 6, "ab/w02": 6}
        assert _wires_over(model, "cable") == set(expected)


@pytest.fixture
def dc_sites():
    sited, _ = run(
        [
            {"sites": {"pops": 1, "dc_at": ["A", "B"]}},
            {"site_links": {"intra_metro": 1, "dc_to_pop": 1, KIND: 1}},
        ],
        steps=STEPS,
        start=build_model(
            {
                "physical": {
                    "A": {"attrs.kind": "metro"},
                    "B": {"attrs.kind": "metro"},
                    "section": {
                        "ends": ["A", "B"],
                        "length": 5,
                        "attrs.kind": "segment",
                    },
                    "corridor": {"segments": ["section"]},
                }
            }
        ),
    )
    start = model_document(sited)
    for site, tenant in (("A", "one"), ("B", "two")):
        start["network"]["nodes"][site]["nodes"]["dc"]["attrs"]["tenant"] = tenant
    return start


def _replay_and_size(tmp_path, document):
    path = tmp_path / "matrix.yml"
    path.write_text(write_model(build_model(document)), encoding="utf-8")
    start = {key: value for key, value in document.items() if key != "demands"}
    sized, record = run(
        [
            {"traffic": {"file": path}},
            {"sizing": {"headroom": 1, "dc_to_pop_factor": 1}},
        ],
        steps=STEPS,
        start=build_model(start),
    )
    assert [step["name"] for step in record] == ["traffic", "sizing"]
    names = list(model_document(sized)["network"]["links"])
    assert len(names) == 3
    assert _values(sized, "capacity", names) == dict.fromkeys(names, 11)
    return sized


def _demand_ends(model, name):
    (row,) = model.demands.rows([name])
    return tuple(
        model.nodes.address(model.demands.relation(end).targets_at(row))
        for end in ("source", "destination")
    )


@pytest.mark.parametrize("shape", ["text", "list", "nodes"])
def test_replayed_direct_dc_addresses_follow_the_devices(tmp_path, dc_sites, shape):
    def address(name):
        if shape == "list":
            return [name]
        if shape == "nodes":
            return {"nodes": name}
        return name

    def demands(a, b):
        return {
            "out": {
                "source": address(a),
                "destination": address(b),
                "rate": 11,
                "priority": 3,
            },
            "back": {
                "source": address(b),
                "destination": address(a),
                "rate": 5,
                "priority": 1,
            },
        }

    dc_sites["demands"] = {"default": {"demands": demands("/A/dc", "B/dc")}}
    start = _replay_and_size(tmp_path, dc_sites)
    assert _demand_ends(start, "default/out") == (["A/dc"], ["B/dc"])
    assert _demand_ends(start, "default/back") == (["B/dc"], ["A/dc"])
    model, _ = _wire(start)
    assert model_document(model)["demands"]["default"]["demands"] == demands(
        "/A/dc/dc/dc", "B/dc/dc/dc"
    )
    assert _demand_ends(model, "default/out") == (["A/dc/dc/dc"], ["B/dc/dc/dc"])
    assert _demand_ends(model, "default/back") == (["B/dc/dc/dc"], ["A/dc/dc/dc"])
    site_link_names = list(model_document(start)["network"]["links"])
    assert _values(model, "capacity", site_link_names) == dict.fromkeys(
        site_link_names, 11
    )


@pytest.mark.parametrize(
    ("shape", "side"),
    [
        ("role-filter", "source"),
        ("site-condition", "source"),
        ("site-condition", "destination"),
        ("condition-with-device-control", "source"),
        ("filtered-list", "source"),
        ("same-address-union", "source"),
        ("wrapped-list", "source"),
        ("label-selector", "source"),
        ("variable", "source"),
        ("grouped", "source"),
        ("template", "source"),
        ("expanded", "source"),
    ],
)
def test_replayed_indirect_dc_ends_are_refused_before_wiring(
    tmp_path, dc_sites, shape, side, monkeypatch
):
    import netlab_topogen._wiring as step

    demand = {"source": "/A/dc", "destination": "/B/dc", "rate": 11, "priority": 4}
    dc_sites["demands"] = {"default": {"demands": {"ab": demand}}}
    site = "A" if side == "source" else "B"
    address = f"/{site}/dc"
    tenant = "one" if site == "A" else "two"
    if shape == "role-filter":
        demand[side] = {"nodes": address, "match": {"attrs.role": "dc"}}
    elif shape in ("site-condition", "condition-with-device-control"):
        demand[side] = {"nodes": address, "match": {"attrs.tenant": tenant}}
        if shape == "condition-with-device-control":
            dc_sites["network"]["nodes"]["B"]["nodes"]["dc"]["attrs"]["tenant"] = "one"
            dc_sites["rules"] = [
                {
                    "nodes": "**",
                    "match": {"attrs.role": "dc"},
                    "set": {"attrs.tenant": "one"},
                }
            ]
    elif shape == "filtered-list":
        demand[side] = {
            "nodes": [address, f"/{site}/pop[1]"],
            "match": {"attrs.role": "dc"},
        }
    elif shape == "same-address-union":
        demand[side] = {
            "nodes": [address, address.lstrip("/")],
            "match": {"attrs.role": "dc"},
        }
    elif shape == "wrapped-list":
        demand[side] = {"nodes": [address]}
    elif shape == "label-selector":
        demand[side] = {"nodes": "**", "match": {"attrs.tenant": tenant}}
    elif shape == "variable":
        dc_sites["vars"] = {"sender": address}
        demand[side] = "$sender"
    elif shape == "grouped":
        for end in ("source", "destination"):
            demand[end] = {"nodes": demand[end], "group_by": "location"}
        demand["group_mode"] = "group_pairwise"
    elif shape == "template":
        dc_sites["blueprints"] = {"fixed-traffic": {"demands": {"ab": demand}}}
        dc_sites["demands"] = {"default": {"blueprint": "fixed-traffic"}}
    else:
        demand.update(
            expand={"mode": "zip", "vars": [{"src": ["A", "B"]}, {"dst": ["B", "A"]}]},
            source="$src/dc",
            destination="$dst/dc",
        )

    if shape in ("variable", "template", "expanded"):
        with pytest.raises(ValueError, match="materialize the matrix first") as refusal:
            _replay_and_size(tmp_path, dc_sites)
        assert str(tmp_path / "matrix.yml") in str(refusal.value)
        assert refusal.value.__notes__ == ["recipe[0]['traffic']"]

        rows = {
            "ab": {"source": "/A/dc", "destination": "/B/dc", "rate": 11, "priority": 4}
        }
        if shape == "expanded":
            rows["ba"] = rows["ab"] | {"source": "/B/dc", "destination": "/A/dc"}
        literal = {"default": {"demands": rows}}
        replayed = _replay_and_size(tmp_path, dc_sites | {"demands": literal})
        assert model_document(replayed)["demands"] == literal

        sized, record = run(
            [{"sizing": {"headroom": 1, "dc_to_pop_factor": 1}}],
            steps=STEPS,
            start=build_model(dc_sites),
        )
        assert [step["name"] for step in record] == ["sizing"]
        names = list(model_document(sized)["network"]["links"])
        assert len(names) == 3
        assert _values(sized, "capacity", names) == dict.fromkeys(names, 11)
    else:
        sized = _replay_and_size(tmp_path, dc_sites)
    name = "default/ab"
    if shape == "expanded":
        name = "default/ab[A][B]"
        assert _demand_ends(sized, "default/ab[B][A]") == (["B/dc"], ["A/dc"])
    assert _demand_ends(sized, name) == (["A/dc"], ["B/dc"])
    original = model_document(sized)

    def unexpected_expansion(_document):
        pytest.fail("unsupported DC end reached blueprint expansion")

    monkeypatch.setattr(step, "_with_library", unexpected_expansion)
    with pytest.raises(ValueError) as error:
        _wire(sized)
    assert str(error.value) == (
        f"demand {name!r}: {side} selects DC site {site + '/dc'!r}. "
        f"Write the DC device's address {site + '/dc/dc/dc'!r}."
    )
    assert error.value.__notes__ == ["recipe[0]['wiring']"]
    assert model_document(sized) == original


def test_resolving_a_dc_among_other_demand_targets_is_refused(dc_sites):
    dc_sites["demands"] = {
        "ab": {
            "source": ["/A/dc", "/A/pop[1]"],
            "destination": "/B/dc",
            "mode": "combine",
            "rate": 11,
        }
    }
    assert _demand_ends(build_model(dc_sites), "ab") == (["A/dc", "A/pop[1]"], ["B/dc"])
    with pytest.raises(ValueError) as error:
        _wire(dc_sites)
    assert str(error.value) == (
        "demand 'ab': source selects DC site 'A/dc'. "
        "Write the DC device's address 'A/dc/dc/dc'."
    )


def test_demand_filter_on_a_non_dc_end_is_unchanged(dc_sites):
    dc_sites["network"]["nodes"]["host"] = {"attrs.role": "host"}
    destination = {"nodes": "**", "match": {"attrs.role": "host"}}
    dc_sites["demands"] = {
        "to-host": {"source": "/A/dc", "destination": destination, "rate": 11}
    }
    model, _ = _wire(dc_sites)
    assert model_document(model)["demands"]["to-host"] == {
        "source": "/A/dc/dc/dc",
        "destination": destination,
        "rate": 11,
    }
    assert _demand_ends(model, "to-host") == (["A/dc/dc/dc"], ["host"])


def test_toy_pairs_41_wires_and_preserves_every_site_link():
    start = yaml.safe_load(TOY)
    start["blueprints"] = {"toy_clos": TOY_CLOS}
    sized, _ = run(
        [
            {"sites": {"pops": 2, "dc_at": ["A", "B"]}},
            {"site_links": {"intra_metro": 1600, "dc_to_pop": 1600, KIND: 800}},
            {
                "traffic": {
                    "model": "uniform",
                    "seed": 11,
                    "dc_power": {"A/dc": 2, "B/dc": 3},
                    "rate_per_power": 1,
                }
            },
        ],
        steps=STEPS,
        start=build_model(start),
    )
    original = model_document(sized)
    site_links_before = model_document(sized)["network"]["links"]
    expected = {
        ("intra_metro", f"{m}/pop[1]", f"{m}/pop[2]"): (1600, 32, 2 if m != "C" else 1)
        for m in "ABC"
    }
    expected.update(
        {
            ("dc_to_pop", f"{m}/dc", f"{m}/pop[{i}]"): (1600, metric, 2)
            for m, (i, metric) in product("AB", ((1, 1), (2, 32)))
        }
    )
    expected.update(
        {
            (KIND, f"{a}/pop[{i}]", f"{b}/pop[{i}]"): (800, km, 2)
            for (a, b, km), i in product(
                (("A", "B", 400), ("A", "C", 500), ("B", "C", 500)), (1, 2)
            )
        }
    )
    assert len(site_links_before) == len(expected) == 13
    for use_clos, device_count, wire_count in ((False, 8, 13), (True, 20, 41)):
        params = {"pop": "toy_clos", "at": ["A", "B"]} if use_clos else {}
        model, _ = _wire(sized, **params)
        assert model_document(sized) == original
        document = model_document(model)
        assert document["physical"] == original["physical"]
        assert document["demands"]["default"]["demands"] == {
            "pair-1": {
                "source": "A/dc/dc/dc",
                "destination": "B/dc/dc/dc",
                "priority": 0,
                "rate": 2.5,
            },
            "pair-2": {
                "source": "B/dc/dc/dc",
                "destination": "A/dc/dc/dc",
                "priority": 0,
                "rate": 2.5,
            },
        }
        network = resolved_network(model)
        assert (len(network.leaves), len(network.link_rows)) == (
            device_count,
            wire_count,
        )
        leaves = set(model.nodes.address(network.leaves))
        assert {"A/dc/dc/dc", "B/dc/dc/dc"} == {n for n in leaves if "/dc/" in n}
        holders = document["network"]["links"]
        assert holders.keys() == site_links_before.keys()
        names = list(holders)
        budgets = _values(model, "capacity", names)
        carrier_wires = {}
        for name, old in site_links_before.items():
            kind = old["attrs"]["kind"]
            a, b = [end.lstrip("/") for end in old["ends"]]
            budget, metric, count = expected[kind, a, b]
            count = count if use_clos else 1
            assert holders[name]["ends"] == old["ends"]
            assert "capacity" not in holders[name]
            assert budgets[name] == budget
            wires = [f"{name}/w{i:02d}" for i in range(1, count + 1)]
            assert set(holders[name]["links"]) == {w.rsplit("/", 1)[1] for w in wires}
            assert _values(model, "capacity", wires) == dict.fromkeys(
                wires, budget // count
            )
            assert _values(model, "metric", wires) == dict.fromkeys(wires, metric)
            assert _values(model, "attrs.kind", wires) == dict.fromkeys(wires, kind)
            carrier_wires.setdefault(old["via"].lstrip("/"), set()).update(wires)
            for i, wire in enumerate(wires, 1):
                expected_ends = [
                    f"{site}/dc/dc"
                    if site.endswith("/dc")
                    else f"{site}/leaf[{i}]"
                    if use_clos and site[0] in "AB"
                    else f"{site}/core"
                    for site in (a, b)
                ]
                assert [
                    _values(model, field, [wire])[wire] for field in ("end_a", "end_b")
                ] == expected_ends
        for carrier, wires in carrier_wires.items():
            assert _wires_over(model, carrier) == wires
        document.update(
            domains={
                "net": {"nodes": "**", "forwarding": {"routing": "centralized_te"}}
            },
            failures={"cut": {"physical": "s-ax"}},
            questions={
                "check": {"type": "placement", "demands": "**", "failures": ["cut"]}
            },
        )
        model = build_model(document)
        assert _failed_wires(model, "s-ax") == carrier_wires["ab"] | carrier_wires["ac"]
        assert budgets["link:A%2Fpop%5B1%5D:B%2Fpop%5B1%5D:ab"] == 800


@pytest.mark.parametrize(
    ("design", "capacities"),
    [
        (SINGLE, [3200]),
        (CLOS, [200] * 16),
        (DRAGONFLY, [153] * 8 + [152] * 13),
        (CUSTOM, [200] * 16),
    ],
)
def test_paper_link_3200(design, capacities):
    model, _ = _wire(_pair(3200), pop=design)
    assert _wired_ab(model) == {
        f"ab/w{i:02d}": capacity for i, capacity in enumerate(capacities, 1)
    }
    assert _values(model, "capacity", ["ab"]) == {"ab": 3200}


def test_named_remainder_and_failure_do_not_depend_on_record_order():
    start = _pair()
    start["blueprints"]["pair"] = {
        **PAIR,
        "links": {"inside": {"ends": ["r[1]", "r[2]"], "capacity": 11}},
    }
    first, _ = _wire(start, pop="pair")
    start["network"]["nodes"] = dict(reversed(list(start["network"]["nodes"].items())))
    second, _ = _wire(start, pop="pair")
    reordered = model_document(second)
    wires = reordered["network"]["links"]["ab"]["links"]
    reordered["network"]["links"]["ab"]["links"] = dict(reversed(list(wires.items())))
    for wired in (first, build_model(reordered)):
        assert _wired_ab(wired) == {"ab/w01": 6, "ab/w02": 5}
        assert _values(wired, "capacity", ["ab"]) == {"ab": 11}
        document = model_document(wired)
        document.update(
            domains={
                "net": {"nodes": "**", "forwarding": {"routing": "centralized_te"}}
            },
            demands={"d": {"source": "A/r[1]", "destination": "B/r[1]", "rate": 11}},
            failures={"cut": {"links": "ab/w01"}},
            questions={
                "check": {"type": "placement", "demands": "d", "failures": ["cut"]}
            },
        )
        model = build_model(document)
        failed = _failed_wires(model, "ab/w01")
        assert failed == {"ab/w01"}
        # The healthy cut between sites is 6 + 5. The failed cut keeps 5;
        # the two 11-unit internal links make that second route usable.
        for excluded, expected in ((set(), 11), (failed, 5)):
            network = resolved_network(model)
            graph = nx.DiGraph()
            for i, row in enumerate(network.link_rows):
                if model.links.addresses[row] in excluded:
                    continue
                a, b = model.nodes.address([network.a[i], network.b[i]])
                graph.add_edge(a, b, capacity=network.capacity.from_a.value_at(i))
                graph.add_edge(b, a, capacity=network.capacity.from_b.value_at(i))
            assert nx.maximum_flow_value(graph, "A/r[1]", "B/r[1]") == expected


@pytest.mark.parametrize(
    ("design", "devices", "wires", "fabric", "per_link"),
    [
        (SINGLE, 13, 27, 0, {1: 27}),
        (CLOS, 127, 756, 384, {1: 4, 16: 23}),
        (DRAGONFLY, 133, 739, 252, {1: 4, 21: 23}),
        (CUSTOM, 103, 612, 240, {1: 4, 16: 23}),
    ],
)
def test_frozen_five_metro_study(tmp_path, design, devices, wires, fabric, per_link):
    # Four links join only single-router sites: two rings and two D–E links.
    start, (_, links_record) = five_metro_sites()
    path = tmp_path / "sites.yml"
    original = write_model(start)
    path.write_text(original, encoding="utf-8")
    model, (record,) = _wire(read_model(path), pop=design, at=list(BUILT_METROS))
    assert record["input_digest"] == links_record["output_digest"]
    assert path.read_text(encoding="utf-8") == original

    expected_links = {(f"{m}/pop[1]", f"{m}/pop[2]"): (3200, 32) for m in METROS}
    expected_links.update(
        {
            (f"{m}/dc", f"{m}/pop[{i}]"): (3201, metric)
            for m in BUILT_METROS
            for i, metric in [(1, 1), (2, 32)]
        }
    )
    expected_links.update(
        {
            (f"{a}/pop[{i}]", f"{b}/pop[{i}]"): (3202, length)
            for (a, b), length in CORRIDORS.items()
            for i in [1, 2]
        }
    )
    network = resolved_network(model)
    kinds = model.links.column("attrs.kind")
    assert (len(network.leaves), len(network.link_rows)) == (devices, wires)
    assert sum(kinds.value_at(i) == "fabric" for i in network.link_rows) == fabric

    site_devices = {
        f"{m}/pop[{i}]": _devices(design if m in BUILT_METROS else SINGLE)
        for m, i in product(METROS, (1, 2))
    } | {f"{m}/dc": {"dc/dc": ("dc", True)} for m in BUILT_METROS}
    assert set(model.nodes.address(network.leaves)) == {
        f"{site}/{device}" for site, local in site_devices.items() for device in local
    }

    holders = model_document(model)["network"]["links"]
    assert Counter(len(link["links"]) for link in holders.values()) == per_link
    assert {
        tuple(e.removeprefix("/") for e in holder["ends"])
        for holder in holders.values()
    } == expected_links.keys()
    for name, holder in holders.items():
        a, b = (end.removeprefix("/") for end in holder["ends"])
        budget, metric = expected_links[a, b]
        left, right = (
            [device for device, (_, edge) in site_devices[site].items() if edge]
            for site in (a, b)
        )
        count = max(len(left), len(right))
        quotient, remainder = divmod(budget, count)
        expected = {
            f"{name}/w{i + 1:02}": (
                f"{a}/{left[i % len(left)]}",
                f"{b}/{right[i % len(right)]}",
            )
            for i in range(count)
        }
        assert _ends(model, sorted(expected)) == expected
        assert _values(model, "metric", sorted(expected)) == dict.fromkeys(
            expected, metric
        )
        assert _values(model, "capacity", sorted(expected)) == {
            wire: quotient + (i < remainder) for i, wire in enumerate(expected)
        }
        assert _values(model, "capacity", [name]) == {name: budget}


@pytest.mark.parametrize("ends", [("A", "B"), ("B", "A")])
def test_directional_budget_keys_follow_sending_devices(ends):
    model, _ = _wire(_pair({"A": 306, "B": 200}, ends), pop="pair")
    assert _wired_ab(model) == {
        "ab/w01": {"A/r[1]": 153, "B/r[1]": 100},
        "ab/w02": {"A/r[2]": 153, "B/r[2]": 100},
    }
    assert _values(model, "capacity", ["ab"]) == {"ab": {"A": 306, "B": 200}}


@pytest.mark.parametrize(
    ("rate", "expected"),
    [
        (0, {"ab/w01": 0, "ab/w02": 0}),
        (1, {"ab/w01": 1, "ab/w02": 0}),
        (2**53 + 1, {"ab/w01": 4503599627370497, "ab/w02": 4503599627370496}),
        (1e23, {"ab/w01": 5 * 10**22, "ab/w02": 5 * 10**22}),
        (
            {"A": 0, "B": 1},
            {
                "ab/w01": {"A/r[1]": 0, "B/r[1]": 1},
                "ab/w02": {"A/r[2]": 0, "B/r[2]": 0},
            },
        ),
    ],
)
def test_zero_and_wide_budgets_are_exact(rate, expected):
    model, _ = _wire(_pair(rate), pop="pair")
    assert _wired_ab(model) == expected
    expected_budget = 10**23 if rate == 1e23 else rate
    assert _values(model, "capacity", ["ab"]) == {"ab": expected_budget}


def test_empty_site_selection_still_checks_the_blueprint():
    start = {"network": {"nodes": {"A": {}}}}
    with pytest.raises(ValueError, match="unknown PoP blueprint 'typo'"):
        _wire(start, pop="typo")
    assert model_document(_wire(start, pop="single_router")[0]) == start


def test_wiring_refuses_a_split_of_the_binary_approximation_to_the_budget(monkeypatch):
    import netlab_topogen._wiring as step

    start = _pair(1e23)
    model = _wire(start, pop="pair")[0]
    assert _values(model, "capacity", ["ab"]) == {"ab": 10**23}
    monkeypatch.setattr(
        step,
        "split_capacity",
        lambda budget, names: dict.fromkeys(names, 5 * 10**22 - 2**22),
    )
    with pytest.raises(ValueError) as error:
        _wire(start, pop="pair")
    assert str(error.value) == (
        "link 'ab': wires from 'A' total 99999999999999991611392, "
        "not budget 100000000000000000000000"
    )


@pytest.mark.parametrize(
    ("sender", "required", "actual"), [("A", 306, 305), ("B", 200, 199)]
)
def test_wiring_refuses_a_short_sending_direction(
    monkeypatch, sender, required, actual
):
    import netlab_topogen._wiring as step

    start = _pair({"A": 306, "B": 200})
    model = _wire(start, pop="pair")[0]
    assert _values(model, "capacity", ["ab"]) == {"ab": {"A": 306, "B": 200}}

    def short(budget, wire_names):
        assert wire_names == ["w01", "w02"]
        return {"w01": budget // 2 - (budget == required), "w02": budget // 2}

    monkeypatch.setattr(step, "split_capacity", short)
    with pytest.raises(ValueError) as error:
        _wire(start, pop="pair")
    assert (
        str(error.value)
        == f"link 'ab': wires from {sender!r} total {actual}, not budget {required}"
    )
    assert error.value.__notes__ == ["recipe[0]['wiring']"]


def test_fractional_budget_is_refused_by_link_name():
    start = _pair()
    assert _wired_ab(_wire(start, pop="pair")[0]) == {
        "ab/w01": 6,
        "ab/w02": 5,
    }
    start["network"]["links"]["ab"]["capacity"] = {"A": 3200.5, "B": 200}
    original = deepcopy(start)
    with pytest.raises(ValueError) as error:
        _wire(start, pop="pair")
    assert (
        str(error.value)
        == "link 'ab': budget must be a finite nonnegative whole number"
    )
    assert error.value.__notes__ == ["recipe[0]['wiring']"]
    assert start == original


def test_pairwise_requires_an_integer_multiple_and_cycles_the_smaller_end():
    from netlab_topogen._wiring import _wire_link

    link = _site_link("A", "B", 12)
    devices = {
        "A": ["A/r[1]", "A/r[2]"],
        "B": ["B/r[1]", "B/r[2]", "B/r[3]", "B/r[4]"],
    }
    actual = _wire_link("ab", link, ("A", "B"), 12, KIND, devices)
    assert [r["ends"] for r in actual["links"].values()] == [
        ["/A/r[1]", "/B/r[1]"],
        ["/A/r[2]", "/B/r[2]"],
        ["/A/r[1]", "/B/r[3]"],
        ["/A/r[2]", "/B/r[4]"],
    ]
    assert [r["capacity"] for r in actual["links"].values()] == [3, 3, 3, 3]
    devices["B"].pop()
    with pytest.raises(
        ValueError, match="^link 'ab': 2 and 3 edge devices cannot be paired$"
    ):
        _wire_link("ab", link, ("A", "B"), 12, KIND, devices)


def test_no_edge_devices_is_a_located_refusal():
    start = _pair()
    assert len(_wired_ab(_wire(start, pop="pair")[0])) == 2
    start["blueprints"]["no_edge"] = {"nodes": {"r": {}}}
    with pytest.raises(ValueError) as error:
        _wire(start, pop="no_edge")
    assert str(error.value) == "link 'ab': site 'A' has no edge devices"
    with pytest.raises(ValueError, match="link 'ab': site 'A' has no edge devices"):
        _wire(start, pop="no_edge", wire_capacity=11)


@pytest.mark.parametrize("shape", ["counted", "scoped", "untagged"])
def test_wiring_does_not_consume_nonplain_site_links(shape):
    start = _pair()
    assert len(_wired_ab(_wire(start, pop="pair")[0])) == 2
    links = start["network"]["links"]
    link = links["ab"]
    if shape == "counted":
        link["count"] = 2
        message = "link 'ab[1]': wiring requires one plain named site link"
    elif shape == "scoped":
        link = links.pop("ab")
        start["network"]["nodes"] = {
            "metro": {"nodes": start["network"]["nodes"], "links": {"ab": link}}
        }
        message = "link 'metro/ab': wiring requires one plain named site link"
    else:
        del link["attrs.kind"]
        message = "link 'ab': expected a site link with two site endpoints"
    with pytest.raises(ValueError) as error:
        _wire(start, pop="pair")
    assert str(error.value) == message


def test_isolated_sites_and_unrelated_links():
    start = _pair()
    del start["network"]["links"]
    isolated, _ = _wire(start)
    assert "links" not in model_document(isolated)["network"]
    assert list(isolated.nodes.addresses) == ["A", "A/core", "B", "B/core"]
    start["network"]["nodes"].update({"X": {}, "Y": {}})
    start["network"]["links"] = {"xy": {"ends": ["X", "Y"], "capacity": 17}}
    model, _ = _wire(start)
    assert model_document(model)["network"]["links"] == start["network"]["links"]


def test_already_wired_site_cannot_be_wired_again():
    wired, _ = _wire(_pair(), pop="pair")
    with pytest.raises(ValueError) as error:
        _wire(wired)
    assert str(error.value) == "site 'A' already holds devices"


@pytest.mark.parametrize(
    ("params", "error", "message"),
    [
        ({"pop": ""}, ValueError, "pop must be a nonempty blueprint name"),
        ({"pop": "SingleRouter"}, ValueError, "unknown PoP blueprint 'SingleRouter'"),
        ({"at": "A"}, ValueError, "at must be a list of metro names"),
        ({"at": ["A"]}, ValueError, "at names a place that is not a metro: 'A'"),
        (
            {"split": "whole"},
            TypeError,
            "unknown option 'split'. Step 'wiring' accepts pop, at, wire_capacity.",
        ),
        (
            {"mode": "mesh"},
            TypeError,
            "unknown option 'mode'. Step 'wiring' accepts pop, at, wire_capacity.",
        ),
    ],
)
def test_invalid_recipe_parameters(params, error, message):
    start = _pair()
    assert _wired_ab(_wire(start)[0]) == {"ab/w01": 11}
    with pytest.raises(error) as seen:
        _wire(start, **params)
    assert str(seen.value) == message


@pytest.mark.parametrize("edge", [False, 1, 1.0], ids=["false", "integer", "float"])
def test_existing_packaged_definition_is_reused_and_conflict_is_refused(edge):
    start = _pair()
    start["blueprints"][SINGLE] = {
        "nodes": {"core": {"attrs": {"edge": True, "role": "core"}}}
    }
    model, _ = _wire(start)
    assert model_document(model)["blueprints"][SINGLE] == start["blueprints"][SINGLE]
    start["blueprints"][SINGLE]["nodes"]["core"]["attrs"]["edge"] = edge
    with pytest.raises(ValueError) as error:
        _wire(start)
    assert (
        str(error.value)
        == "blueprints definition 'single_router' conflicts with the site library"
    )


def _library_parts():
    resource = files("netlab_topogen").joinpath("site_blueprints.yml")
    return yaml.safe_load(resource.read_bytes())["components"]


def _with_part(attrs, rule=None):
    start = _pair(3200)
    part = {"capex": 7, "power": 1, "power_max": 2}
    start["components"] = {"800G-DR4": {**part, **({"attrs": attrs} if attrs else {})}}
    if rule is not None:
        start["rules"] = [
            {"components": "800G-DR4", "set": {"attrs.capacity": rule}},
        ]
    return start


def test_a_part_of_the_model_sets_the_price_of_the_library_part():
    start = _with_part({"capacity": 800})
    model, _ = _wire(start, pop=CLOS)
    parts = model_document(model)["components"]
    assert parts["800G-DR4"] == start["components"]["800G-DR4"]
    assert parts["1600G-2xDR4"] == _library_parts()["1600G-2xDR4"]
    # 2 sites, 64 fabric links of 3200 each: 4 parts at the leaf, 2 at the spine.
    cost = model_cost(model)
    assert sum(use.count for use in cost.apart) == 2 * 64 * (4 + 2)
    supplied, _ = _wire(_with_part({}, rule=800), pop=CLOS)
    assert model_cost(supplied).apart == cost.apart


@pytest.mark.parametrize("pop", [SINGLE, CLOS])
@pytest.mark.parametrize(
    ("start", "states"),
    [
        (_with_part({"capacity": 100}), "attrs.capacity 100"),
        (_with_part({"capacity": 1600}), "attrs.capacity 1600"),
        (_with_part({}, rule=100), "attrs.capacity 100"),
        (_with_part({}), "no attrs.capacity"),
    ],
    ids=["smaller", "larger", "by-rule", "unstated"],
)
def test_a_part_of_another_capacity_does_not_replace_the_library_part(
    pop, start, states
):
    with pytest.raises(ValueError) as error:
        _wire(start, pop=pop)
    assert str(error.value) == (
        f"component '800G-DR4' has {states}, but the site library counts its "
        "optics for 800. Write attrs.capacity: 800, or give this part another "
        "name and select it with fabric_optics in the equipment step"
    )


def test_library_optics_carry_the_links_of_each_design():
    for design in (CLOS, DRAGONFLY, CUSTOM):
        model, _ = _wire(_pair(16 * 21 * 100), pop=design)
        sizes = {
            name: part["attrs"]["capacity"] for name, part in _library_parts().items()
        }
        rates = model.links.effective("capacity").value
        ends = [use for use in installed_equipment(model) if use.link is not None]
        assert ends
        for use in ends:
            size = sizes[model.components.addresses[use.component]]
            assert use.count * size == rates.value_at(use.link)


def test_docs_wiring_example():
    page = Path(__file__).resolve().parents[2] / "docs" / "recipes.md"
    section = page.read_text(encoding="utf-8").split("## Wire a sized site network", 1)[
        1
    ]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    exec(example, {})


def test_docs_example_moves_the_end_of_a_wire():
    page = Path(__file__).resolve().parents[2] / "docs" / "recipes.md"
    section = page.read_text(encoding="utf-8").split("### Move the end of a wire", 1)[1]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    exec(example, {})
    without = example.replace('        {"move_wire": {}},\n', "")
    assert without != example
    with pytest.raises(ValueError, match="'P-S' 1, 'P-T' 1"):
        exec(without, {})


@pytest.mark.parametrize("rate", [0, -1, True, "800", float("inf"), float("nan")])
def test_wire_capacity_must_be_finite_and_positive(rate):
    with pytest.raises(ValueError, match="wire_capacity"):
        wiring.function(build_model(_pair()), wire_capacity=rate)


@pytest.mark.parametrize("budget", [0, 3201, 2**53 + 1, {"A": 800, "B": 1600}])
def test_wire_capacity_refuses_inexact_or_unequal_budgets(budget):
    with pytest.raises(ValueError) as error:
        _wire(_pair(budget), wire_capacity=800)
    message = str(error.value)
    assert (
        "'ab'" in message and str(budget) in message and "wire_capacity 800" in message
    )


def test_line_count_checked_before_expansion():
    with pytest.raises(ValueError, match="link 'ab'.*row limit"):
        _wire(_pair(1), wire_capacity=1e-100)


def test_decimal_lines_keep_directional_metrics_and_counted_carriers():
    start = _pair({"A": 0.3, "B": 0.3})
    for name, node in start["network"]["nodes"].items():
        node["location"] = name
    start["physical"] = {
        "A": {},
        "B": {},
        "red": {"ends": ["A", "B"], "length": 1},
        "blue": {"ends": ["A", "B"], "length": 2},
    }
    start["network"]["links"]["ab"].update(
        metric={"A": 7, "B": 9}, via={"/red": 2, "/blue": 1}
    )
    model, _ = _wire(start, pop="pair", wire_capacity=0.1)
    names = ["ab/w01", "ab/w02", "ab/w03"]
    for name, (a, b) in _ends(model, names).items():
        assert _values(model, "capacity", [name])[name] == {a: 0.1, b: 0.1}
        assert _values(model, "metric", [name])[name] == {a: 7, b: 9}
        assert _values(model, "attrs.kind", [name])[name] == KIND
        (row,) = model.links.rows([name])
        assert {
            model.physical.addresses[c.named]: c.count
            for c in model.links.circuit_carriers(row)
        } == {"red": 2, "blue": 1}


def test_wire_capacity_continues_across_groups_and_links():
    start = _pair(3200)
    start["network"]["nodes"]["C"] = {"attrs.role": "pop"}
    start["network"]["links"]["ac"] = _site_link("C", "A", 3200)
    model, _ = _wire(start, pop=DRAGONFLY, wire_capacity=800)
    names = [f"{link}/w0{i}" for link in ("ab", "ac") for i in range(1, 5)]
    assert [
        next(x for x in pair if x.startswith("A/"))
        for pair in _ends(model, names).values()
    ] == [
        *(f"A/group[{i}]/router[1]" for i in range(1, 8)),
        "A/group[1]/router[2]",
    ]


@pytest.mark.parametrize("seed", range(6))
def test_line_distribution_on_random_networks(seed):
    rng = Random(seed)
    n = rng.randint(4, 7)
    groups, members = rng.randint(2, 4), rng.randint(2, 4)
    links = [
        (a, b, rng.randint(1, 20))
        for a, b in combinations(range(n), 2)
        if rng.random() < 0.8
    ]

    def build(sites, names, order, pop):
        start = {
            "network": {
                "nodes": {site: {"attrs.role": "pop"} for site in sites},
                "links": {
                    names[i]: _site_link(sites[a], sites[b], 800 * count)
                    for i in order
                    for a, b, count in [links[i]]
                },
            },
            "blueprints": {
                pop: {
                    "nodes": {
                        "g": {
                            "count": groups,
                            "nodes": {"r": {"count": members, "attrs.edge": True}},
                        }
                    }
                }
            },
        }
        model, _ = _wire(start, pop=pop, wire_capacity=800)
        loads = Counter()
        pairs = []
        for name, (a, b, count) in zip(names, links, strict=True):
            wires = [f"{name}/w{i:02}" for i in range(1, count + 1)]
            assert _values(model, "capacity", wires) == dict.fromkeys(wires, 800)
            assert _values(model, "capacity", [name])[name] == count * 800
            ends = _ends(model, wires)
            for site in (a, b):
                devices = [
                    d
                    for pair in ends.values()
                    for d in pair
                    if d.startswith(sites[site] + "/")
                ]
                assert len(devices) == count
                assert len(set(devices)) == min(count, groups * members)
                first = devices[:groups]
                assert len({d.rpartition("/")[0] for d in first}) == len(first)
                loads.update(devices)
                pairs.append([d.split("/", 1)[1] for d in devices])
        for site in sites:
            counts = [
                loads[f"{site}/g[{i}]/r[{j}]"]
                for i in range(1, groups + 1)
                for j in range(1, members + 1)
            ]
            assert max(counts) - min(counts) <= 1
        return pairs

    names = [f"link{i}" for i in range(len(links))]
    sites = list("ABCDEFG"[:n])
    order = list(range(len(links)))
    expected = build(sites, names, order, "original")
    rng.shuffle(order)
    assert build(sites, names, order, "original") == expected
    assert build(sites[::-1], names[::-1], order, "renamed") == expected


def test_parallel_lines_use_metric_before_link_name_and_keep_route():
    start = _pair(800)
    for name, node in start["network"]["nodes"].items():
        node["location"] = name
    start["physical"] = {
        "A": {},
        "B": {},
        "span": {"ends": ["A", "B"], "length": 1},
    }
    start["network"]["links"]["ab"]["via"] = "/span"
    start["network"]["links"]["z"] = {
        **_site_link("B", "A", 800),
        "metric": 2,
    }
    model, _ = _wire(start, pop="pair", wire_capacity=800)
    assert _ends(model, ["ab/w01", "z/w01"]) == {
        "ab/w01": ("A/r[2]", "B/r[2]"),
        "z/w01": ("A/r[1]", "B/r[1]"),
    }
    assert _wires_over(model, "span") == {"ab/w01"}


def _star(design, counts, **extra):
    """A site P of this design with a link of each number of wires."""
    spokes = [f"T{i}" for i in range(len(counts))]
    return {
        "network": {
            "nodes": {site: {"attrs.role": "pop"} for site in ("P", *spokes)},
            "links": {
                spoke: _site_link("P", spoke, 800 * count)
                for spoke, count in zip(spokes, counts, strict=True)
            },
        },
        "blueprints": {"site": {"nodes": design}},
        **extra,
    }


def _routers(count):
    return {"nodes": {"r": {"count": count, "attrs": {"edge": True, "role": "core"}}}}


def _ends_at_p(model, counts):
    """The devices at P of the wires of each link, without the name of the site."""
    return [
        [
            next(end for end in pair if end.startswith("P/")).removeprefix("P/")
            for pair in _ends(
                model, [f"T{i}/w{wire:02}" for wire in range(1, count + 1)]
            ).values()
        ]
        for i, count in enumerate(counts)
    ]


def _spread(design, counts):
    start = _star(design, counts)
    return _ends_at_p(_wire(start, pop="site", wire_capacity=800)[0], counts)


def test_every_link_reaches_both_racks_of_unequal_size():
    ends = _spread({"a": _routers(1), "b": _routers(3)}, [2] * 4)
    assert [{end[0] for end in link} for link in ends] == [{"a", "b"}] * 4
    loads = Counter(end for link in ends for end in link)
    assert loads == {"a/r[1]": 4, "b/r[1]": 2, "b/r[2]": 1, "b/r[3]": 1}


def test_wires_reach_halls_before_racks_and_racks_before_routers():
    hall = {"nodes": {"rack": {"count": 2, **_routers(2)}}}
    (two, four, six) = _spread({"hall": {"count": 2, **hall}}, [2, 4, 6])
    assert {end.split("/")[0] for end in two} == {"hall[1]", "hall[2]"}
    assert len({end.rpartition("/")[0] for end in four}) == 4
    assert len(set(six)) == 6
    assert Counter(end.split("/")[0] for end in six) == {"hall[1]": 3, "hall[2]": 3}
    racks = Counter(end.rpartition("/")[0] for end in six)
    assert sorted(racks.values()) == [1, 1, 2, 2]


def test_a_link_has_equal_shares_in_unequal_racks_while_they_have_room():
    ((*four,), (*five,)) = _spread({"a": _routers(2), "b": _routers(4)}, [4, 5])
    assert Counter(end[0] for end in four) == {"a": 2, "b": 2}
    # The third router that a would need does not exist.
    assert Counter(end[0] for end in five) == {"a": 2, "b": 3}
    assert len(set(four)) == 4 and len(set(five)) == 5


def test_a_link_keeps_its_wires_while_it_keeps_its_routers():
    halls = {
        "h": {"nodes": {"a": _routers(1), "b": _routers(2)}},
        "i": {"nodes": {"a": _routers(1), "b": _routers(1)}},
    }
    counts = [1, 5, 3, 1, 5, 5, 5]
    kept = 0
    for more in range(1, 5):
        before, after = _spread(halls, counts), _spread(halls, [*counts, more])
        for old, new, count in zip(before, after, counts, strict=False):
            # A link of whole rounds has every router and goes on where the last ended.
            if count % 5 and set(old) == set(new):
                assert old == new
                kept += 1
    assert kept


def test_a_router_beside_a_rack_is_a_part_of_its_own():
    own = {"attrs": {"edge": True, "role": "core"}}
    ends = _spread({"old": own, "new": _routers(3)}, [2, 4, 5])
    assert set(ends[0]) == {"old", "new/r[1]"}
    assert set(ends[1]) == {"old", "new/r[1]", "new/r[2]", "new/r[3]"}
    assert len(set(ends[2])) == 4
    # Beside each other, the same routers are equal parts and share evenly.
    flat = _spread({"old": own, "new": {"count": 3, **own}}, [2] * 4)
    assert set(Counter(end for link in flat for end in link).values()) == {2}


def _one_port(design, counts):
    parts = {"Box": {"attrs.ports": 1}, "Optic": {"attrs.capacity": 800}}
    equip = {"platforms": {"core": "Box"}, "optics": {"core->core": "Optic"}}
    # The far ends are not under test and have enough routers of one port.
    start = _star(design, counts, components=parts)
    start["blueprints"]["site"]["nodes"] = design
    wired, _ = _wire(start, pop="site", wire_capacity=800)
    return run(
        [{"equipment": equip}], steps={"equipment": equipment}, start=wired
    ), wired


def test_a_layout_that_fits_is_found_whatever_link_comes_first():
    racks = {"a": _routers(4), "b": _routers(1), "c": _routers(3)}
    for counts in ([2, 3], [3, 2]):
        # b has one port. The link of two wires must leave it to the other.
        _, wired = _one_port(racks, counts)
        ends = _ends_at_p(wired, counts)
        assert [len({end[0] for end in link}) for link in ends] == counts
        assert max(Counter(end for link in ends for end in link).values()) == 1


def test_too_few_ports_in_a_small_rack_are_refused_with_the_numbers():
    message = (
        "'P/a/r\\[1\\]' needs 2 ports, but platform 'Box' has 1 available. "
        "Links and their ports here: 'T0' 1, 'T1' 1"
    )
    with pytest.raises(ValueError, match=message):
        _one_port({"a": _routers(1), "b": _routers(3)}, [2, 2])


def _random_part(rng, depth):
    if not depth or rng.random() < 0.3:
        return {"attrs": {"edge": True, "role": "core"}}
    if rng.random() < 0.4:
        return _routers(rng.randint(1, 4))
    parts = range(rng.randint(1, 3))
    return {"nodes": {f"x{i}": _random_part(rng, depth - 1) for i in parts}}


@pytest.mark.parametrize("seed", range(12))
def test_wires_of_random_sites_have_equal_shares_at_every_level(seed):
    rng = Random(seed)
    design = {f"y{i}": _random_part(rng, 2) for i in range(rng.randint(2, 4))}
    counts = [rng.randint(1, 12) for _ in range(rng.randint(2, 6))]
    ends = _spread(design, counts)
    seen = {end for link in _spread(design, [40]) for end in link}
    for count, link in zip(counts, ends, strict=True):
        rounds = count // len(seen)
        extra = {end for end, wires in Counter(link).items() if wires > rounds}
        assert len(link) == count == rounds * len(seen) + len(extra)
        paths = {end: ("P", *end.split("/")) for end in seen}
        for above in {path[:k] for path in paths.values() for k in range(1, len(path))}:
            size, share = Counter(), Counter()
            for end, path in paths.items():
                if path[: len(above)] == above:
                    size[path[: len(above) + 1]] += 1
                    share[path[: len(above) + 1]] += end in extra
            # A part has fewer wires than its neighbour only if it is full.
            most = max(share.values())
            assert all(share[part] >= min(size[part], most - 1) for part in size)


@pytest.mark.parametrize("seed", range(12))
def test_racks_need_no_more_ports_than_the_site_requires(seed):
    rng = Random(100 + seed)
    sizes = [rng.randint(1, 5) for _ in range(rng.randint(2, 5))]
    counts = [rng.randint(1, len(sizes)) for _ in range(rng.randint(2, 9))]
    ends = _spread({f"k{i}": _routers(n) for i, n in enumerate(sizes)}, counts)
    most = max(Counter(end for link in ends for end in link).values())
    # With p ports each, the j widest links need no more than their j racks hold.
    widest = sorted(counts, reverse=True)
    assert most == next(
        ports
        for ports in range(1, len(counts) + 1)
        if all(
            sum(widest[:j]) <= sum(min(j, ports * size) for size in sizes)
            for j in range(1, len(counts) + 1)
        )
    )


def test_record_names_the_links_that_one_router_takes_whole():
    start = _star({"a": _routers(1), "b": _routers(3)}, [2, 1, 3])
    _, record = _wire(start, pop="site", wire_capacity=800)
    assert record[0]["single_device_links"] == {
        "T1": {"P": "P/b/r[2]", "T1": "T1/b/r[1]"}
    }
    # A site with one router has nothing to choose from.
    for params in ({"wire_capacity": 800}, {"pop": "site"}):
        assert "single_device_links" not in _wire(start, **params)[1][0]
