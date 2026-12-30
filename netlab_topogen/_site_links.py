"""Connect sites placed at metros in a model geography."""

from collections import defaultdict
from fractions import Fraction
from itertools import combinations
from math import ceil, isfinite, tau
from typing import cast
from urllib.parse import quote

from netlab_model import Model, Number, State, build_model, model_document

from ._geography import _units_per_kilometre
from ._numeric import decimal
from ._recipe import Step
from ._sites import _metro_children, _metro_places


def _identity(prefix: str, a: str, b: str, *route: str) -> str:
    return ":".join(
        (prefix, *(quote(part, safe="") for part in (*sorted((a, b)), *route)))
    )


def _arc(count: int, radius: float, a: int, b: int) -> float:
    steps = abs(a - b) % count
    return min(steps, count - steps) * tau * radius / count


def _generate_site_links(
    model: Model,
    /,
    *,
    intra_metro: int | float,
    dc_to_pop: int | float,
    inter_metro_corridor: int | float,
) -> Model:
    """Connect sites with the stated capacities and metrics derived from route lengths."""
    capacity = {
        "intra_metro": intra_metro,
        "dc_to_pop": dc_to_pop,
        "inter_metro_corridor": inter_metro_corridor,
    }
    for kind, value in capacity.items():
        if (
            type(value) not in (int, float)
            or value <= 0
            or (isinstance(value, float) and not isfinite(value))
        ):
            raise ValueError(f"{kind} must be a finite positive capacity")

    table = model.physical
    metros = set(_metro_places(model))
    pops: dict[str, list[str]] = defaultdict(list)
    dcs: dict[str, list[str]] = defaultdict(list)
    nodes = model.nodes
    rows = range(len(nodes))
    for site, role, location in zip(
        nodes.addresses,
        nodes.column("attrs.role").decode(rows),
        nodes.column("location").decode(rows),
        strict=True,
    ):
        if role not in ("pop", "dc"):
            continue
        if site != location:
            raise ValueError(
                f"{site!r} must be located at its same-named physical place"
            )
        metro = site.rpartition("/")[0]
        while metro and metro not in metros:
            metro = metro.rpartition("/")[0]
        if not metro or "[" in metro:
            raise ValueError(f"{site!r} must be inside a named metro")
        (pops if role == "pop" else dcs)[metro].append(site)

    document = model_document(model)
    network = cast(dict[str, object], document["network"])
    existing = cast(dict[str, object], network.get("links", {}))
    links: dict[str, object] = {}
    physical = cast(dict[str, object], document["physical"])
    units_per_km = _units_per_kilometre(model)

    def add(
        kind: str, a: str, b: str, via: str, length: Number, *, corridor: bool = False
    ) -> None:
        name = _identity("link", a, b, via) if corridor else _identity("link", a, b)
        if name in existing or name in links:
            raise ValueError(f"generated link already exists: {name!r}")
        distance = decimal(length)
        links[name] = {
            "ends": [f"/{a}", f"/{b}"],
            "capacity": capacity[kind],
            "attrs": {"kind": kind},
            "via": f"/{via}",
            "metric": max(1, ceil(distance / units_per_km)),
        }

    def cable(
        metro: str,
        children: dict[str, object],
        kind: str,
        a: str,
        b: str,
        length: float,
    ) -> None:
        offset = len(metro) + 1
        name = _identity("cable", a[offset:], b[offset:])
        via = f"{metro}/{name}"
        if name in children:
            raise ValueError(f"generated physical element already exists: {via!r}")
        children[name] = {
            "ends": [f"/{a}", f"/{b}"],
            "length": length,
            "attrs": {"kind": "metro_cable"},
        }
        add(kind, a, b, via, length)

    for metro, metro_pops in pops.items():
        metro_dcs = dcs.get(metro, [])
        count = len(metro_pops)
        if count == 1 and not metro_dcs:
            continue
        radius = 0.0
        if count > 1:
            value = table.value("attrs.radius", table.row(metro))
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{metro!r} needs a finite positive attrs.radius")
            radius = float(value)
        children = _metro_children(physical, metro)
        for (i, a), (j, b) in combinations(enumerate(metro_pops), 2):
            cable(metro, children, "intra_metro", a, b, _arc(count, radius, i, j))
        for index, dc in enumerate(metro_dcs):
            # A DC attaches to the PoP(s) bracketing its ordinal on the ring.
            first, remainder = divmod(index * count, len(metro_dcs))
            last = first + bool(remainder)
            for i, pop in enumerate(metro_pops):
                length = min(
                    _arc(count, radius, i, end) for end in range(first, last + 1)
                )
                cable(metro, children, "dc_to_pop", dc, pop, length)

    if table:
        courses = table.relation("segments")
        ends = table.effective("ends").value
        for row, corridor in enumerate(table.addresses):
            if courses.state[row] != State.STATED:
                continue
            a, b = cast(tuple[str, str], ends.value_at(row))
            if a not in pops or b not in pops:
                continue
            length = table.value("length", row)
            if not isinstance(length, (int, float, Fraction)):
                raise ValueError(f"{corridor!r} needs a measured length")
            for left, right in zip(pops[a], pops[b], strict=False):
                add(
                    "inter_metro_corridor", left, right, corridor, length, corridor=True
                )

    if not links:
        return model
    return build_model(
        {
            **document,
            "physical": physical,
            "network": {**network, "links": {**existing, **links}},
        }
    )


site_links = Step(
    _generate_site_links,
    reads=("physical", "network.nodes"),
    writes=("physical", "network.links"),
)
