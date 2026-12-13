"""Provision plain site links from directed traffic on the metro graph."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from heapq import heappop, heappush
from math import ceil, isfinite
from typing import cast

from netlab_model import Model, build_model, model_document

from ._numeric import decimal
from ._recipe import Step
from ._sites import _metro_places

_CORRIDOR = "inter_metro_corridor"
_KINDS = (_CORRIDOR, "dc_to_pop", "intra_metro")
_Graph = dict[str, list[tuple[str, int, str]]]
_Demands = dict[str, dict[str, Fraction]]


@dataclass(frozen=True, slots=True)
class _Link:
    name: str
    kind: str
    ends: tuple[str, str]
    metric: object
    base: object


def _parameter(value: object, name: str, minimum: int = 0) -> Fraction:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or (isinstance(value, float) and not isfinite(value))
        or value < minimum
    ):
        raise ValueError(f"{name} must be finite and at least {minimum}")
    return decimal(value)


def _rows(
    model: Model, raw_links: Mapping[str, object], roles: Mapping[str, str]
) -> list[_Link]:
    table = model.links
    rows = range(len(table))
    cols = ("attrs.kind", "forwards", "held_by", "end_a", "end_b", "metric", "capacity")
    links: dict[str, _Link] = {}
    for name, kind, forwards, holder, a, b, metric, base in zip(
        table.addresses,
        *(table.effective(col).value.decode(rows) for col in cols),
        strict=True,
    ):
        if forwards is not True or holder != -1:
            continue
        if kind not in _KINDS and (a not in roles or b not in roles):
            continue
        # An indexed override can have its own key without being a declaration.
        if name not in raw_links or "[" in name or name in links:
            raise ValueError(
                f"link {name!r}: sizing supports one named link per declaration "
                "at the top level"
            )
        if kind not in _KINDS:
            raise ValueError(
                f"link {name!r}: expected a site link kind from site_links"
            )
        links[name] = _Link(
            name, cast(str, kind), (cast(str, a), cast(str, b)), metric, base
        )
    return list(links.values())


def _site_metros(model: Model) -> tuple[dict[str, str], dict[str, str]]:
    table = model.nodes
    rows = range(len(table))
    places = set(_metro_places(model))
    metros: dict[str, str] = {}
    roles: dict[str, str] = {}
    for node, place, role in zip(
        table.address(rows),
        table.effective("location").value.decode(rows),
        table.effective("attrs.role").value.decode(rows),
        strict=True,
    ):
        if role not in ("pop", "dc") or not isinstance(place, str):
            continue
        while place and place not in places:
            place = place.rpartition("/")[0]
        if place:
            metros[node] = place
            roles[node] = cast(str, role)
    return metros, roles


def _demand_rates(model: Model, matrix: str, metros: Mapping[str, str]) -> _Demands:
    table = model.demands
    rows = range(len(table))
    names = table.address(rows)
    if matrix not in names:
        raise ValueError(f"unknown demand matrix {matrix!r}")
    groups = table.column("is_set").decode(rows)
    rates = table.column("rate").decode(rows)
    scales = table.effective("scale").value.decode(rows)
    ends = (table.relation("source"), table.relation("destination"))
    by_destination: _Demands = defaultdict(lambda: defaultdict(Fraction))
    seen = False
    for row, name in enumerate(names):
        if groups[row] or not name.startswith(matrix + "/"):
            continue
        seen = True
        addresses = [model.nodes.address(end.targets_at(row)) for end in ends]
        if any(len(side) != 1 or side[0] not in metros for side in addresses):
            raise ValueError(f"demand {name!r} must have one site at each end")
        a, b = (metros[side[0]] for side in addresses)
        rate, scale = rates[row], scales[row]
        assert isinstance(rate, (int, float, Fraction))
        assert isinstance(scale, (int, float, Fraction))
        volume = decimal(rate) * decimal(scale)
        if a != b and volume:
            by_destination[b][a] += volume
    if not seen:
        raise ValueError(f"demand matrix {matrix!r} is empty")
    return by_destination


def _loads(graph: _Graph, demands: _Demands) -> dict[tuple[str, str], Fraction]:
    directed: dict[tuple[str, str], Fraction] = defaultdict(Fraction)
    # Equal splitting is linear, so all rates to one metro share one pass.
    for target, sources in demands.items():
        distance = {target: 0}
        queue = [(0, target)]
        order: list[str] = []
        while queue:
            cost, a = heappop(queue)
            if cost != distance[a]:
                continue
            order.append(a)
            for b, metric, _ in graph.get(a, ()):
                candidate = cost + metric
                if b not in distance or candidate < distance[b]:
                    distance[b] = candidate
                    heappush(queue, (candidate, b))
        for source in sources:
            if source not in distance:
                raise ValueError(f"no corridor route from {source!r} to {target!r}")
        inflow: dict[str, Fraction] = defaultdict(Fraction, sources)
        # Positive metrics put each next link lower in the distance order.
        for a in reversed(order[1:]):
            if not inflow[a]:
                continue
            outgoing = [
                (b, link)
                for b, metric, link in graph[a]
                if distance[b] + metric == distance[a]
            ]
            share = inflow[a] / len(outgoing)
            for b, link in outgoing:
                directed[link, a] += share
                inflow[b] += share
    return directed


def _base(link: _Link) -> int:
    values = link.base.values() if isinstance(link.base, Mapping) else (link.base,)
    return max(
        _whole(
            decimal(cast(int | float | Fraction, value)),
            link.name,
            "kept base capacity",
        )
        for value in values
    )


def _whole(value: Fraction | int, name: str, field: str) -> int:
    if value.denominator != 1:
        raise ValueError(
            f"link {name!r}: {field} must be a whole number of model units"
        )
    return value.numerator


def _size(
    model: Model,
    /,
    *,
    matrix: str = "default",
    quantum: int | float = 0,
    headroom: int | float = 1.3,
    dc_to_pop_factor: int | float = 1.2,
    intra_metro_factor: int | float = 0.8,
    keep_base: bool = True,
) -> Model:
    if not isinstance(matrix, str) or not matrix:
        raise ValueError("matrix must be a nonempty demand matrix address")
    if not isinstance(keep_base, bool):
        raise ValueError("keep_base must be a boolean")
    step = _parameter(quantum, "quantum") or Fraction(1)
    margin = _parameter(headroom, "headroom", 1)
    alpha = _parameter(dc_to_pop_factor, "dc_to_pop_factor")
    beta = _parameter(intra_metro_factor, "intra_metro_factor")
    document = model_document(model)
    network = cast(dict[str, object], document["network"])
    raw_links = cast(dict[str, dict[str, object]], network.get("links", {}))
    metros, roles = _site_metros(model)
    links = _rows(model, raw_links, roles)
    graph: _Graph = defaultdict(list)
    for link in links:
        a, b = link.ends
        expected = ("dc", "pop") if link.kind == "dc_to_pop" else ("pop", "pop")
        if tuple(sorted((roles.get(a, ""), roles.get(b, "")))) != expected or (
            (metros[a] != metros[b]) != (link.kind == _CORRIDOR)
        ):
            raise ValueError(f"link {link.name!r} has invalid ends for {link.kind}")
        if link.kind != _CORRIDOR:
            continue
        metric = link.metric
        if not isinstance(metric, int) or metric <= 0:
            raise ValueError(
                f"corridor {link.name!r}: Each corridor must have one positive integer "
                "metric shared by both directions."
            )
        graph[metros[a]].append((metros[b], metric, link.name))
        graph[metros[b]].append((metros[a], metric, link.name))
    if not graph:
        raise ValueError("no inter-metro corridor links to size")
    directed = _loads(graph, _demand_rates(model, matrix, metros))

    def provision(link: _Link, target: Fraction) -> int:
        rounded = step * ceil(target / step)
        budget = max(_base(link), rounded) if keep_base else rounded
        return _whole(budget, link.name, "budget")

    capacity: dict[str, int] = {}
    egress: dict[str, int] = defaultdict(int)
    for link in links:
        if link.kind == _CORRIDOR:
            a, b = link.ends
            peak = max(directed[link.name, metros[a]], directed[link.name, metros[b]])
            budget = provision(link, margin * peak) if peak else _base(link)
            if peak:
                capacity[link.name] = budget
            egress[a] += budget
            egress[b] += budget
    for link in links:
        a, b = link.ends
        if link.kind == "dc_to_pop":
            pop = b if roles[b] == "pop" else a
            capacity[link.name] = provision(link, alpha * egress[pop])
        elif link.kind == "intra_metro":
            capacity[link.name] = provision(link, beta * min(egress[a], egress[b]))
    updated = {
        name: {**raw_links[name], "capacity": budget}
        for name, budget in capacity.items()
    }
    return build_model(
        {**document, "network": {**network, "links": {**raw_links, **updated}}}
    )


sizing = Step(
    _size,
    reads=("physical", "network.nodes", "demands"),
    writes=("network.links",),
)
