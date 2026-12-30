"""Generate site nodes at the metros in a geography document."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict, cast

from netlab_model import Model, build_model, model_document, select

from ._recipe import Step


class _Node(TypedDict, total=False):
    nodes: dict[str, _Node]
    count: int
    location: str
    attrs: dict[str, str]


def _metro_places(model: Model) -> list[str]:
    if not model.physical:
        return []
    rows = select(
        model,
        {
            "physical": "**",
            "match": {
                "attrs.kind": "metro",
                "ends": [{"exists": False}, {"exists": False}],
            },
        },
    )
    return model.physical.address(rows.rows)


def _metro_children(physical: dict[str, object], metro: str) -> dict[str, object]:
    children = physical
    for part in metro.split("/"):
        parent = cast(dict[str, object], children[part])
        children = cast(dict[str, object], parent.setdefault("physical", {}))
    return children


def _generate_sites(model: Model, /, *, pops: int, dc_at: list[str]) -> Model:
    """Place `pops` points of presence in each metro and a data centre at each `dc_at`."""
    if isinstance(pops, bool) or not isinstance(pops, int) or pops < 0:
        raise ValueError("pops must be a nonnegative integer")
    if not isinstance(dc_at, list) or not all(isinstance(name, str) for name in dc_at):
        raise ValueError("dc_at must be a list of metro names")

    metros = _metro_places(model)
    if not metros:
        raise ValueError("geography has no metro places")
    known = set(metros)
    # Report both places in an overlap, even when the child is also indexed.
    for metro in metros:
        ancestor = metro
        while ancestor := ancestor.rpartition("/")[0]:
            if ancestor in known:
                raise ValueError(f"metro {metro!r} is inside metro {ancestor!r}")
    indexed = [repr(metro) for metro in metros if "[" in metro]
    if indexed:
        raise ValueError(
            f"a metro must be a named place; indexed metros: {', '.join(indexed)}"
        )
    for metro in dc_at:
        if metro not in known:
            raise ValueError(f"dc_at names a place that is not a metro: {metro!r}")
    repeated = [repr(m) for m in dict.fromkeys(dc_at) if dc_at.count(m) > 1]
    if repeated:
        raise ValueError(f"dc_at names a metro more than once: {', '.join(repeated)}")

    dc_metros = set(dc_at)
    document = model_document(model)
    physical = cast(dict[str, object], document["physical"])
    nodes: dict[str, _Node] = {}
    for metro in metros:
        children = nodes
        for part in metro.split("/"):
            children = children.setdefault(part, {}).setdefault("nodes", {})
        children["pop"] = {"count": pops, "attrs": {"role": "pop"}}
        if not (pops or metro in dc_metros):
            continue
        places = _metro_children(physical, metro)
        if pops:
            if "pop" in places or any(name.startswith("pop[") for name in places):
                raise ValueError(
                    f"generated physical site already exists under {metro!r}: pop"
                )
            places["pop"] = {"count": pops}
            for i in range(1, pops + 1):
                name = f"pop[{i}]"
                children[name] = {"location": f"/{metro}/{name}"}
        if metro in dc_metros:
            if "dc" in places:
                raise ValueError(
                    f"generated physical site already exists under {metro!r}: dc"
                )
            places["dc"] = {}
            children["dc"] = {"location": f"/{metro}/dc", "attrs": {"role": "dc"}}

    network = document.get("network", {})
    assert isinstance(network, Mapping)
    return build_model(
        {**document, "physical": physical, "network": {**network, "nodes": nodes}}
    )


sites = Step(_generate_sites, reads=("physical",), writes=("physical", "network.nodes"))
