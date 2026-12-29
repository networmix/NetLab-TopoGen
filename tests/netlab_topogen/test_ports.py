"""Check port and line-card records and their physical failure effects."""

from collections import Counter
from copy import deepcopy
from fractions import Fraction
from itertools import product

import pytest
import yaml
from netlab_model import (
    Model,
    Refused,
    ask,
    attach,
    build_model,
    case_capacities,
    installed_equipment,
    model_document,
    select,
)

from netlab_topogen import Step, equipment, ports, run, site_links, sites, wiring
from tests.netlab_topogen.test_site_blueprints import CLOS, LIBRARY
from tests.netlab_topogen.test_sites import TOY
from tests.netlab_topogen.test_wiring import KIND, TOY_CLOS


def _step(start, **params):
    model = start if isinstance(start, Model) else build_model(start)
    return run([{"ports": params}], steps={"ports": ports}, start=model)[0]


def _pick(model, kind, pattern="**"):
    return select(model, {"physical": pattern, "match": {"attrs.kind": kind}})


def _records(model, kind):
    return model.physical.address(_pick(model, kind).rows)


def _wire(ends, rate, via, kind="dc_to_pop"):
    return {"ends": list(ends), "capacity": rate, "via": via, "attrs.kind": kind}


def _pair(rate=1600, *, single=True):
    return {
        "components": {"CoreRouter": {"capex": 1}},
        "physical": {
            "M": {
                "physical": {
                    "D": {},
                    "P": {},
                    "dp": {"ends": ["/M/D", "/M/P"], "attrs.kind": "metro_cable"},
                },
            }
        },
        "network": {
            "nodes": {
                "D": {"location": "M/D"},
                "P": {
                    "location": "M/P",
                    **({"hardware": {"component": "CoreRouter"}} if single else {}),
                },
            },
            "links": {"dp": _wire(("D", "P"), rate, "/M/dp")},
        },
    }


def _stub(*, single=True, corridor_rate=6400):
    doc = _pair(single=single)
    physical = doc["physical"]
    physical["T"] = {}
    network = doc["network"]
    network["nodes"]["T"] = {"location": "T"}
    if not single:
        fixed = {"leaf": "LeafRouter", "spine": "SpineRouter"}
        doc["components"].update({name: {"capex": 1} for name in fixed.values()})
        network["nodes"]["P"]["nodes"] = {
            role: {"count": 2, "hardware": {"component": name}}
            for role, name in fixed.items()
        }
    links = network["links"]
    del links["dp"]

    leaves = ("P",) if single else ("P/leaf[1]", "P/leaf[2]")
    for j, leaf in enumerate(leaves, 1):
        links[f"dp-{j}"] = _wire(("D", leaf), 6400 // len(leaves), "/M/dp")
        for i, length in ((1, 10), (2, 30)):
            physical[f"s{i}"] = {
                "ends": ["M/P", "T"],
                "length": length,
                "attrs.kind": "segment",
            }
            physical[f"c{i}"] = {"segments": [f"s{i}"]}
            links[f"pt-{i}-{j}"] = _wire(
                (leaf, "T"), corridor_rate // len(leaves), f"/c{i}", KIND
            )
    if not single:
        for i, j in product((1, 2), repeat=2):
            links[f"fabric-{i}-{j}"] = {
                "ends": [f"P/leaf[{i}]", f"P/spine[{j}]"],
                "capacity": 3200,
                "attrs.kind": "fabric",
            }
    doc["domains"] = {
        "net": {"nodes": "**", "forwarding": {"routing": "centralized_te"}}
    }
    doc["demands"] = {"d": {"source": "D", "destination": "T", "rate": 6400}}
    return doc


def _outcomes(document, kind, *, names="**", by=None):
    doc = deepcopy(document)
    doc["failures"] = {
        "fault": {
            "physical": names,
            "match": {"attrs.kind": kind},
            "any": 1,
            **({"weight_by": by} if by else {}),
        }
    }
    doc["questions"] = {
        "fit": {"type": "placement", "demands": "d", "failures": ["fault"]}
    }
    model = build_model(doc)
    request = ask(model, "fit")
    cases = request.studies[0].cases
    assert cases.chances is not None
    capacities = request.network.capacity.from_a
    base = dict(
        zip(
            request.network.link_rows,
            capacities.decode(range(len(capacities.state))),
            strict=True,
        )
    )
    results = []
    for i, cause in enumerate(cases.causes):
        if not cause:
            continue
        lower = case_capacities(model, request.network, cases.circuits[i])
        live = base | {row: from_a for row, (from_a, _) in lower.items()}
        live.update(dict.fromkeys(cases.links.targets_at(i), 0))
        left = right = 0
        for row, rate in live.items():
            name = model.links.addresses[row]
            if name.startswith("dp-"):
                left += rate
            if name.startswith("pt-"):
                right += rate
        # The two serial cuts carry all in-city and parallel corridor wires.
        # With the intact fabric, a flow of this size is feasible by sharing
        # the two leaves' equal 3200 access budgets when both are present.
        results.append(
            (cases.chances[i], min(6400, left, right), len(cases.nodes.targets_at(i)))
        )
    return results


def test_engine_locates_circuit_loss_below_fixed_resolution():
    start = _pair({"D": 9, "P": 3}, single=False)
    start["units"] = {"resolution": 2, "precision": 0.125}
    document = model_document(_step(start, port_size=5))
    assert document["units"] == {"resolution": 2, "precision": 0.125}
    document["domains"] = {
        "net": {"nodes": "**", "forwarding": {"routing": "centralized_te"}}
    }
    document["demands"] = {"d": {"source": "P", "destination": "D", "rate": 2}}
    ports = document["physical"]["M"]["physical"]["dp"]["physical"]
    assert len(ports) == 2
    document["failures"] = {"cut": {"physical": f"M/dp/{next(iter(ports))}"}}
    document["questions"] = {
        "fit": {"type": "placement", "demands": "d", "failures": ["cut"]}
    }
    model = build_model(document)
    request = ask(model, "fit")
    (row,) = request.network.link_rows
    assert case_capacities(
        model, request.network, request.studies[0].cases.circuits[1]
    ) == {row: (Fraction(9, 2), Fraction(3, 2))}

    frontend = pytest.importorskip("ngraph.frontend")
    with pytest.raises(Refused) as refused:
        frontend.run(request, workers=1)
    (issue,) = refused.value.refusals
    assert issue.rule == "engine-refused"
    assert issue.message == (
        "failure 'cut' leaves 1.5 on 'dp' from 'P' (1 of 2 circuits of 3), "
        "below one unit of the quantum 2 (units.resolution); "
        "write resolution: 1 or finer, or use auto; "
        "at resolution 1 this capacity reads as 1"
    )
    assert tuple(place.key_path for place in issue.places) == (("failures", "cut"),)

    document["units"]["resolution"] = 1
    model = build_model(document)
    request = ask(model, "fit")
    (study,) = attach(model, request, frontend.run(request, workers=1)).studies
    assert [study.leaf_value("delivered", case) for case in range(2)] == [[2], [1]]


def test_ports_refuses_layouts_for_uninstalled_platforms():
    document = _pair(3200)
    document["components"]["SpareRouter"] = {}
    with pytest.raises(ValueError, match=r"ports_per_card.*'Ruter'.*'SpareRouter'"):
        _step(
            document, ports_per_card={"CoreRouter": 32, "SpareRouter": 32, "Ruter": 32}
        )


def test_one_layout_table_serves_models_without_some_platforms():
    document = _pair(3200)
    document["components"]["SpareRouter"] = {}
    layouts = {"CoreRouter": 32, "SpareRouter": 16}
    allowed = _step(document, ports_per_card=layouts, unused_names="allow")
    exact = _step(document, ports_per_card={"CoreRouter": 32})
    assert model_document(allowed) == model_document(exact)
    recipe = [{"ports": {"ports_per_card": layouts, "unused_names": "allow"}}]
    _, (entry,) = run(recipe, start=build_model(document), steps={"ports": ports})
    assert entry["unused_names"] == {"ports_per_card": ["SpareRouter"]}
    with pytest.raises(ValueError, match=r"ports_per_card.*\['Ruter'\]"):
        _step(document, ports_per_card={**layouts, "Ruter": 32}, unused_names="allow")
    with pytest.raises(ValueError, match="unused_names must be 'refuse' or 'allow'"):
        _step(document, unused_names="ignore")


@pytest.mark.parametrize(
    ("rate", "n", "cards"),
    [(64000, 80, 3), (3200, 4, 1), (1601, 3, 1), (400, 1, 1), (153, 1, 1)],
)
def test_one_carrier_per_port(rate, n, cards):
    model = _step(_pair(rate), ports_per_card={"CoreRouter": 32})
    city = _records(model, "port")
    assert len(city) == n
    assert all(port.startswith("M/dp/") for port in city)
    assert len(_records(model, "card")) == cards
    links = model.links
    (row,) = links.rows(["dp"])
    assert links.effective("capacity").value.value_at(row) == rate
    assert {
        model.physical.addresses[c.named]: c.count for c in links.circuit_carriers(row)
    } == dict.fromkeys(city, 1)
    ends = model.physical.effective("ends").value.decode(model.physical.rows(city))
    allocated = Counter(
        b.rsplit(":", 1)[-1] for a, b in ends if a == "M/D" and b.startswith("M/P/")
    )
    assert allocated == ({"1": 32, "2": 32, "3": 16} if rate == 64000 else {"1": n})


@pytest.mark.parametrize("single", [True, False])
def test_one_junction_port_or_cable_fails(single):
    layout = {"CoreRouter": 4} if single else {}
    model = _step(_stub(single=single), ports_per_card=layout)
    output = model_document(model)
    assert _outcomes(output, "port") == [(Fraction(1, 8), 5600, 0)] * 8
    assert _outcomes(output, "metro_cable") == [(1, 0, 0)]
    if not single:
        assert not _records(model, "card")
        assert (
            model.links.effective("capacity").value.decode(
                model.links.rows(
                    ["fabric-1-1", "fabric-1-2", "fabric-2-1", "fabric-2-2"]
                )
            )
            == [3200] * 4
        )


def test_a_junction_card_only_takes_its_ports_not_the_device():
    model = _step(_stub(), ports_per_card={"CoreRouter": 4})
    output = model_document(model)
    first, second, *_ = _records(model, "card")
    assert (
        _outcomes(output, "card", names=[first, second])
        == [(Fraction(1, 2), 3200, 0)] * 2
    )

    carriers = output["physical"]["M"]["physical"]["dp"]["physical"]
    for record in carriers.values():
        record["ends"][1] = "/M/P"
    assert _outcomes(output, "card", names=[first, second]) == [(1, 6400, 0)]


def test_full_stub_card_pool_includes_corridor_cards():
    output = model_document(_step(_stub(), ports_per_card={"CoreRouter": 4}))
    outcomes = _outcomes(output, "card")
    assert Counter(outcomes) == {
        (Fraction(1, 6), 3200, 0): 2,
        (Fraction(1, 6), 6400, 0): 4,
    }


def test_long_haul_cards_ports_and_segments():
    output = model_document(
        _step(_stub(corridor_rate=3200), ports_per_card={"CoreRouter": 4})
    )
    assert _outcomes(output, "card") == [(Fraction(1, 4), 3200, 0)] * 4
    assert _outcomes(output, "segment", by="length") == [
        (Fraction(1, 4), 3200, 0),
        (Fraction(3, 4), 3200, 0),
    ]
    assert _outcomes(output, "lh_port") == [(Fraction(1, 8), 5600, 0)] * 8
    assert _outcomes(output, "port") == [(Fraction(1, 8), 5600, 0)] * 8


@pytest.mark.parametrize(
    ("clos", "corridor_ports", "cards"), [(False, 6, 6), (True, 12, 2)]
)
def test_toy_ports_from_landed_pairwise_wiring(clos, corridor_ports, cards):
    start = yaml.safe_load(TOY)
    start["blueprints"] = {"toy_clos": TOY_CLOS}
    start["components"] = {"CoreRouter": {"capex": 1}}
    steps = dict(
        sites=sites,
        site_links=site_links,
        wiring=wiring,
        equipment=equipment,
        ports=ports,
    )
    equipped, _ = run(
        [
            {"sites": {"pops": 2, "dc_at": ["A", "B"]}},
            {"site_links": {"intra_metro": 1600, "dc_to_pop": 1600, KIND: 800}},
            {"wiring": {"pop": "toy_clos", "at": ["A", "B"]} if clos else {}},
            {"equipment": {"platforms": {"core": "CoreRouter"}}},
        ],
        steps=steps,
        start=build_model(start),
    )
    model = _step(equipped, ports_per_card={"CoreRouter": 32})
    assert len(_records(model, "port")) == 14
    assert len(_records(model, "lh_port")) == corridor_ports
    assert len(_records(model, "metro_cable")) == 7
    assert len(_records(model, "card")) == cards
    before = equipped.links
    for field in (
        "forwards",
        "capacity",
        "metric",
        "attrs.kind",
        "end_a",
        "end_b",
        "hardware",
    ):
        rows = range(len(before))
        assert before.address(rows) == model.links.address(rows)
        assert before.effective(field).value.decode(rows) == model.links.effective(
            field
        ).value.decode(rows)


def test_card_assignment_follows_wire_names_not_record_order():
    start = _pair()
    start["network"]["links"] = {
        "w": {**start["network"]["links"]["dp"], "count": 10, "capacity": 0},
        "w[2]": {"capacity": 1600},
        "w[10]": {"capacity": 1600},
    }
    links = start["network"]["links"]

    def assignments(doc):
        model = _step(doc, ports_per_card={"CoreRouter": 3})
        ends = model.physical.effective("ends").value
        return {
            name: {
                model.physical.addresses[c.named]: ends.value_at(c.named)[1]
                for c in model.links.circuit_carriers(i)
            }
            for i, name in enumerate(model.links.addresses)
            if model.links.circuit_carriers(i)
        }

    first = assignments(start)
    assert {
        name: Counter(end.rsplit(":", 1)[1] for end in assigned.values())
        for name, assigned in first.items()
    } == {"w[10]": {"1": 2}, "w[2]": {"1": 1, "2": 1}}
    start["network"]["links"] = dict(reversed(list(links.items())))
    assert assignments(start) == first


def test_resolved_rule_values_and_zero_wire():
    start = _pair()
    links = start["network"]["links"]
    links["zero"] = {**links["dp"], "capacity": 0}
    del links["dp"]["capacity"]
    del start["network"]["nodes"]["P"]["hardware"]
    start["rules"] = [
        {"links": "dp", "set": {"capacity": {"D": 1200, "P": 1601}, "via": "/M/dp"}},
        {"nodes": "P", "set": {"hardware": {"component": "CoreRouter"}}},
    ]
    model = _step(start, port_size=500, ports_per_card={"CoreRouter": 2})
    dp, zero = model.links.rows(["dp", "zero"])
    assert len(model.links.circuit_carriers(dp)) == 4
    assert model.links.circuit_carriers(zero) == ()
    assert model.links.effective("capacity").value.decode([dp, zero]) == [
        {"D": 1200, "P": 1601},
        0,
    ]
    assert len(_records(model, "card")) == 2
    assert "via" not in model_document(model)["network"]["links"]["zero"]


def test_circuits_are_written_on_their_wire_and_not_in_a_rule():
    start = _pair()
    document = model_document(_step(start))
    assert "rules" not in document
    wire = document["network"]["links"]["dp"]
    assert wire["via"] == {f"/M/dp/port:dp:D:P:{i}": 1 for i in (1, 2)}
    assert {k: v for k, v in wire.items() if k != "via"} == {
        k: v
        for k, v in model_document(build_model(start))["network"]["links"]["dp"].items()
        if k != "via"
    }


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"port_size": 0}, "port_size"),
        ({"port_size": True}, "port_size"),
        ({"ports_per_card": {"CoreRouter": 0}}, "ports_per_card"),
        ({"ports_per_card": {"CoreRouter": 3.5}}, "ports_per_card"),
    ],
)
def test_rejects_bad_port_layout_parameters(settings, message):
    with pytest.raises(ValueError, match=message):
        ports.function(build_model(_pair()), **settings)
    assert len(_records(_step(_pair()), "port")) == 2


def test_requires_a_carrier_and_does_not_partition_an_untagged_local_carrier():
    start = _pair()
    del start["network"]["links"]["dp"]["via"]
    message = (
        "link 'dp' has no route: write `via` with the cable or corridor it runs over"
    )
    with pytest.raises(ValueError) as error:
        _step(start)
    assert str(error.value) == message
    # The author wrote the link, not the wires that hold its capacity.
    wire = start["network"]["links"].pop("dp")
    start["network"]["links"]["dp"] = {"ends": wire["ends"], "links": {"w01": wire}}
    with pytest.raises(ValueError) as error:
        _step(start)
    assert str(error.value) == message
    start["network"]["links"]["dp"] = wire
    start["network"]["links"]["dp"]["via"] = "/M/dp"
    del start["physical"]["M"]["physical"]["dp"]["attrs.kind"]
    with pytest.raises(ValueError, match="must be a metro cable"):
        _step(start)
    start["physical"]["M"]["physical"]["dp"]["attrs.kind"] = "metro_cable"
    assert len(_records(_step(start), "port")) == 2


def test_refuses_to_change_untagged_wire_on_a_shared_carrier():
    start = _pair()
    start["network"]["links"]["other"] = _wire(("D", "P"), 12, "/M/dp", "other")
    with pytest.raises(ValueError, match="other.*without a port assignment"):
        _step(start)
    start["network"]["links"]["other"]["attrs.kind"] = "dc_to_pop"
    assert len(_records(_step(start), "port")) == 3


def test_isolated_zero_wire_has_no_ports_or_cards_and_keeps_its_carrier():
    start = _pair(0)
    assert model_document(_step(start)) == model_document(
        run([], start=build_model(start), steps={})[0]
    )


def test_an_existing_circuit_is_not_rewritten_as_a_port_budget():
    start = _pair()
    start["network"]["links"]["dp"]["via"] = {"/M/dp": 2}
    with pytest.raises(ValueError, match="require one bare carrier"):
        _step(start)
    start["network"]["links"]["dp"]["via"] = "/M/dp"
    assert len(_records(_step(start), "port")) == 2


def test_fixed_boxes_have_no_line_cards_by_default():
    model = _step(_stub(single=False))
    assert not _records(model, "card")
    assert len(_records(model, "port")) == 8


def _healthy_by_wire(start):
    model = start if isinstance(start, Model) else build_model(start)
    links = model.links
    rows = range(len(links))
    return dict(
        zip(
            (links.identity(row) for row in rows),
            zip(
                links.effective("capacity").value.decode(rows),
                links.effective("metric").value.decode(rows),
                strict=True,
            ),
            strict=True,
        )
    )


@pytest.mark.parametrize(
    ("capacity", "metric"),
    [(1600, 17), ({"D": 1600, "P": 900}, {"D": 17, "P": 19})],
    ids=["symmetric", "directional"],
)
def test_refuses_length_rule_that_reaches_a_rewritten_wire(capacity, metric):
    start = _pair()
    physical = start["physical"]["M"]["physical"]
    physical["dp"]["length"] = 12
    physical["other"] = {"ends": ["/M/D", "/M/P"], "length": 12}
    links = start["network"]["links"]
    del links["dp"]["capacity"]
    links["other"] = {"ends": ["D", "P"], "via": "/M/other"}
    links["local"] = {"ends": ["D", "P"]}
    start["rules"] = [
        {
            "links": "**",
            "match": {"via.length": {">": 5}},
            "set": {"capacity": capacity, "metric": metric},
        },
        {
            "links": "**",
            "match": {"via.length": {"exists": False}},
            "set": {"capacity": 800},
        },
    ]

    expected = {
        "dp (D, P)": (capacity, metric),
        "other (D, P)": (capacity, metric),
        "local (D, P)": (800, 1),
    }
    assert _healthy_by_wire(start) == expected
    original = deepcopy(start)
    model = build_model(start)
    before = model_document(model)
    with pytest.raises(
        ValueError,
        match=r"rules\[0\].*via.*'dp \(D, P\)'.*capacity and metric explicitly.*select",
    ):
        ports.function(model)
    assert start == original
    assert model_document(model) == before

    del start["rules"]
    for name in links:
        capacity, metric = expected[f"{name} (D, P)"]
        links[name].update(capacity=capacity, metric=metric)
    model = _step(start)
    assert _healthy_by_wire(model) == expected
    dp, local, other = model.links.rows(["dp", "local", "other"])
    assert [len(model.links.circuit_carriers(row)) for row in (dp, local, other)] == [
        2,
        0,
        0,
    ]


def test_refuses_carrier_rule_that_reaches_a_rewritten_wire_through_an_attribute():
    start = _pair()
    physical = start["physical"]["M"]["physical"]
    physical["dp"]["length"] = 12
    physical["other"] = {"ends": ["/M/D", "/M/P"], "length": 12}
    links = start["network"]["links"]
    del links["dp"]["capacity"]
    links["other"] = {"ends": ["D", "P"], "via": "/M/other"}
    links["local"] = {"ends": ["D", "P"]}
    start["rules"] = [
        {"links": "**", "match": {"via.length": {">": 5}}, "set": {"attrs.long": True}},
        {"links": "**", "match": {"attrs.long": True}, "set": {"capacity": 1600}},
        {
            "links": "**",
            "match": {"attrs.long": {"exists": False}},
            "set": {"capacity": 800},
        },
    ]
    assert _healthy_by_wire(start) == {
        "dp (D, P)": (1600, 1),
        "other (D, P)": (1600, 1),
        "local (D, P)": (800, 1),
    }
    with pytest.raises(ValueError, match=r"rules\[0\].*via.*'dp \(D, P\)'"):
        _step(start)


@pytest.mark.parametrize(
    ("platform", "limit", "cards", "params"),
    [
        ("CoreRouter", 512, 16, {"ports_per_card": {"CoreRouter": 32}}),
        ("LeafRouter", 64, 0, {}),
        ("CoreRouter", 64, 16, {"ports_per_card": {"CoreRouter": 4}}),
        ("Renamed", 64, 16, {"ports_per_card": {"Renamed": 4}}),
    ],
)
def test_platform_accepts_its_last_port_and_refuses_one_more_wire(
    platform, limit, cards, params
):
    # The second wire needs its own port even though both wires' rates
    # still fit the maximum bandwidth of the available ports together.
    start = _pair(800 * (limit - 1) + 1, single=False)
    start["components"][platform] = {
        "attrs": {"ports": 512, "slots": 16} if cards else {"ports": 64},
    }
    start["network"]["nodes"]["P"]["hardware"] = {"component": platform}
    model = _step(start, **params)
    assert len(_records(model, "port")) == limit
    assert len(_records(model, "card")) == cards
    links = start["network"]["links"]
    links["extra"] = {**links["dp"], "capacity": 1}

    with pytest.raises(
        ValueError, match=rf"device 'P'.*needs {limit + 1} ports.*{limit} available"
    ):
        _step(start, **params)


def test_ports_omits_cards_without_a_layout_even_for_core_router():
    start = _pair()
    start["components"]["CoreRouter"]["attrs.slots"] = 16
    model = _step(start)
    assert len(_records(model, "port")) == 2
    assert _records(model, "card") == []


@pytest.mark.parametrize("slots", [True, -1, 1.5, "16"])
def test_invalid_slots_are_located_on_the_platform(slots):
    start = _pair(0)
    start["components"]["CoreRouter"]["attrs.slots"] = slots
    with pytest.raises(ValueError, match=r"component 'CoreRouter'.*attrs\.slots"):
        _step(start, ports_per_card={"CoreRouter": 32})


@pytest.mark.parametrize("as_blueprint", [False, True], ids=["node", "blueprint"])
def test_scoped_via_requires_a_network_link_record_or_link_rule(as_blueprint):
    start = _pair()
    network = start["network"]
    block = {"nodes": network.pop("nodes"), "links": network.pop("links")}
    network["nodes"] = {"metro": block}
    if as_blueprint:
        start["blueprints"] = {"MetroSite": block}
        network["nodes"] = {"metro": {"blueprint": "MetroSite"}}

    assert len(build_model(start).links) == 1
    with pytest.raises(
        ValueError, match=r"wire 'metro/dp.*via.*network\.links.*top-level link rule"
    ):
        _step(start)

    del block["links"]["dp"]["via"]
    start["rules"] = [{"links": "metro/dp", "set": {"via": "/M/dp"}}]
    model = _step(start, ports_per_card={"CoreRouter": 32})
    assert len(_records(model, "port")) == 2
    assert len(_records(model, "card")) == 1


def test_cable_endpoint_must_not_be_finer_than_device_location():
    start = _pair()
    physical = start["physical"]["M"]["physical"]
    physical["P"] = {"physical": {"room": {}}}
    physical["dp"]["ends"] = ["/M/D", "/M/P/room"]

    assert len(build_model(start).links) == 1
    with pytest.raises(
        ValueError,
        match=r"device 'P'.*'M/P'.*carrier 'M/dp'.*'M/P/room'.*Locate the device at 'M/P/room'",
    ):
        _step(start)

    start["network"]["nodes"]["P"]["location"] = "/M/P/room"
    model = _step(start, ports_per_card={"CoreRouter": 32})
    assert len(_records(model, "port")) == 2
    assert _records(model, "card") == ["M/P/room/card:P:1"]


def test_clos_fabric_leaves_room_for_exactly_48_external_ports():
    start = _pair(48 * 800, single=False)
    library = yaml.safe_load(LIBRARY.read_text("utf-8"))
    start["blueprints"] = {CLOS: library["blueprints"][CLOS]}
    start["components"].update(library["components"])
    start["components"]["LeafRouter"] = {"attrs.ports": 64}
    start["network"]["nodes"]["P"]["blueprint"] = CLOS
    leaf = "P/leaf[1]"
    wire = start["network"]["links"]["dp"]
    wire["ends"][1] = leaf
    wire["hardware"] = {leaf: {"component": "800G-DR4", "count": 48}}
    start["rules"] = [{"nodes": leaf, "set": {"hardware": {"component": "LeafRouter"}}}]

    # Four spine links each use four leaf sockets. The recorded external
    # optics and generated ports refer to the same 48 sockets.
    assert len(_records(_step(start), "port")) == 48
    wire["capacity"] += 800
    wire["hardware"][leaf]["count"] += 1
    with pytest.raises(
        ValueError, match=r"device 'P/leaf\[1\]'.*needs 65 ports.*64 available"
    ):
        _step(start)


def test_two_installed_units_have_128_sockets():
    start = _pair(128 * 800, single=False)
    start["components"]["LeafRouter"] = {"attrs.ports": 64}
    start["rules"] = [
        {"nodes": "P", "set": {"hardware": {"component": "LeafRouter", "count": 2}}}
    ]

    assert len(_records(_step(start), "port")) == 128
    start["network"]["links"]["dp"]["capacity"] += 800
    with pytest.raises(ValueError, match=r"device 'P'.*needs 129 ports.*128 available"):
        _step(start)


@pytest.mark.parametrize(
    ("link_selector", "threshold"),
    [
        (["line", "control"], 5),
        ("$cables", 5),
        (["line", "control"], "$km"),
    ],
    ids=["literal", "selector-variable", "threshold-variable"],
)
def test_length_rule_stays_live_on_untouched_wires_in_the_next_step(
    link_selector, threshold
):
    start = _pair()
    physical = start["physical"]["M"]["physical"]
    physical["dp"]["length"] = 12
    for name in ("line", "control"):
        physical[name] = {"ends": ["/M/D", "/M/P"], "length": 12}
        start["network"]["links"][name] = {
            "ends": ["D", "P"],
            "capacity": 800,
            "via": f"/M/{name}",
        }
    start["vars"] = {
        "cables": ["line", "control"],
        "km": 5,
    }
    start["rules"] = [
        {
            "links": link_selector,
            "match": {"via.length": {">": threshold}},
            "set": {"metric": 17},
        }
    ]

    def shorten(model):
        document = model_document(model)
        document["physical"]["M"]["physical"]["line"]["length"] = 4
        return build_model(document)

    expected = {
        "control (D, P)": (800, 17),
        "dp (D, P)": (1600, 1),
        "line (D, P)": (800, 17),
    }
    immediate = _step(start)
    assert _healthy_by_wire(start) == _healthy_by_wire(immediate) == expected
    assert model_document(immediate)["rules"][:1] == start["rules"]
    output, _ = run(
        [{"ports": {}}, {"shorten": {}}],
        steps={
            "ports": ports,
            "shorten": Step(shorten, reads=("physical",), writes=("physical",)),
        },
        start=build_model(start),
    )
    assert _healthy_by_wire(output) == {**expected, "line (D, P)": (800, 1)}


def test_length_fallback_stays_live_when_an_untouched_wire_loses_its_carrier():
    start = _pair()
    physical = start["physical"]["M"]["physical"]
    physical["dp"]["length"] = 12
    for name in ("line", "control"):
        physical[name] = {"ends": ["/M/D", "/M/P"], "length": 12}
        start["network"]["links"][name] = {
            "ends": ["D", "P"],
            "capacity": 800,
            "via": f"/M/{name}",
        }
    start["network"]["links"]["bare"] = {"ends": ["D", "P"], "capacity": 800}
    start["vars"] = {"fallback": 3}
    start["rules"] = [
        {
            "links": ["line", "control"],
            "match": {"via.length": {">": 5}},
            "set": {"metric": 17},
        },
        {
            "links": ["line", "control", "bare"],
            "match": {"via.length": {"exists": False}},
            "set": {"metric": "$fallback"},
        },
    ]

    def unroute(model):
        document = model_document(model)
        del document["network"]["links"]["line"]["via"]
        document["vars"]["fallback"] = 7
        return build_model(document)

    expected = {
        "bare (D, P)": (800, 3),
        "control (D, P)": (800, 17),
        "dp (D, P)": (1600, 1),
        "line (D, P)": (800, 17),
    }
    assert _healthy_by_wire(start) == _healthy_by_wire(_step(start)) == expected
    output, _ = run(
        [{"ports": {}}, {"unroute": {}}],
        steps={
            "ports": ports,
            "unroute": Step(unroute, writes=("network.links", "vars")),
        },
        start=build_model(start),
    )
    assert _healthy_by_wire(output) == {
        **expected,
        "line (D, P)": (800, 7),
        "bare (D, P)": (800, 7),
    }


def test_default_optic_uses_the_declared_socket_width():
    start = _pair(63 * 800, single=False)
    start["components"].update(
        {
            "LeafRouter": {"attrs.ports": 64},
            "Short": {"attrs.ports": 1},
            "Wide": {"attrs.ports": 2},
        }
    )
    node = start["network"]["nodes"]["P"]
    node["hardware"] = {"component": "LeafRouter", "default_optic": "Wide"}
    start["network"]["nodes"]["S"] = {"location": "M/P"}
    fabric = {
        "ends": ["P", "S"],
        "capacity": 800,
        "attrs.kind": "fabric",
        "hardware": {"P": {"component": "Short"}},
    }
    start["network"]["links"]["fabric"] = fabric

    assert len(_records(_step(start), "port")) == 63
    del fabric["hardware"]
    with pytest.raises(ValueError, match=r"device 'P'.*needs 65 ports.*64 available"):
        _step(start)


def test_refuses_carrier_rule_with_named_match_inside_a_selector():
    start = _pair()
    start["vars"] = {"carried": {"via": "/M/dp"}}
    start["rules"] = [
        {"links": "dp", "set": {"metric": 17}},
        {
            "links": {"links": "dp", "match": "$carried"},
            "set": {"attrs": {"nested": {"flag": True}}},
        },
    ]
    assert _healthy_by_wire(start) == {"dp (D, P)": (1600, 17)}
    with pytest.raises(ValueError, match=r"rules\[1\].*via.*'dp \(D, P\)'"):
        _step(start)


def test_preserves_metric_inherited_from_an_untouched_carrier_rule():
    start = _pair()
    start["physical"]["M"]["physical"]["outer"] = {
        "ends": ["/M/D", "/M/P"],
        "length": 12,
    }
    links = start["network"]["links"]
    links["holder"] = {
        "ends": ["D", "P"],
        "via": "/M/outer",
        "links": {"dp": links.pop("dp")},
    }
    start["rules"] = [
        {"links": "holder", "match": {"via.length": {">": 5}}, "set": {"metric": 17}}
    ]
    model = _step(start)
    assert model_document(model)["rules"][:1] == start["rules"]
    assert _healthy_by_wire(model) == _healthy_by_wire(start)
    (row,) = model.links.rows(["holder/dp"])
    assert len(model.links.circuit_carriers(row)) == 2


def test_port_count_uses_written_decimal_rate_and_size():
    model = _step(_pair(0.9), port_size=0.3)
    # 9/10 / (3/10) is exactly three. Dividing the two binary floats
    # as exact rationals would instead need a fourth port.
    assert len(_records(model, "port")) == 3


def _late_optics_rule():
    start = _pair(31 * 800, single=False)
    start["components"] = {
        "LeafRouter": {"attrs.ports": 64},
        "Short": {"attrs.ports": 1},
    }
    start["network"]["nodes"]["P"]["hardware"] = {"component": "LeafRouter"}
    start["network"]["nodes"]["S"] = {"location": "M/P"}
    start["network"]["links"]["fabric"] = {
        "ends": ["S", "P"],
        "capacity": 33 * 800,
        "attrs.kind": "fabric",
    }
    start["physical"]["M"]["physical"]["dp"]["length"] = 12
    start["rules"] = [
        {
            "links": "**",
            "match": {"via.length": {"exists": False}},
            "set": {"hardware": {"P": {"component": "Short", "count": 33}}},
        }
    ]
    return start


def test_rewrite_cannot_activate_new_optics_on_a_full_leaf():
    start = _late_optics_rule()
    before = build_model(start)
    matches = select(before, {"links": "**", "match": start["rules"][0]["match"]})
    assert before.links.address(matches.rows) == ["fabric"]
    original = deepcopy(start)
    with pytest.raises(
        ValueError,
        match=r"rules\[0\].*via.*'dp \(D, P\)'.*capacity and metric explicitly.*select",
    ):
        _step(start)
    assert start == original

    start["rules"][0]["links"] = "fabric"
    model = _step(start)
    assert model_document(model)["rules"][:1] == start["rules"]
    (leaf,) = model.nodes.rows(["P"])
    fabric_optics = {
        model.links.addresses[use.link]: use.count
        for use in installed_equipment(model)
        if use.link is not None and use.node == leaf
    }
    assert fabric_optics == {"fabric": 33}
    assert len(_records(model, "port")) == 31


def _late_metric_rule():
    start = _pair()
    start["network"]["links"]["bare"] = {"ends": ["D", "P"], "capacity": 800}
    del start["network"]["links"]["dp"]["via"]
    start["physical"]["M"]["physical"]["dp"]["length"] = 12
    start["rules"] = [
        {"links": "dp", "set": {"via": "/M/dp"}},
        {
            "links": "**",
            "match": {"via.length": {"exists": False}},
            "set": {"metric": 17},
        },
    ]
    return start


@pytest.mark.parametrize(
    "stated", [False, True], ids=["value-changes", "value-conflicts"]
)
def test_late_metric_rule_reports_its_original_position(stated):
    start = _late_metric_rule()
    if stated:
        start["network"]["links"]["dp"]["metric"] = 1
    assert _healthy_by_wire(start) == {"bare (D, P)": (800, 17), "dp (D, P)": (1600, 1)}
    with pytest.raises(
        ValueError,
        match=r"rules\[1\].*via.*'dp \(D, P\)'.*capacity and metric explicitly.*select",
    ):
        _step(start)


def test_direct_refusal_does_not_change_the_caller_document():
    start = _late_metric_rule()
    original = deepcopy(start)
    model = build_model(start)
    before = model_document(model)
    with pytest.raises(ValueError):
        ports.function(model)
    assert start == original
    assert model_document(model) == before


def test_rule_that_assigns_nothing_can_still_select_a_rewritten_wire():
    start = _late_metric_rule()
    start["vars"] = {"missing-length": {"via.length": {"exists": False}}}
    start["rules"][1]["match"] = "$missing-length"
    start["rules"][1]["set"] = {}
    original = deepcopy(start)
    model = build_model(start)
    before = model_document(model)
    with pytest.raises(ValueError, match=r"rules\[1\].*via.*'dp \(D, P\)'"):
        ports.function(model)
    assert start == original
    assert model_document(model) == before
