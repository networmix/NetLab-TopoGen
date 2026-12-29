"""Verify platforms and per-end optic inventory through model recipes."""

from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from netlab_model import (
    Refused,
    build_model,
    installed_equipment,
    model_cost,
    model_document,
    view_digest,
)

from netlab_topogen import Step, builtin_steps, equipment, run, wiring
from tests.netlab_topogen.five_metros import BUILT_METROS, five_metro_sites
from tests.netlab_topogen.test_site_blueprints import CLOS, CUSTOM, DRAGONFLY, SINGLE

_COMPONENTS = {
    "Chassis": {"capex": 100, "power": 10, "power_max": 12},
    "Short": {"attrs.capacity": 800, "capex": 5, "power": 2, "power_max": 3},
    "Wide": {"attrs.capacity": 1600, "capex": 7, "power": 3, "power_max": 4},
}
_PLATFORMS = {"core": "Chassis"}
_OPTICS = {"core->core": "Short"}
_STEPS = {"wiring": wiring, "equipment": equipment}


def _wire(capacity, *, pop=SINGLE):
    sized = {
        "components": deepcopy(_COMPONENTS),
        "network": {
            "nodes": {name: {"attrs.role": "pop"} for name in ("A", "B")},
            "links": {
                "ab": {
                    "ends": ["A", "B"],
                    "capacity": capacity,
                    "attrs.kind": "inter_metro_corridor",
                }
            },
        },
        "blueprints": {
            "pair": {
                "nodes": {"r": {"count": 2, "attrs": {"edge": True, "role": "core"}}}
            }
        },
    }
    wired, _ = run([{"wiring": {"pop": pop}}], start=build_model(sized), steps=_STEPS)
    return model_document(wired)


def _equip(document, **params):
    return run([{"equipment": params}], start=build_model(document), steps=_STEPS)[0]


def _inventory(model):
    cost = model_cost(model)
    uses = [*cost.installed, *cost.apart]
    inventory = {
        (
            model.links.identity(use.link) if use.link is not None else None,
            model.nodes.addresses[use.node],
        ): (model.components.addresses[use.component], use.count)
        for use in uses
    }
    assert len(inventory) == len(uses)
    return inventory


def _set_device_roles(document, peer):
    del document["blueprints"][SINGLE]["nodes"]["core"]["attrs"]["role"]
    document["rules"] = [
        {"nodes": "/A/core", "set": {"attrs.role": "core"}},
        {"nodes": "/B/core", "set": {"attrs.role": peer}},
    ]


def test_exact_fit_uses_two_optics_at_each_end():
    actual = _equip(_wire(1600), platforms=_PLATFORMS, optics=_OPTICS)
    assert _inventory(actual) == {
        (None, "A/core"): ("Chassis", 1),
        (None, "B/core"): ("Chassis", 1),
        ("ab/w01 (A/core, B/core)", "A/core"): ("Short", 2),
        ("ab/w01 (A/core, B/core)", "B/core"): ("Short", 2),
    }


def test_one_above_exact_fit_uses_three_optics_at_each_end():
    actual = _equip(_wire(1601), optics=_OPTICS)
    assert _inventory(actual) == {
        ("ab/w01 (A/core, B/core)", "A/core"): ("Short", 3),
        ("ab/w01 (A/core, B/core)", "B/core"): ("Short", 3),
    }


def test_each_split_wire_uses_its_own_capacity():
    actual = _equip(_wire(1601, pop="pair"), optics=_OPTICS)
    assert _inventory(actual) == {
        ("ab/w01 (A/r[1], B/r[1])", "A/r[1]"): ("Short", 2),
        ("ab/w01 (A/r[1], B/r[1])", "B/r[1]"): ("Short", 2),
        ("ab/w02 (A/r[2], B/r[2])", "A/r[2]"): ("Short", 1),
        ("ab/w02 (A/r[2], B/r[2])", "B/r[2]"): ("Short", 1),
    }


def test_zero_wire_has_no_optics_and_its_positive_peer_has_one_at_each_end():
    document = _wire({"A": 0, "B": 1}, pop="pair")
    actual = _equip(document, platforms=_PLATFORMS, optics=_OPTICS)
    assert _inventory(actual) == {
        (None, "A/r[1]"): ("Chassis", 1),
        (None, "A/r[2]"): ("Chassis", 1),
        (None, "B/r[1]"): ("Chassis", 1),
        (None, "B/r[2]"): ("Chassis", 1),
        ("ab/w01 (A/r[1], B/r[1])", "A/r[1]"): ("Short", 1),
        ("ab/w01 (A/r[1], B/r[1])", "B/r[1]"): ("Short", 1),
    }
    cost = model_cost(actual)
    assert (cost.capex, cost.power, cost.power_max) == (410, 44, 54)
    wires = model_document(actual)["network"]["links"]["ab"]["links"]
    assert "hardware" not in wires["w02"]


@pytest.mark.parametrize("source", ["platform_default", "explicit_end"])
@pytest.mark.parametrize("optics", [None, _OPTICS])
def test_refuses_optics_that_would_equip_a_zero_wire(source, optics):
    document = _wire(1, pop="pair")
    if source == "platform_default":
        document["rules"] = [
            {
                "nodes": "/B/r[2]",
                "set": {"hardware": {"component": "Chassis", "default_optic": "Short"}},
            }
        ]
    else:
        wire = document["network"]["links"]["ab"]["links"]["w02"]
        wire["hardware"] = {"/B/r[2]": {"component": "Short"}}
    original = deepcopy(document)
    with pytest.raises(ValueError) as error:
        _equip(document, platforms=_PLATFORMS if optics else None, optics=optics)
    assert str(error.value) == (
        "wire 'ab/w02 (A/r[2], B/r[2])': zero capacity conflicts with "
        "optic hardware at 'B/r[2]'"
    )
    assert document == original


def test_zero_wire_refuses_default_activated_by_the_new_platform():
    document = _wire(1, pop="pair")
    document["rules"] = [
        {"nodes": "/B/r[1]", "set": {"hardware.component": "Chassis"}},
        {
            "nodes": "/B/r",
            "match": {"hardware.component": "Chassis"},
            "set": {"hardware.default_optic": "Short"},
        },
    ]
    assert _inventory(_equip(document, optics=_OPTICS)) == {
        (None, "B/r[1]"): ("Chassis", 1),
        ("ab/w01 (A/r[1], B/r[1])", "A/r[1]"): ("Short", 1),
        ("ab/w01 (A/r[1], B/r[1])", "B/r[1]"): ("Short", 1),
    }
    with pytest.raises(ValueError) as error:
        _equip(document, platforms=_PLATFORMS, optics=_OPTICS)
    assert str(error.value) == (
        "wire 'ab/w02 (A/r[2], B/r[2])': zero capacity conflicts with "
        "optic hardware at 'B/r[2]'"
    )


def test_zero_wire_ignores_default_without_an_installed_platform():
    document = _wire(1, pop="pair")
    document["rules"] = [
        {"nodes": "/B/r[2]", "set": {"hardware.default_optic": "Short"}}
    ]
    result = _equip(document, optics=_OPTICS)
    assert _inventory(result) == {
        ("ab/w01 (A/r[1], B/r[1])", "A/r[1]"): ("Short", 1),
        ("ab/w01 (A/r[1], B/r[1])", "B/r[1]"): ("Short", 1),
    }
    cost = model_cost(result)
    assert (cost.capex, cost.power, cost.power_max) == (0, 0, 0)


@pytest.mark.parametrize(
    ("rates", "expected"),
    [
        (
            (0, 800),
            {
                ("ab/w (A/r[2], B/r[1])", "A/r[2]"): ("Short", 1),
                ("ab/w (A/r[2], B/r[1])", "B/r[1]"): ("Short", 1),
            },
        ),
        (
            (800, 1601),
            {
                ("ab/w (A/r[1], B/r[1])", "A/r[1]"): ("Short", 1),
                ("ab/w (A/r[1], B/r[1])", "B/r[1]"): ("Short", 1),
                ("ab/w (A/r[2], B/r[1])", "A/r[2]"): ("Short", 3),
                ("ab/w (A/r[2], B/r[1])", "B/r[1]"): ("Short", 3),
            },
        ),
    ],
)
def test_concrete_wires_sharing_an_address_and_an_end_keep_their_own_optics(
    rates, expected
):
    document = _wire(12, pop="pair")
    document["network"]["links"]["ab"]["links"] = {
        "w": {"ends": ["/A/r", "/B/r[1]"], "attrs.kind": "inter_metro_corridor"}
    }
    document["rules"] = [
        {
            "links": "/ab/w",
            "match": {"ends": [f"/A/r[{i}]", "/B/r[1]"]},
            "set": {"capacity": capacity},
        }
        for i, capacity in enumerate(rates, 1)
    ]
    assert _inventory(_equip(document, optics=_OPTICS)) == expected


@pytest.mark.parametrize("ends", [("A", "B"), ("B", "A")])
def test_full_duplex_uses_the_larger_direction_and_the_local_roles_optic(ends):
    document = _wire({"A": 800, "B": 1601})
    wire = document["network"]["links"]["ab"]["links"]["w01"]
    wire["ends"] = [f"/{end}/core" for end in ends]
    _set_device_roles(document, "peer")
    document["rules"] += [
        {"components": "Wide", "set": {"attrs.capacity": 1600}},
        {
            "links": "/ab/w01",
            "set": {
                "attrs.kind": "inter_metro_corridor",
                "capacity": wire.pop("capacity"),
            },
        },
    ]
    del document["components"]["Wide"]["attrs"]
    wire.pop("attrs")
    del document["network"]["links"]["ab"]["attrs"]["kind"]
    document = model_document(run([], steps=_STEPS, start=build_model(document))[0])
    actual = _equip(
        document,
        platforms={"peer": "Chassis"},
        optics={"core->peer": "Short", "peer->core": "Wide"},
    )
    wire_id = "ab/w01 (A/core, B/core)"
    assert _inventory(actual) == {
        (None, "B/core"): ("Chassis", 1),
        (wire_id, "A/core"): ("Short", 3),
        (wire_id, "B/core"): ("Wide", 2),
    }
    equipped = model_document(actual)
    assert equipped["rules"] == document["rules"]
    assert equipped["network"]["links"]["ab"]["links"]["w01"].pop("hardware")
    assert equipped["network"]["nodes"]["B"].pop("nodes") == {
        "core": {"hardware": {"component": "Chassis", "count": 1}}
    }
    assert equipped == document


def test_equipment_writes_into_sites_and_wires_and_not_into_rules():
    document = _wire(3200, pop=CLOS)
    model = _equip(
        document,
        platforms={"leaf": "Chassis", "spine": "Chassis"},
        optics={"leaf->leaf": "Short"},
    )
    equipped = model_document(model)
    assert "rules" not in equipped
    chassis = {"hardware": {"component": "Chassis", "count": 1}}
    assert equipped["network"]["nodes"]["A"]["nodes"] == {
        "leaf": chassis,
        "spine": chassis,
    }
    wires = equipped["network"]["links"]["ab"]["links"]
    assert wires["w01"]["hardware"] == {
        f"/{site}/leaf[1]": {"component": "Short", "count": 1} for site in "AB"
    }
    again = model_document(
        _equip(
            equipped,
            platforms={"leaf": "Chassis", "spine": "Chassis"},
            optics={"leaf->leaf": "Short"},
        )
    )
    assert again == equipped


def test_one_device_and_one_wire_can_be_changed_after_the_step():
    document = _wire(1600, pop=CLOS)
    document["components"]["Large"] = {"capex": 1000, "power": 0, "power_max": 0}

    def edit(model):
        changed = model_document(model)
        network = changed["network"]
        network["nodes"]["A"]["nodes"]["leaf[3]"] = {"hardware": {"component": "Large"}}
        wire = network["links"]["ab"]["links"]["w02"]
        wire["hardware"] = {"component": "Wide", "count": 1}
        return build_model(changed)

    maps = {"platforms": {"leaf": "Chassis"}, "optics": {"leaf->leaf": "Short"}}
    model, _ = run(
        [{"equipment": maps}, {"edit": {}}],
        steps={**_STEPS, "edit": Step(edit, writes=("network",))},
        start=build_model(document),
    )
    inventory = _inventory(model)
    assert inventory[None, "A/leaf[3]"] == ("Large", 1)
    assert inventory[None, "A/leaf[4]"] == inventory[None, "B/leaf[3]"]
    assert inventory[None, "A/leaf[4]"] == ("Chassis", 1)
    second = "ab/w02 (A/leaf[2], B/leaf[2])"
    assert inventory[second, "A/leaf[2]"] == inventory[second, "B/leaf[2]"]
    assert inventory[second, "A/leaf[2]"] == ("Wide", 1)
    assert inventory["ab/w01 (A/leaf[1], B/leaf[1])", "A/leaf[1]"] == ("Short", 1)


def test_devices_of_one_family_with_different_roles_get_their_own_platforms():
    document = _wire(1600, pop="pair")
    document["components"]["Edge"] = {"capex": 1, "power": 1, "power_max": 1}
    del document["blueprints"]["pair"]["nodes"]["r"]["attrs"]["role"]
    document["rules"] = [
        {"nodes": ["/A/r[1]", "/B/r"], "set": {"attrs.role": "core"}},
        {"nodes": "/A/r[2]", "set": {"attrs.role": "edge"}},
    ]
    both = _equip(document, platforms={"core": "Chassis", "edge": "Edge"})
    assert _inventory(both) == {
        (None, "A/r[1]"): ("Chassis", 1),
        (None, "A/r[2]"): ("Edge", 1),
        (None, "B/r[1]"): ("Chassis", 1),
        (None, "B/r[2]"): ("Chassis", 1),
    }
    one = _equip(document, platforms={"core": "Chassis"})
    assert set(_inventory(one)) == {(None, n) for n in ("A/r[1]", "B/r[1]", "B/r[2]")}


def test_a_different_value_of_a_wire_or_device_is_refused_with_both_places():
    document = _wire(800)
    wire = document["network"]["links"]["ab"]["links"]["w01"]
    wire["hardware"] = {"component": "Wide", "count": 1}
    with pytest.raises(Refused, match="conflicting.*hardware") as refused:
        _equip(document, optics=_OPTICS)
    paths = [place.key_path for place in refused.value.refusals[0].places]
    assert ("network", "links", "ab", "links", "w01", "hardware") in paths
    assert len(paths) == 2
    document = _wire(800)
    document["network"]["nodes"]["A"]["nodes"] = {
        "core": {"hardware": {"component": "Wide"}}
    }
    with pytest.raises(Refused, match="conflicting.*hardware"):
        _equip(document, platforms=_PLATFORMS)


def test_a_component_read_from_vars_still_varies_in_the_equipped_model():
    document = _wire(1600)
    document["vars"] = {"price": 5}
    document["components"]["Short"]["capex"] = "$price"
    model = _equip(document, platforms=_PLATFORMS, optics=_OPTICS)
    assert model_cost(model).capex == 200 + 4 * 5
    assert model_cost(model.with_vars({"price": 50})).capex == 200 + 4 * 50


def test_count_is_not_rounded_through_a_float():
    document = _wire(2**53 + 1)
    document["components"]["Short"]["attrs"]["capacity"] = 1
    actual = _equip(document, optics=_OPTICS)
    assert _inventory(actual) == {
        ("ab/w01 (A/core, B/core)", "A/core"): ("Short", 9007199254740993),
        ("ab/w01 (A/core, B/core)", "B/core"): ("Short", 9007199254740993),
    }


@pytest.mark.parametrize(("size", "needed"), [(0.3, 10), (0.29999999999999993, 11)])
def test_optic_fit_uses_the_written_decimal_capacity(size, needed):
    document = _wire(3)
    document["components"]["Short"]["attrs"]["capacity"] = size
    actual = _equip(document, optics=_OPTICS)
    # 3 / (3/10) is exactly 10; any smaller optic needs another module.
    assert _inventory(actual) == {
        ("ab/w01 (A/core, B/core)", "A/core"): ("Short", needed),
        ("ab/w01 (A/core, B/core)", "B/core"): ("Short", needed),
    }


@pytest.mark.parametrize("by", ["wire", "default"])
def test_zero_wire_reads_optics_without_cost_facts(by):
    document = _wire(0)
    document["components"]["Chassis"] = {}
    document["components"]["Short"] = {"attrs.capacity": 800}
    if by == "wire":
        document["rules"] = [
            {
                "links": "ab/w01",
                "set": {"hardware": {"/A/core": {"component": "Short"}}},
            },
        ]
    else:
        document["rules"] = [
            {
                "nodes": "A/core",
                "set": {"hardware": {"component": "Chassis", "default_optic": "Short"}},
            },
        ]
    with pytest.raises(
        ValueError, match=r"zero capacity conflicts with optic hardware at 'A/core'"
    ):
        _equip(document)


def test_unassigned_devices_and_non_site_links_are_unchanged():
    document = _wire(1600)
    document["network"]["nodes"]["service"] = {}
    links = document["network"]["links"]
    links["other"] = {"ends": ["/A/core", "/service"], "capacity": 1601}
    assert model_document(_equip(document)) == document
    assert _inventory(_equip(document, platforms=_PLATFORMS, optics=_OPTICS)) == {
        (None, "A/core"): ("Chassis", 1),
        (None, "B/core"): ("Chassis", 1),
        ("ab/w01 (A/core, B/core)", "A/core"): ("Short", 2),
        ("ab/w01 (A/core, B/core)", "B/core"): ("Short", 2),
    }


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"platforms": {**_PLATFORMS, "cor": "Chassis"}}, r"platforms.*'cor'"),
        ({"optics": {**_OPTICS, "core->cor": "Short"}}, r"optics.*'core->cor'"),
        (
            {"optics": {"core->peer": "Short", "peer->core": "Short", **_OPTICS}},
            r"optics.*'core->core'",
        ),
    ],
)
def test_equipment_refuses_unused_assignment_names(params, message):
    document = _wire(1600)
    if "core->peer" in params.get("optics", {}):
        _set_device_roles(document, "peer")
    with pytest.raises(ValueError, match=message):
        _equip(document, **params)


def _fabric(model):
    """Count the fabric optics by role, component and number at one end."""
    kinds = model.links.effective("attrs.kind").value
    roles = model.nodes.effective("attrs.role").value
    names = model.components.addresses
    return Counter(
        (roles.value_at(use.node), names[use.component], use.count)
        for use in installed_equipment(model)
        if use.link is not None and kinds.value_at(use.link) == "fabric"
    )


_ONE_TABLE = {
    "platforms": {"core": "Chassis", "leaf": "Chassis", "spine": "Chassis"},
    "optics": {"core->core": "Short", "leaf->leaf": "Short"},
    "fabric_optics": {
        "leaf->leaf": "Wide",
        "leaf->spine": "Wide",
        "spine->leaf": "Short",
    },
}


@pytest.mark.parametrize(
    ("design", "devices", "fabric"),
    [
        (SINGLE, 2, {}),
        (CLOS, 40, {("leaf", "Wide", 2): 128, ("spine", "Short", 4): 128}),
        # Two sites with 21 + 21 links of 800, so one Wide at each of 168 ends.
        (DRAGONFLY, 42, {("leaf", "Wide", 1): 168}),
        # Two sites with 24 links of 3200 and 16 of 800.
        (CUSTOM, 32, {("leaf", "Wide", 2): 96, ("leaf", "Wide", 1): 64}),
    ],
)
def test_one_table_equips_every_site_design(design, devices, fabric):
    document = _wire(3200, pop=design)
    model = _equip(document, **_ONE_TABLE, unused_names="allow")
    platforms = [use for use in installed_equipment(model) if use.link is None]
    assert len(platforms) == devices
    assert _fabric(model) == fabric
    with pytest.raises(ValueError, match="for roles|for role pairs"):
        _equip(document, **_ONE_TABLE)
    with pytest.raises(ValueError, match="for roles|for role pairs"):
        _equip(document, **_ONE_TABLE, unused_names="refuse")


def test_unused_entries_leave_the_model_as_without_them():
    document = _wire(1600)
    extra = {
        "platforms": {**_PLATFORMS, "leaf": "Chassis"},
        "optics": {**_OPTICS, "leaf->core": "Wide"},
        "fabric_optics": {"leaf->spine": "Wide"},
    }
    allowed = _equip(document, **extra, unused_names="allow")
    exact = _equip(document, platforms=_PLATFORMS, optics=_OPTICS)
    assert model_document(allowed) == model_document(exact)
    extra["platforms"]["leaf"] = "Nothing"
    with pytest.raises(ValueError, match=r"unknown components: \['Nothing'\]"):
        _equip(document, **extra, unused_names="allow")


def test_the_record_names_the_entries_that_match_nothing():
    document = _wire(1600)

    def record(**params):
        recipe = [{"equipment": params}]
        _, (entry,) = run(recipe, start=build_model(document), steps=_STEPS)
        return entry.get("unused_names")

    table = {
        "platforms": {"cor": "Chassis", "spine": "Chassis"},
        "optics": {**_OPTICS, "leaf->core": "Wide"},
        "fabric_optics": {"spine->leaf": "Wide", "leaf->spine": "Wide"},
    }
    assert record(**table, unused_names="allow") == {
        "platforms": ["cor", "spine"],
        "optics": ["leaf->core"],
        "fabric_optics": ["leaf->spine", "spine->leaf"],
    }
    assert record(platforms={**_PLATFORMS, "cor": "Chassis"}, unused_names="allow") == {
        "platforms": ["cor"]
    }
    exact = {"platforms": _PLATFORMS, "optics": _OPTICS}
    assert record(**exact, unused_names="allow") is None
    assert record(**exact) is None


@pytest.mark.parametrize("unused_names", ["ignore", True, None])
def test_unused_names_has_two_values(unused_names):
    with pytest.raises(ValueError, match="unused_names must be 'refuse' or 'allow'"):
        _equip(_wire(1600), platforms=_PLATFORMS, unused_names=unused_names)


def test_a_wire_without_a_named_optic_is_refused_when_unused_is_allowed():
    with pytest.raises(ValueError, match="no optic mapping for 'leaf->leaf'"):
        _equip(_wire(3200, pop=CLOS), optics=_OPTICS, unused_names="allow")


def test_an_optic_of_another_capacity_changes_the_number_of_optics():
    document = _wire(3200, pop=CLOS)
    kept = {("leaf", "800G-DR4", 4): 128, ("spine", "1600G-2xDR4", 2): 128}
    assert _fabric(build_model(document)) == kept
    document["components"]["Slow"] = {"attrs": {"capacity": 100, "ports": 1}}
    slow = _equip(document, fabric_optics={"leaf->spine": "Slow"})
    # 32 optics of 100 carry the 3200 of a link. The spine keeps its own.
    assert _fabric(slow) == {
        ("leaf", "Slow", 32): 128,
        ("spine", "1600G-2xDR4", 2): 128,
    }
    # A leaf has 4 fabric links: 128 sockets instead of 16.
    document["components"]["Chassis"]["attrs"] = {"ports": 127}
    _equip(document, platforms={"leaf": "Chassis"})
    with pytest.raises(ValueError, match=r"leaf\[1\]' needs 128 ports.*127 available"):
        _equip(
            document,
            platforms={"leaf": "Chassis"},
            fabric_optics={"leaf->spine": "Slow"},
        )


def _fabric_link(roles, **link):
    return {
        "components": deepcopy(_COMPONENTS),
        "network": {
            "nodes": {name: {"attrs": {"role": role}} for name, role in roles.items()},
            "links": {"f": {"capacity": 1600, "attrs": {"kind": "fabric"}, **link}},
        },
    }


@pytest.mark.parametrize(
    "ends", [["L", "S"], ["S", "L"], ["/L", "/S"], [{"nodes": "L"}, "S"]]
)
def test_one_end_changes_where_a_design_states_one_optic_for_both(ends):
    document = _fabric_link(
        {"L": "leaf", "S": "spine"},
        ends=ends,
        hardware={"component": "Short", "count": 2},
    )
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Wide", 1): 1, ("spine", "Short", 2): 1}


@pytest.mark.parametrize(
    ("link", "values"),
    [
        ({"hardware": "$optic"}, {"optic": {"component": "Short", "count": 2}}),
        (
            {"hardware": "$optics"},
            {"optics": {e: {"component": "Short", "count": 2} for e in "LS"}},
        ),
        ({"hardware": {"component": "$part", "count": 2}}, {"part": "Short"}),
        ({"ends": "$ends"}, {"ends": ["S", "L"]}),
        ({"ends": ["$first", "S"]}, {"first": "L"}),
        ({"ends": ["$first", "S"]}, {"first": {"nodes": "/L"}}),
        (
            {"ends": "$ends", "hardware": "$optics"},
            {
                "ends": ["L", "S"],
                "optics": {e: {"component": "Short", "count": 2} for e in "LS"},
            },
        ),
    ],
    ids=["hardware", "by-end", "component", "ends", "end", "end-form", "both"],
)
def test_a_design_can_state_its_link_through_vars(link, values):
    link = {"ends": ["L", "S"], "hardware": {"component": "Short", "count": 2}, **link}
    document = {**_fabric_link({"L": "leaf", "S": "spine"}, **link), "vars": values}
    assert _fabric(build_model(document)) == {
        ("leaf", "Short", 2): 1,
        ("spine", "Short", 2): 1,
    }
    one = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(one) == {("leaf", "Wide", 1): 1, ("spine", "Short", 2): 1}
    both = _equip(
        document, fabric_optics={"leaf->spine": "Wide", "spine->leaf": "Wide"}
    )
    assert _fabric(both) == {("leaf", "Wide", 1): 1, ("spine", "Wide", 1): 1}


def test_an_address_with_a_named_step_can_keep_one_optic():
    document = _fabric_link({"S": "spine"}, ends=["$rack/L", "S"])
    document["vars"] = {"rack": "east"}
    nodes = {"L": {"attrs.role": "leaf"}}
    document["network"]["nodes"]["east"] = {"nodes": nodes}
    document["network"]["links"]["f"]["hardware"] = {"component": "Short", "count": 2}
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Wide", 1): 1, ("spine", "Short", 2): 1}


def test_an_optic_shared_through_vars_changes_only_on_the_fabric_link():
    document = _fabric_link(
        {"L": "leaf", "S": "spine"}, ends=["L", "S"], hardware="$optic"
    )
    document["vars"] = {"optic": {"component": "Short", "count": 2}}
    other = {"ends": ["L", "S"], "capacity": 1600, "hardware": "$optic"}
    document["network"]["links"]["g"] = other
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    after = model_document(model)
    assert after["vars"] == document["vars"]
    assert after["network"]["links"]["g"] == other


def test_a_fabric_link_without_optics_gets_those_of_the_table():
    document = _fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"])
    assert _fabric(_equip(document, fabric_optics={"leaf->spine": "Short"})) == {
        ("leaf", "Short", 2): 1
    }


def test_a_wire_without_optics_gets_them_at_its_two_ends():
    """A rule for links with one optic for both ends must not select it now."""
    document = _fabric_link({"A": "leaf", "B": "spine"}, ends=["A", "B"])
    document["network"]["nodes"]["C"] = {}
    document["network"]["links"]["g"] = {
        "ends": ["A", "C"],
        "capacity": 800,
        "hardware": {"component": "Short", "count": 1},
    }
    document["rules"] = [
        {
            "links": "**",
            "match": {"hardware.component": "Short"},
            "set": {"metric": 42},
        }
    ]
    both = {"leaf->spine": "Short", "spine->leaf": "Short"}
    model = _equip(document, fabric_optics=both)
    for equipped in (model, _equip(model_document(model), fabric_optics=both)):
        links = equipped.links
        metrics = links.effective("metric").value.decode(range(len(links)))
        assert dict(zip(links.addresses, metrics, strict=True)) == {"f": 1, "g": 42}
    late = {
        "links": "f",
        "set": {"hardware": {"A": {"component": "Short", "count": 2}}},
    }
    run([{"add": {"rules": [late]}}], steps=builtin_steps(), start=model)


def test_optics_that_a_design_does_not_state_stay_with_the_links_of_its_copies():
    document = _fabric_link({"A": "leaf", "B": "spine"}, ends=["A", "B"])
    document["blueprints"] = {"pod": document["network"]}
    document["network"] = {"nodes": {name: {"blueprint": "pod"} for name in "XY"}}
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    equipped = model_document(model)
    assert equipped["blueprints"] == document["blueprints"]
    assert [rule["links"] for rule in equipped["rules"]] == ["/X/f", "/Y/f"]


@pytest.mark.parametrize("place", ["device", "wire", "table"])
def test_a_record_read_from_a_variable_stays_one(place):
    document = _fabric_link({"A": "leaf", "B": "spine"}, ends=["A", "B"])
    network = document["network"]
    owner, key = {
        "device": (network["nodes"], "A"),
        "wire": (network["links"], "f"),
        "table": (network["nodes"]["A"], "nodes"),
    }[place]
    if place == "table":
        network["nodes"]["A"]["nodes"] = {"in": {"attrs.role": "leaf"}}
        network["links"]["f"]["ends"] = ["A/in", "B"]
    document["vars"] = {"record": owner[key]}
    owner[key] = "$record"
    model = _equip(
        document, platforms={"leaf": "Chassis"}, fabric_optics={"leaf->spine": "Wide"}
    )
    equipped = model_document(model)
    assert equipped["vars"] == document["vars"]
    leaf = "A/in" if place == "table" else "A"
    assert _inventory(model) == {
        (None, leaf): ("Chassis", 1),
        (f"f ({leaf}, B)", leaf): ("Wide", 1),
    }


@pytest.mark.parametrize("place", ["device", "rule", "design"])
def test_a_platform_read_from_a_variable_is_still_held_to_that_of_the_role(place):
    hardware = {"component": "$box", "count": 1}
    device = {"attrs.role": "core"}
    document = {
        "components": {
            name: {"capex": 1, "power": 1, "power_max": 1} for name in ("Chassis", "Q")
        },
        "vars": {"box": "Chassis"},
        "network": {"nodes": {"A": device}},
    }
    if place == "rule":
        document["rules"] = [{"nodes": "A", "set": {"hardware": hardware}}]
    else:
        device["hardware"] = hardware
    if place == "design":
        document["blueprints"] = {"pod": {"nodes": {"r": device}}}
        document["network"]["nodes"]["A"] = {"blueprint": "pod"}
    model = _equip(document, platforms=_PLATFORMS)
    assert [use for use, _ in _inventory(model).values()] == ["Chassis"]
    with pytest.raises(Refused, match="conflicting"):
        model.with_vars({"box": "Q"})


def test_a_device_that_a_variable_adds_later_gets_the_platform_of_its_family():
    document = {
        "components": {"Chassis": {"capex": 1, "power": 1, "power_max": 1}},
        "vars": {"n": 2},
        "network": {"nodes": {"A": {"count": "$n", "attrs.role": "core"}}},
    }
    model = _equip(document, platforms=_PLATFORMS).with_vars({"n": 3})
    assert _inventory(model) == {(None, f"A[{i}]"): ("Chassis", 1) for i in range(1, 4)}


def test_zero_fabric_link_keeps_the_optics_of_the_design():
    document = _fabric_link(
        {"L": "leaf", "S": "spine"},
        ends=["L", "S"],
        capacity=0,
        hardware={"component": "Short", "count": 2},
    )
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Short", 2): 1, ("spine", "Short", 2): 1}


def test_optics_stated_once_for_different_needs_are_refused():
    # Members of one family have different roles, and share one statement.
    document = _fabric_link({}, ends=["r", "S"])
    document["network"]["nodes"] = {
        "r": {"count": 2},
        "S": {"attrs": {"role": "spine"}},
    }
    document["rules"] = [
        {"nodes": "/r[1]", "set": {"attrs.role": "leaf"}},
        {"nodes": "/r[2]", "set": {"attrs.role": "border"}},
    ]
    link = document["network"]["links"]["f"]
    link["hardware"] = {"r": {"component": "Short", "count": 2}}
    both = {"leaf->spine": "Wide", "border->spine": "Wide"}
    assert sum(_fabric(_equip(document, fabric_optics=both)).values()) == 2
    for optics in ({"leaf->spine": "Wide"}, {**both, "border->spine": "Short"}):
        with pytest.raises(ValueError, match="states these optics once for several"):
            _equip(document, fabric_optics=optics)


def test_optics_from_a_rule_are_not_replaced():
    document = _fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"])
    document["rules"] = [{"links": "/f", "set": {"hardware": {"component": "Short"}}}]
    with pytest.raises(ValueError, match="only optics that the link itself states"):
        _equip(document, fabric_optics={"leaf->spine": "Wide"})


def _in_site(document):
    """The same network inside a site `X`."""
    return {**document, "network": {"nodes": {"X": document["network"]}}}


_SPELLINGS = [
    ends[::step]
    for ends in (["L", "S"], ["/L", "/S"], ["L", "/S"], ["/L", "S"])
    for step in (1, -1)
]


@pytest.mark.parametrize("ends", _SPELLINGS, ids="-".join)
@pytest.mark.parametrize("stated", [None, "ends", "both"])
@pytest.mark.parametrize("site", ["", "/X"])
@pytest.mark.parametrize(
    ("kind", "option"), [("fabric", "fabric_optics"), ("intra_metro", "optics")]
)
@pytest.mark.parametrize("other", ["Short", "Wide"])
def test_a_second_equal_step_changes_nothing(ends, stated, site, kind, option, other):
    short = {"component": "Short", "count": 2}
    document = _fabric_link(
        {"L": "leaf", "S": "spine"},
        ends=[site + end if end.startswith("/") else end for end in ends],
        attrs={"kind": kind},
    )
    if stated:
        apart = {f"{site}/L": short, f"{site}/S": short}
        document["network"]["links"]["f"]["hardware"] = (
            short if stated == "both" else apart
        )
    if site:
        document = _in_site(document)
    params = {
        "platforms": {"leaf": "Chassis"},
        option: {"leaf->spine": "Short", "spine->leaf": other},
    }
    # `optics` adds to what a wire states, and does not replace it.
    if option == "optics" and (stated == "both" or (stated and other == "Wide")):
        with pytest.raises(Refused, match="conflicting"):
            _equip(document, **params)
        return
    once = _equip(document, **params)
    again = _equip(model_document(once), **params)
    assert model_document(again) == model_document(once)
    assert view_digest(again) == view_digest(once)
    count = {"Short": 2, "Wide": 1}[other]
    inventory = _inventory(once)
    assert {end: use for (link, end), use in inventory.items() if link} == {
        f"{site}/L"[1:] if site else "L": ("Short", 2),
        f"{site}/S"[1:] if site else "S": (other, count),
    }


@pytest.mark.parametrize("ends", _SPELLINGS, ids="-".join)
@pytest.mark.parametrize("site", ["", "/X"])
def test_fabric_optics_replace_those_of_an_earlier_step(ends, site):
    document = _fabric_link(
        {"L": "leaf", "S": "spine"},
        ends=[site + end if end.startswith("/") else end for end in ends],
        hardware={
            f"{site}/{end}": {"component": "Short", "count": 2} for end in ("L", "S")
        },
    )
    if site:
        document = _in_site(document)
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Wide", 1): 1, ("spine", "Short", 2): 1}


_SPARE = {"component": "Manual", "count": "$spare"}


@pytest.mark.parametrize(
    "hardware",
    [
        {"/L": {"component": "Short", "count": 2}, "/S": _SPARE},
        {"$leaf": {"component": "Short", "count": 2}, "S": "$optic"},
        _SPARE,
        "$optic",
    ],
    ids=["by-end", "names", "both", "variable"],
)
def test_the_end_that_the_step_does_not_name_stays_as_it_is_written(hardware):
    document = _fabric_link(
        {"L": "leaf", "S": "spine"}, ends=["L", "S"], hardware=hardware
    )
    document["components"]["Manual"] = document["components"]["Short"]
    optic = {"component": "Manual", "count": 3}
    document["vars"] = {"leaf": "L", "spare": 3, "optic": optic}
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    more = {"spare": 5, "optic": {**optic, "count": 5}}
    for count, equipped in ((3, model), (5, model.with_vars(more))):
        assert _fabric(equipped) == {
            ("leaf", "Wide", 1): 1,
            ("spine", "Manual", count): 1,
        }


def test_an_end_is_the_one_that_the_model_reads_under_its_name():
    """`X/L` in the site `X` is the device `X/X/L`, although the root has an `X/L`."""
    short, manual = ({"component": "Short", "count": count} for count in (2, 3))
    document = _fabric_link(
        {"L": "leaf"}, ends=["L", "X/L"], hardware={"/X/L": short, "/X/X/L": manual}
    )
    inner = {"nodes": {"L": {"attrs": {"role": "spine"}}}}
    document["network"]["nodes"]["X"] = inner
    model = _equip(_in_site(document), fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Wide", 1): 1, ("spine", "Short", 3): 1}


def test_fabric_optics_find_the_ends_of_a_link_inside_a_link():
    short, manual = ({"component": "Short", "count": count} for count in (2, 3))
    document = _fabric_link(
        {"L": "leaf", "S": "spine"},
        ends=["L", "S"],
        hardware={"/X/L": short, "/X/S": manual},
    )
    links = document["network"]["links"]
    document["network"]["links"] = {"bundle": {"ends": ["L", "S"], "links": links}}
    model = _equip(_in_site(document), fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Wide", 1): 1, ("spine", "Short", 3): 1}


def test_one_name_for_both_ends_takes_one_optic():
    short, wide = ({"component": name, "count": 2} for name in ("Short", "Wide"))
    document = _fabric_link({}, ends=["r", "r"], capacity=3200, hardware=short)
    document["network"]["nodes"] = {"r": {"count": 3, "attrs.role": "leaf"}}
    model = _equip(document, fabric_optics={"leaf->leaf": "Wide"})
    assert model_document(model)["network"]["links"]["f"]["hardware"] == wide


def test_a_key_with_the_number_of_a_copy_keeps_its_name():
    short = {"component": "Short", "count": 2}
    document = _fabric_link(
        {"L": "leaf"},
        expand={"vars": [{"k": [1, 2]}]},
        ends=["$site/S[$k]", "L"],
        hardware={"$site/S[$k]": short, "L": short},
    )
    document["vars"] = {"site": "X"}
    spines = {"nodes": {"S": {"count": 2, "attrs.role": "spine"}}}
    document["network"]["nodes"]["X"] = spines
    model = _equip(document, fabric_optics={"spine->leaf": "Wide"})
    assert _fabric(model) == {("spine", "Wide", 1): 2, ("leaf", "Short", 2): 2}
    (hardware,) = (
        link["hardware"] for link in model_document(model)["network"]["links"].values()
    )
    assert list(hardware) == ["$site/S[$k]", "L"]


@pytest.mark.parametrize("name", ["{}", "X/{}", "/X/{}"])
def test_a_rule_can_state_the_optics_of_the_map_under_any_name(name):
    short = {"component": "Short", "count": 2}
    document = _in_site(_fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"]))
    hardware = {name.format(end): short for end in ("L", "S")}
    document["rules"] = [{"links": "/X/f", "set": {"hardware": hardware}}]
    both = {"leaf->spine": "Short", "spine->leaf": "Short"}
    before = model_document(build_model(document))
    assert model_document(_equip(document, fabric_optics=both)) == before


def test_a_rule_that_equips_one_link_does_not_stand_for_another():
    """`*/r` in the site `X` is `X/T/r`, so the rule gives `f` nothing."""
    short = {"component": "Short", "count": 2}
    document = _fabric_link({"r": "leaf", "t": "spine"}, ends=["r", "t"])
    network = document["network"]
    network["nodes"]["T"] = {"nodes": {"r": {"attrs.role": "leaf"}}}
    network["links"]["g"] = {**network["links"]["f"], "ends": ["T/r", "t"]}
    document["rules"] = [{"links": "/X/*", "set": {"hardware": {"*/r": short}}}]
    document = _in_site(document)
    assert _fabric(build_model(document)) == {("leaf", "Short", 2): 1}
    with pytest.raises(ValueError, match="'X/f'.*only optics that the link itself"):
        _equip(document, fabric_optics={"leaf->spine": "Short"})


def test_an_end_that_has_the_optics_of_the_map_stays_as_it_is_written():
    document = _fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"])
    document["vars"] = {"part": "Short"}
    document["network"]["links"]["f"]["hardware"] = {
        "L": {"component": "$part", "count": 2},
        "S": {"component": "Wide", "count": 1},
    }
    both = {"leaf->spine": "Short", "spine->leaf": "Short"}
    after = model_document(_equip(document, fabric_optics=both))
    assert after["network"]["links"]["f"]["hardware"] == {
        "L": {"component": "$part", "count": 2},
        "S": {"component": "Short", "count": 2},
    }


@pytest.mark.parametrize("table", [False, True])
def test_a_second_equal_step_keeps_the_rules_of_platforms(table):
    document = _fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"])
    if table:
        document["vars"] = {"devices": document["network"]["nodes"]}
        document["network"]["nodes"] = "$devices"
    own = [
        {"nodes": "/L", "set": {"hardware.component": "Chassis"}},
        {"nodes": "/L", "set": {"hardware.count": 1}},
    ]
    params = {"platforms": {"leaf": "Chassis", "spine": "Chassis"}}
    once = model_document(_equip(document, **params))
    once["rules"] = [own[0], *once.get("rules", []), own[1]]
    assert model_document(_equip(once, **params)) == model_document(build_model(once))


def test_platforms_accept_a_rule_that_selects_devices_by_a_condition():
    document = _fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"])
    spine = {"nodes": "/S", "match": {"attrs.role": "spine"}}
    chassis = {"component": "Chassis", "count": 1}
    document["rules"] = [{"nodes": ["/L", spine], "set": {"hardware": chassis}}]
    params = {"platforms": {"leaf": "Chassis", "spine": "Chassis"}}
    once = _equip(document, **params)
    assert _inventory(once) == {(None, end): ("Chassis", 1) for end in "LS"}
    again = _equip(model_document(once), **params)
    assert model_document(again) == model_document(once)


_SPINE = {"nodes": "S", "match": {"attrs.role": "spine"}}


@pytest.mark.parametrize("ends", [["L", _SPINE], [_SPINE, "L"], ["L", ["S"]]])
def test_only_the_end_that_changes_needs_a_name(ends):
    document = _fabric_link(
        {"L": "leaf", "S": "spine"},
        ends=ends,
        hardware={"L": {"component": "Short", "count": 2}},
    )
    model = _equip(document, fabric_optics={"leaf->spine": "Wide"})
    assert _fabric(model) == {("leaf", "Wide", 1): 1}


def test_one_optic_for_both_ends_is_replaced_by_one_without_their_names():
    short = {"component": "Short", "count": 2}
    document = _fabric_link(
        {"L": "leaf", "S": "spine"}, ends=["L", _SPINE], hardware=short
    )
    both = {"leaf->spine": "Wide", "spine->leaf": "Wide"}
    model = _equip(document, fabric_optics=both)
    wide = {"component": "Wide", "count": 1}
    assert model_document(model)["network"]["links"]["f"]["hardware"] == wide
    with pytest.raises(ValueError, match="only optics that the link itself states"):
        _equip(document, fabric_optics={"leaf->spine": "Wide"})


@pytest.mark.parametrize("site", [False, True])
def test_a_default_optic_that_fits_stays_the_default(site):
    document = _fabric_link({"L": "leaf", "S": "spine"}, ends=["L", "S"], capacity=800)
    document["vars"] = {"part": "Short"}
    platform = {"component": "Chassis", "default_optic": "$part"}
    document["network"]["nodes"]["L"]["hardware"] = platform
    if site:
        document = _in_site(document)
    both = {"leaf->spine": "Short", "spine->leaf": "Short"}
    model = _equip(document, fabric_optics=both)
    assert _fabric(model) == {("leaf", "Short", 1): 1, ("spine", "Short", 1): 1}
    later = model.with_vars({"part": "Wide"})
    assert _fabric(later) == {("leaf", "Wide", 1): 1, ("spine", "Short", 1): 1}


@pytest.mark.parametrize(
    ("optics", "message"),
    [
        ({"core->core": "Wide"}, r"no fabric links for role pairs: \['core->core'\]"),
        ({"leaf->spine": "Nothing"}, r"unknown components: \['Nothing'\]"),
        ({"leaf->spine": "Chassis"}, "needs a finite positive attrs.capacity"),
        ({"leaf": "Wide"}, "Expected optic endpoint mapping"),
        ({"leaf->spine": ""}, "fabric_optics must map nonempty names"),
    ],
)
def test_fabric_optics_are_checked(optics, message):
    with pytest.raises(ValueError, match=message):
        _equip(_wire(3200, pop=CLOS), fabric_optics=optics)


def test_fabric_inventory_is_not_rewritten():
    document = _wire(3200, pop=CLOS)

    def fabric_ends(model):
        return {
            (model.links.identity(use.link), model.nodes.addresses[use.node]): (
                model.components.addresses[use.component],
                use.count,
            )
            for use in model_cost(model).apart
            if not model.links.addresses[use.link].startswith("ab/")
        }

    fabric = fabric_ends(build_model(document))
    assert len(fabric) == 256
    actual = _equip(document, optics={"leaf->leaf": "Short"})
    external = {
        (f"ab/w{i:02d} (A/leaf[{i}], B/leaf[{i}])", f"{site}/leaf[{i}]"): ("Short", 1)
        for i in range(1, 17)
        for site in ("A", "B")
    }
    assert fabric_ends(actual) == fabric
    assert {
        key: value
        for key, value in _inventory(actual).items()
        if key[0].startswith("ab/")
    } == external


@pytest.mark.parametrize("size", [None, 0, -800, True, "800"])
def test_invalid_optic_size_names_the_wire_component_and_end(size):
    document = _wire(1600)
    assert _inventory(_equip(document, optics=_OPTICS))[
        "ab/w01 (A/core, B/core)", "A/core"
    ] == (
        "Short",
        2,
    )
    component = document["components"]["Short"]
    if size is None:
        component.pop("attrs")
    else:
        component["attrs"]["capacity"] = size
    original = deepcopy(document)
    with pytest.raises(ValueError) as error:
        _equip(document, optics=_OPTICS)
    assert str(error.value) == (
        "wire 'ab/w01': optic 'Short' at 'A/core' needs a finite positive attrs.capacity"
    )
    assert error.value.__notes__ == ["recipe[0]['equipment']"]
    assert document == original


def test_a_reverse_optic_is_not_an_assignment():
    document = _wire(1600)
    _set_device_roles(document, "peer")
    with pytest.raises(ValueError) as error:
        _equip(document, optics={"core->peer": "Short"})
    assert (
        str(error.value)
        == "wire 'ab/w01': no optic mapping for 'peer->core' at 'B/core'"
    )
    assert _inventory(
        _equip(document, optics={"core->peer": "Short", "peer->core": "Short"})
    ) == {
        ("ab/w01 (A/core, B/core)", "A/core"): ("Short", 2),
        ("ab/w01 (A/core, B/core)", "B/core"): ("Short", 2),
    }


def test_a_positive_wire_refuses_an_end_without_a_role():
    document = _wire(1600)
    assert _inventory(_equip(document, optics=_OPTICS))[
        "ab/w01 (A/core, B/core)", "B/core"
    ] == (
        "Short",
        2,
    )
    _set_device_roles(document, "")
    with pytest.raises(ValueError) as error:
        _equip(document, optics=_OPTICS)
    assert str(error.value) == "wire 'ab/w01': device 'B/core' has no role"


def test_unknown_components_are_refused_together():
    document = _wire(1600)
    assert (None, "A/core") in _inventory(_equip(document, platforms=_PLATFORMS))
    with pytest.raises(ValueError) as error:
        _equip(document, platforms={"core": "Absent"}, optics={"core->core": "Missing"})
    assert str(error.value) == "unknown components: ['Absent', 'Missing']"


@pytest.mark.parametrize(
    ("params", "message"),
    [
        (
            {"platforms": {"core": ""}},
            "platforms must map nonempty names to component names",
        ),
        ({"optics": ["Short"]}, "optics must map nonempty names to component names"),
        (
            {"optics": {"core": "Short"}},
            "Expected optic endpoint mapping 'role->role', got 'core'",
        ),
    ],
)
def test_invalid_assignment_syntax_is_refused(params, message):
    document = _wire(1600)
    assert (None, "A/core") in _inventory(_equip(document, platforms=_PLATFORMS))
    with pytest.raises(ValueError) as error:
        _equip(document, **params)
    assert str(error.value) == message


@pytest.fixture(scope="module")
def sized_study():
    sited, _ = five_metro_sites()
    document = model_document(sited)
    document["components"] = {
        "CoreRouter": {"capex": 650000, "power": 22000, "power_max": 29000},
        "LeafRouter": {"capex": 85000, "power": 2000, "power_max": 3000},
        "SpineRouter": {"capex": 55000, "power": 2000, "power_max": 3000},
        "800G-ZR+": {
            "attrs.capacity": 800,
            "capex": 15000,
            "power": 29,
            "power_max": 30,
        },
    }
    return build_model(document)


# Each tuple is a bill: independent component counts times catalogue prices.
# A singleton intra link needs 4 optics per end, other singleton links need 5.
# Expanded site wires need 1 per end. The six DC–PoP links have one DC end
# with no platform, so those optics are reported apart.
@pytest.mark.parametrize(
    ("design", "totals", "installed", "apart"),
    [
        (SINGLE, (9950000, 226670, 296900), {"CoreRouter": 10, "800G-ZR+": 230}, 30),
        (
            CLOS,
            (31052000, 391380, 545432),
            {
                "CoreRouter": 4,
                "LeafRouter": 96,
                "SpineRouter": 24,
                "800G-DR4": 1536,
                "1600G-2xDR4": 768,
                "800G-ZR+": 676,
            },
            96,
        ),
        (
            DRAGONFLY,
            (27962000, 373468, 529352),
            {"CoreRouter": 4, "LeafRouter": 126, "800G-DR4": 504, "800G-ZR+": 876},
            126,
        ),
        (
            CUSTOM,
            (24932000, 321108, 448472),
            {"CoreRouter": 4, "LeafRouter": 96, "800G-DR4": 1344, "800G-ZR+": 676},
            96,
        ),
    ],
)
def test_small_study_bill_for_each_design(
    sized_study, design, totals, installed, apart
):
    platforms = {"core": "CoreRouter"}
    pairs = ("core->core", "core->dc", "dc->core")
    if design != SINGLE:
        platforms["leaf"] = "LeafRouter"
        pairs = (
            "core->core",
            "core->leaf",
            "leaf->core",
            "leaf->leaf",
            "leaf->dc",
            "dc->leaf",
        )
    if design == CLOS:
        platforms["spine"] = "SpineRouter"
    optics = dict.fromkeys(pairs, "800G-ZR+")
    model, _ = run(
        [
            {"wiring": {"pop": design, "at": list(BUILT_METROS)}},
            {"equipment": {"platforms": platforms, "optics": optics}},
        ],
        start=sized_study,
        steps=_STEPS,
    )
    cost = model_cost(model)
    assert (cost.capex, cost.power, cost.power_max) == totals
    counts = Counter()
    for use in cost.installed:
        counts[model.components.addresses[use.component]] += use.count
    assert counts == installed
    assert sum(use.count for use in cost.apart) == apart
    assert {model.components.addresses[use.component] for use in cost.apart} == {
        "800G-ZR+"
    }


def test_docs_equipment_example():
    page = (Path(__file__).resolve().parents[2] / "docs" / "recipes.md").read_text(
        encoding="utf-8"
    )
    example = page.split("## Equip a wired network", 1)[1]
    source = example.split("```python\n", 1)[1].split("```", 1)[0]
    exec(compile(source, "docs/recipes.md#equip-a-wired-network", "exec"), {})


@pytest.mark.parametrize("sockets", [1, 2])
def test_equipment_checks_installed_optics_against_device_ports(sockets):
    doc = _wire(1601)
    doc["components"]["Short"]["attrs.ports"] = sockets
    platform = doc["components"]["Chassis"]
    platform["attrs.ports"] = limit = 3 * sockets
    equipped = _equip(doc, platforms=_PLATFORMS, optics=_OPTICS)
    assert _inventory(equipped)[("ab/w01 (A/core, B/core)", "A/core")] == ("Short", 3)
    platform["attrs.ports"] -= 1
    with pytest.raises(
        ValueError, match=rf"A/core.*needs {limit} ports.*{limit - 1} available"
    ):
        _equip(doc, platforms=_PLATFORMS, optics=_OPTICS)


def test_equipment_does_not_read_slots_without_a_card_layout():
    doc = _wire(800)
    doc["components"]["Chassis"]["attrs.slots"] = "8+2"
    equipped = _equip(doc, platforms=_PLATFORMS, optics=_OPTICS)
    assert _inventory(equipped)[("ab/w01 (A/core, B/core)", "A/core")] == ("Short", 1)
