"""Provision plain site links from directed traffic on the site graph."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from heapq import heappop, heappush
from math import ceil, isfinite
from typing import cast

from netlab_model import (
    Model,
    RequestNetwork,
    State,
    build_model,
    model_document,
    resolved_network,
)

from ._numeric import decimal
from ._recipe import Step, StepRecord, _StepAnswer
from ._site_split import BY_METRIC, EVEN, OPTION, check_split, refuse_other_routing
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


def _uses_open_r(model: Model, network: RequestNetwork, sources: set[str]) -> bool:
    domains = model.domains
    for domain in network.routing_domains:
        if sources.isdisjoint(model.nodes.address(domain.nodes)):
            continue
        forwarding = domains.column("forwarding").value_at(domain.row)
        if (
            domains.column("meshes").state[domain.row] != State.STATED
            and isinstance(forwarding, Mapping)
            and forwarding["routing"] == "open_r"
        ):
            if len(network.routing_domains) != 1 or len(domain.nodes) != len(
                network.leaves
            ):
                raise ValueError(
                    f"domain {domains.addresses[domain.row]!r}: use one open_r domain "
                    "covering every router"
                )
            return True
    return False


def _incoming(
    model: Model,
    network: RequestNetwork,
    sized: set[str],
    open_r: bool,
    local: set[str] | None,
) -> _Graph:
    """Route over all forwarding links, including wires whose budgets stay fixed.

    The metrics of the `local` links do not count. Among equally long routes, the
    one with the fewest of these links is the shortest.
    """
    graph: _Graph = defaultdict(list)
    # No route has this many local links, so they never outweigh a metric.
    scale = 1 if local is None else len(local) + 1
    for i, row in enumerate(network.link_rows):
        name = model.links.addresses[int(row)]
        a, b = (
            model.nodes.addresses[int(network.a[i])],
            model.nodes.addresses[int(network.b[i])],
        )
        ab = int(network.metric.from_a.value_at(i))
        ba = int(network.metric.from_b.value_at(i))
        # A site link is provisioned in both directions. Fixed links retain
        # only their usable directions, and Open/R needs a two-way adjacency.
        forward = name in sized or network.capacity.from_a.value_at(i) > 0
        reverse = name in sized or network.capacity.from_b.value_at(i) > 0
        if open_r:
            if not (forward and reverse):
                continue
            ab = ba = max(ab, ba)
        if min(ab, ba) <= 0:
            raise ValueError(
                f"link {name!r}: set a positive routing metric in each direction"
            )
        if local is not None:
            ab, ba = (1, 1) if name in local else (ab * scale, ba * scale)
        if forward:
            graph[b].append((a, ab, name))
        if reverse:
            graph[a].append((b, ba, name))
    return graph


def _demand_rates(model: Model, matrix: str, sites: Mapping[str, str]) -> _Demands:
    table = model.demands
    rows = range(len(table))
    names = table.address(rows)
    if matrix not in names:
        raise ValueError(f"unknown demand matrix {matrix!r}")
    exclusions = table.column("exclude")
    for row, name in enumerate(names):
        if (
            name == matrix
            or name.startswith(matrix + "/")
            or matrix.startswith(name + "/")
        ) and exclusions.state[row] == State.STATED:
            raise ValueError(
                f"demand {name!r}: sizing requires ECMP without path exclusions. "
                "Set capacities explicitly and check placement with the exclusions."
            )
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
        if any(len(side) != 1 or side[0] not in sites for side in addresses):
            raise ValueError(f"demand {name!r} must have one site at each end")
        a, b = (side[0] for side in addresses)
        rate, scale = rates[row], scales[row]
        assert isinstance(rate, (int, float, Fraction))
        assert isinstance(scale, (int, float, Fraction))
        volume = decimal(rate) * decimal(scale)
        if a != b and volume:
            by_destination[b][a] += volume
    if not seen:
        raise ValueError(f"demand matrix {matrix!r} is empty")
    return by_destination


def _loads(
    model: Model, links: Sequence[_Link], demands: _Demands, split: str | None
) -> dict[tuple[str, str], Fraction]:
    network = resolved_network(model)
    sources = {node for rates in demands.values() for node in rates}
    if split is None:
        for domain in network.routing_domains:
            if not sources.isdisjoint(model.nodes.address(domain.nodes)):
                refuse_other_routing(model, domain.row)
    sized = {link.name for link in links}
    if split == EVEN:
        local = {link.name for link in links if link.kind != _CORRIDOR}
        graph = _incoming(model, network, sized, False, local)
    else:
        open_r = _uses_open_r(model, network, sources)
        graph = _incoming(model, network, sized, open_r, None)
    # Model includes both named routers and endpoints of domain links.
    owners: dict[str, set[int]] = defaultdict(set)
    transit = set()
    for domain in network.routing_domains:
        if domain.transit:
            transit.add(domain.row)
        for node in model.nodes.address(domain.nodes):
            owners[node].add(domain.row)

    directed: dict[tuple[str, str], Fraction] = defaultdict(Fraction)
    for target, rates in demands.items():
        # Only sources allowed through the same routers can share one pass.
        groups: dict[frozenset[int], dict[str, Fraction]] = defaultdict(dict)
        for source, rate in rates.items():
            allowed = transit | owners.get(source, set()) | owners.get(target, set())
            groups[frozenset(allowed)][source] = rate
        for scope, group in groups.items():
            blocked = {node for node, rows in owners.items() if scope.isdisjoint(rows)}
            hops = _next_hops(graph, target, blocked)
            for source in group:
                if source not in hops:
                    raise ValueError(
                        f"no site route from {source!r} to {target!r}. "
                        "Connect the sites and check domain transit before sizing."
                    )
            inflow: dict[str, Fraction] = defaultdict(Fraction, group)
            for a in reversed(hops):
                if not inflow[a]:
                    continue
                share = inflow[a] / len(hops[a])
                for b, link in hops[a]:
                    if link not in sized:
                        raise ValueError(
                            f"link {link!r} carries traffic to {target!r} outside the site links. "
                            "Set capacities explicitly and check placement."
                        )
                    directed[link, a] += share
                    inflow[b] += share
    return directed


def _next_hops(
    graph: _Graph, target: str, blocked: set[str]
) -> dict[str, list[tuple[str, str]]]:
    """Collect all shortest next hops in increasing distance from the destination."""
    distance = {target: 0}
    queue = [(0, target)]
    choices: dict[str, list[tuple[str, str]]] = {}
    hops = {}
    while queue:
        cost, a = heappop(queue)
        if cost != distance[a]:
            continue
        if a != target:
            hops[a] = choices[a]
        for b, metric, link in graph.get(a, ()):
            if b in blocked:
                continue
            candidate = cost + metric
            if b not in distance or candidate < distance[b]:
                distance[b] = candidate
                choices[b] = [(a, link)]
                heappush(queue, (candidate, b))
            elif candidate == distance[b]:
                choices[b].append((a, link))
    return hops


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
    split_over_pops: str | None = None,
) -> Model:
    check_split(split_over_pops)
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
    for link in links:
        a, b = link.ends
        expected = ("dc", "pop") if link.kind == "dc_to_pop" else ("pop", "pop")
        if tuple(sorted((roles.get(a, ""), roles.get(b, "")))) != expected or (
            (metros[a] != metros[b]) != (link.kind == _CORRIDOR)
        ):
            raise ValueError(f"link {link.name!r} has invalid ends for {link.kind}")
        metric = link.metric
        if link.kind == _CORRIDOR and (not isinstance(metric, int) or metric <= 0):
            raise ValueError(
                f"link {link.name!r}: Each corridor must have one positive integer "
                "metric shared by both directions."
            )
    if not any(link.kind == _CORRIDOR for link in links):
        raise ValueError("no inter-metro corridor links to size")
    demands = _demand_rates(model, matrix, roles)
    directed = _loads(model, links, demands, split_over_pops)

    def provision(link: _Link, minimum: Fraction = Fraction()) -> int:
        load = max(directed[link.name, end] for end in link.ends)
        rounded = step * ceil(max(minimum, margin * load) / step)
        budget = max(_base(link), rounded) if keep_base else rounded
        return _whole(budget, link.name, "budget")

    capacity: dict[str, int] = {}
    egress: dict[str, int] = defaultdict(int)
    for link in links:
        if link.kind == _CORRIDOR:
            a, b = link.ends
            if directed[link.name, a] or directed[link.name, b]:
                budget = capacity[link.name] = provision(link)
            else:
                budget = _base(link)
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


class _SizingStep(Step):
    def _answer(
        self,
        before: Model,
        after: Model,
        record: Sequence[StepRecord],
        parameters: Mapping[str, object],
    ) -> _StepAnswer:
        return {"assumptions": {OPTION: parameters.get(OPTION) or BY_METRIC}}


sizing: Step = _SizingStep(
    _size,
    reads=("physical", "network.nodes", "demands"),
    writes=("network.links",),
)
