"""Expand the packaged site library through NetLab-Model's public API."""

import re
from collections import Counter
from importlib.resources import as_file, files
from itertools import combinations, product
from pathlib import Path

import pytest
import yaml
from netlab_model import Refused, model_cost, read_model, resolved_network, select

SINGLE = "single_router"
CLOS = "clos_l16_s4"
DRAGONFLY = "dragonfly_a3_h2_g7"
CUSTOM = "dragonfly_custom_g4"
LIBRARY = files("netlab_topogen").joinpath("site_blueprints.yml")


def _read(tmp_path, network):
    source = tmp_path / "study.yml"
    source.write_text(yaml.safe_dump({"network": network}), encoding="utf-8")
    with as_file(LIBRARY) as path:
        return read_model(source, libraries=[path])


def _router(group, position):
    return f"group[{group}]/router[{position}]"


def _devices(design):
    if design == SINGLE:
        return {"core": ("core", True)}
    if design == CLOS:
        return {
            **{f"leaf[{i}]": ("leaf", True) for i in range(1, 17)},
            **{f"spine[{i}]": ("spine", False) for i in range(1, 5)},
        }
    groups, size = (7, 3) if design == DRAGONFLY else (4, 4)
    return {
        _router(g, i): ("leaf", True)
        for g, i in product(range(1, groups + 1), range(1, size + 1))
    }


def _fabric(design):
    """Derive both endpoints and the capacity without reading the library."""
    if design == SINGLE:
        return []
    if design == CLOS:
        return [
            (f"leaf[{leaf}]", f"spine[{spine}]", 3200)
            for leaf, spine in product(range(1, 17), range(1, 5))
        ]
    groups, size, local_rate = (7, 3, 800) if design == DRAGONFLY else (4, 4, 3200)
    local = [
        (_router(g, a), _router(g, b), local_rate)
        for g in range(1, groups + 1)
        for a, b in combinations(range(1, size + 1), 2)
    ]
    if design == DRAGONFLY:
        # For an unordered group pair, positions follow its signed distance.
        between = [
            (_router(g, (h - g - 1) % 3 + 1), _router(h, (g - h) % 3 + 1), 800)
            for g, h in combinations(range(1, 8), 2)
        ]
    else:
        between = [
            (_router(g, i), _router(h, i), 800)
            for g, h in ((1, 2), (2, 3), (3, 4), (1, 4))
            for i in range(1, 5)
        ]
    return local + between


def _wire_values(model, network):
    addresses = model.nodes.addresses
    attrs = model.links.get_column("attrs")
    return Counter(
        (
            frozenset((addresses[a], addresses[b])),
            attrs.value_at(row)["kind"],
            network.capacity.from_a.value_at(i),
            network.capacity.from_b.value_at(i),
            network.metric.from_a.value_at(i),
            network.metric.from_b.value_at(i),
        )
        for i, (row, a, b) in enumerate(
            zip(network.link_rows, network.a, network.b, strict=True)
        )
    )


@pytest.mark.parametrize("design", [SINGLE, CLOS, DRAGONFLY, CUSTOM])
def test_fabric(tmp_path, design):
    devices = _devices(design)
    first_edge = next(device for device, (_, edge) in devices.items() if edge)
    outside = (f"west/{first_edge}", f"east/{first_edge}")
    model = _read(
        tmp_path,
        {
            "nodes": {site: {"blueprint": design} for site in ("west", "east")},
            "links": {
                "across": {
                    "ends": list(outside),
                    "attrs": {"kind": "site"},
                    "capacity": 900,
                    "metric": 5,
                }
            },
        },
    )
    network = resolved_network(model)
    attrs = model.nodes.column("attrs")
    addresses = model.nodes.addresses
    assert {addresses[i]: attrs.value_at(i) for i in network.leaves} == {
        f"{site}/{device}": {"role": role, "edge": edge}
        for site in ("west", "east")
        for device, (role, edge) in devices.items()
    }
    for site in ("west", "east"):
        edge = select(model, {"nodes": f"{site}/**", "match": {"attrs.edge": True}})
        assert {addresses[i] for i in edge.rows} == {
            f"{site}/{device}" for device, (_, eligible) in devices.items() if eligible
        }
    expected = Counter(
        (frozenset((f"{site}/{a}", f"{site}/{b}")), "fabric", rate, rate, 1, 1)
        for site in ("west", "east")
        for a, b, rate in _fabric(design)
    )
    expected[frozenset(outside), "site", 900, 900, 5, 5] = 1
    assert _wire_values(model, network) == expected

    # Resolve the equipment at each physical end, so swapping the leaf and
    # spine optics cannot pass even though the total cost is unchanged.
    cost = model_cost(model)
    assert not cost.installed  # This model has no chassis.
    expected_optics = Counter()
    for site, (a, b, rate) in product(("west", "east"), _fabric(design)):
        ends = frozenset((f"{site}/{a}", f"{site}/{b}"))
        for node in (a, b):
            if design == CLOS and node.startswith("spine["):
                component, count = "1600G-2xDR4", 2
            else:
                component, count = "800G-DR4", rate // 800
            expected_optics[ends, f"{site}/{node}", component, count] += 1
    wire_ends = {
        row: frozenset((addresses[a], addresses[b]))
        for row, a, b in zip(network.link_rows, network.a, network.b, strict=True)
    }
    assert (
        Counter(
            (
                wire_ends[item.link],
                addresses[item.node],
                model.components.addresses[item.component],
                item.count,
            )
            for item in cost.apart
        )
        == expected_optics
    )

    # Per site: Clos has 64 pairs of asymmetric optics, Dragonfly has 42
    # single-optic links, and CustomG4 has 24 four-optic and 16 single-optic links.
    # The six Clos sites in the small study contribute 6 * 1,472,000.
    expected_total = {
        SINGLE: (0, 0, 0),
        CLOS: (1_472_000, 7296, 8192),
        DRAGONFLY: (252_000, 1344, 1512),
        CUSTOM: (672_000, 3584, 4032),
    }
    for site in ("west", "east"):
        optics = [
            item for item in cost.apart if addresses[item.node].startswith(f"{site}/")
        ]
        assert (
            sum(item.capex for item in optics),
            sum(item.power for item in optics),
            sum(item.power_max for item in optics),
        ) == expected_total[design]


@pytest.mark.parametrize(
    "name",
    ["SingleRouter", "Clos_L16_S4", "Dragonfly_A3H2G7", "DragonFly_CustomG4"],
)
def test_legacy_names_are_unknown(tmp_path, name):
    with pytest.raises(Refused, match=rf"^unknown blueprint '{name}' \("):
        _read(tmp_path, {"nodes": {"site": {"blueprint": name}}})


def test_docs_site_blueprints_example(tmp_path, monkeypatch):
    page = Path(__file__).resolve().parents[2] / "docs" / "recipes.md"
    section = page.read_text(encoding="utf-8").split("## Site blueprints", 1)[1]
    source, example = re.search(
        r"```yaml\n(.*?)```.*?```python\n(.*?)```", section, re.S
    ).groups()
    (tmp_path / "site.yml").write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    namespace = {}
    exec(example, namespace)
    network = resolved_network(namespace["model"])
    assert len(network.leaves) == 20
    assert len(network.link_rows) == 64
