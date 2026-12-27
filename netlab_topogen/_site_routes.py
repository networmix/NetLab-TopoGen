"""Route a traffic matrix over a network and add up what each link carries."""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from heapq import heappop, heappush
from typing import cast

from netlab_model import Model, RequestNetwork, State

# What each source sends to each destination: {destination: {source: rate}}.
Demands = Mapping[str, Mapping[str, Fraction]]
# The nodes with a link into each node: {node: [(sender, metric, link)]}.
_Graph = dict[str, list[tuple[str, int, str]]]
_Hops = dict[str, list[tuple[str, str]]]


@dataclass(frozen=True, slots=True)
class Domains:
    """What the routing domains of a model say about the ways of its traffic."""

    of: Mapping[str, frozenset[str]]
    transit: frozenset[str]
    open_r: bool
    routers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Division:
    """The rate on each link as (link, sender, receiver), and the pairs with no way."""

    carried: Mapping[tuple[str, str, str], Fraction]
    unreachable: frozenset[tuple[str, str]]
    # One destination of the traffic on each link, to name in a message.
    towards: Mapping[str, str] = field(compare=False)

    @property
    def senders(self) -> set[str]:
        """The nodes that send traffic on. A mere destination is not one of them."""
        return {sender for _, sender, _ in self.carried}


def uses_open_r(model: Model, row: int) -> bool:
    domains = model.domains
    forwarding = domains.column("forwarding").value_at(row)
    return (
        domains.column("meshes").state[row] != State.STATED
        and isinstance(forwarding, Mapping)
        and forwarding["routing"] == "open_r"
    )


def domains_of(model: Model, network: RequestNetwork) -> Domains:
    """Read the domains of a model. Open/R counts only if one domain has every router."""
    names = model.domains.addresses
    of: dict[str, set[str]] = defaultdict(set)
    for domain in network.routing_domains:
        for node in model.nodes.address(domain.nodes):
            of[node].add(names[domain.row])
    whole = len(network.routing_domains) == 1 and len(
        network.routing_domains[0].nodes
    ) == len(network.leaves)
    return Domains(
        {node: frozenset(found) for node, found in of.items()},
        frozenset(names[one.row] for one in network.routing_domains if one.transit),
        whole and uses_open_r(model, network.routing_domains[0].row),
        tuple(model.nodes.addresses[int(row)] for row in network.leaves),
    )


def _incoming(
    model: Model,
    network: RequestNetwork,
    sized: Collection[str],
    open_r: bool,
    local: Collection[str],
    scale: int,
) -> _Graph:
    """Take all forwarding links, including wires whose budgets stay fixed."""
    graph: _Graph = defaultdict(list)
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
        ab, ba = (1, 1) if name in local else (ab * scale, ba * scale)
        if forward:
            graph[b].append((a, ab, name))
        if reverse:
            graph[a].append((b, ba, name))
    return graph


def _next_hops(
    graph: _Graph, target: str, blocked: Collection[str]
) -> tuple[_Hops, dict[str, int]]:
    """Collect all shortest next hops, the nearest to the destination first."""
    distance = {target: 0}
    queue = [(0, target)]
    choices: _Hops = {}
    hops: _Hops = {}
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
    return hops, distance


def _shares(
    hops: Iterable[tuple[str, str]], amount: Fraction, by_node: bool
) -> list[tuple[str, str, Fraction]]:
    """Divide an amount over next hops, or over the next nodes and then their links."""
    hops = list(hops)
    if not by_node:
        return [(node, link, amount / len(hops)) for node, link in hops]
    links: dict[str, list[str]] = defaultdict(list)
    for node, link in hops:
        links[node].append(link)
    return [
        (node, link, amount / len(links) / len(names))
        for node, names in links.items()
        for link in names
    ]


class _Pass:
    """Carry the traffic to one destination, through the routers it may use."""

    def __init__(
        self,
        graph: _Graph,
        target: str,
        blocked: Collection[str],
        local: Collection[str],
        scale: int,
        add: Callable[[str, str, str, Fraction], None],
    ) -> None:
        self.graph, self.target, self.blocked = graph, target, blocked
        self.local, self.scale, self.add = local, scale, add
        self.hops, self.distance = _next_hops(graph, target, blocked)
        self.inflow: dict[str, Fraction] = defaultdict(Fraction)

    def _send(self, a: str, hops: Iterable[tuple[str, str]], amount: Fraction) -> None:
        hops = list(hops)
        inside = bool(self.local) and all(link in self.local for _, link in hops)
        for b, link, share in _shares(hops, amount, inside):
            self.add(link, a, b, share)
            self.inflow[b] += share

    def _city(self, source: str, out: _Graph) -> set[str]:
        """The nodes that the source reaches over links within its city."""
        found, pending = {source}, [source]
        while pending:
            for b, _, link in out.get(pending.pop(), ()):
                if link in self.local and b not in self.blocked and b not in found:
                    found.add(b)
                    pending.append(b)
        return found

    def leave_city(
        self, source: str, amount: Fraction, out: _Graph, inside: _Graph
    ) -> bool:
        """Give each PoP with a shortest way between cities the same part.

        Only the metrics between cities decide which PoPs these are.
        """
        city = self._city(source, out)
        if self.target in city:
            return False
        ways: dict[str, list[tuple[int, str, str]]] = {}
        for a in city:
            found = [
                (metric + self.distance[b], b, link)
                for b, metric, link in out.get(a, ())
                if link not in self.local and b in self.distance
            ]
            if found:
                ways[a] = found
        # The local links on a way stay below the scale, so they do not count here.
        length = {a: min(found)[0] // self.scale for a, found in ways.items()}
        least = min(length.values())
        exits = sorted(a for a, one in length.items() if one == least)
        if source in exits:
            exits = [source]
        for a in exits:
            part = amount / len(exits)
            if a != source:
                self._reach(source, a, part, inside)
            best = min(ways[a])[0]
            self._send(
                a, [(b, link) for cost, b, link in ways[a] if cost == best], part
            )
        return True

    def _reach(self, source: str, end: str, amount: Fraction, inside: _Graph) -> None:
        """Take traffic to a PoP of its own city."""
        hops, _ = _next_hops(inside, end, self.blocked)
        held = defaultdict(Fraction, {source: amount})
        for a in reversed(hops):
            if held[a]:
                for b, link, share in _shares(hops[a], held[a], True):
                    self.add(link, a, b, share)
                    held[b] += share

    def carry(self) -> None:
        for a in reversed(self.hops):
            if self.inflow[a]:
                self._send(a, self.hops[a], self.inflow[a])


def divide(
    model: Model,
    network: RequestNetwork,
    demands: Demands,
    domains: Domains,
    *,
    sized: Collection[str] = (),
    local: Collection[str] = (),
) -> Division:
    """Send each demand over all shortest paths, in equal parts at each node.

    With ``local``, the links within cities, the traffic of a site is first divided
    equally over the PoPs of its city that have a shortest way to the destination,
    and then over their links. The metrics of local links do not count. Among
    equally long ways, those with the fewest of these links are the shortest.
    """
    # No way has this many local links, so they never outweigh a metric.
    scale = len(local) + 1
    graph = _incoming(model, network, sized, domains.open_r, local, scale)
    out: _Graph = defaultdict(list)
    inside: _Graph = {}
    if local:
        for b, senders in graph.items():
            for a, metric, link in senders:
                out[a].append((b, metric, link))
            inside[b] = [one for one in senders if one[2] in local]
    carried: dict[tuple[str, str, str], Fraction] = defaultdict(Fraction)
    unreachable = set()
    towards: dict[str, str] = {}
    none: frozenset[str] = frozenset()
    for target, rates in demands.items():

        def add(
            link: str, a: str, b: str, amount: Fraction, target: str = target
        ) -> None:
            carried[link, a, b] += amount
            towards.setdefault(link, target)

        # Only sources allowed through the same routers can share one pass.
        groups: dict[frozenset[str], dict[str, Fraction]] = defaultdict(dict)
        for source, rate in rates.items():
            ends = domains.of.get(source, none) | domains.of.get(target, none)
            groups[domains.transit | ends][source] = rate
        for scope, group in groups.items():
            blocked = {
                node for node, found in domains.of.items() if scope.isdisjoint(found)
            }
            one = _Pass(graph, target, blocked, local, scale, add)
            for source, rate in group.items():
                if source not in one.hops:
                    unreachable.add((source, target))
                elif not local or not one.leave_city(source, rate, out, inside):
                    one.inflow[source] += rate
            one.carry()
    return Division(dict(carried), frozenset(unreachable), towards)


def written_demands(model: Model, network: RequestNetwork, matrix: str) -> Demands:
    """Read the demands of a matrix that send something, by the routers at their ends.

    A site of a finished model can stand for several routers. Its traffic counts in
    equal parts for each of them.
    """
    table = model.demands
    rows = range(len(table))
    groups = table.column("is_set").decode(rows)
    rates = table.column("rate").decode(rows)
    scales = table.effective("scale").value.decode(rows)
    ends = table.relation("source"), table.relation("destination")
    leaves = [model.nodes.addresses[int(row)] for row in network.leaves]
    found: dict[str, dict[str, Fraction]] = defaultdict(lambda: defaultdict(Fraction))

    def routers(names: Iterable[str]) -> list[str]:
        names = tuple(names)
        return [
            leaf
            for leaf in leaves
            if any(leaf == name or leaf.startswith(f"{name}/") for name in names)
        ]

    for row, name in enumerate(table.address(rows)):
        if groups[row] or not name.startswith(f"{matrix}/"):
            continue
        rate = Fraction(cast(float, rates[row])) * Fraction(cast(float, scales[row]))
        if not rate:
            continue
        sources, targets = (
            routers(model.nodes.address(end.targets_at(row))) for end in ends
        )
        pairs = [(a, b) for a in sources for b in targets if a != b]
        for a, b in pairs:
            found[b][a] += rate / len(pairs)
    return found
