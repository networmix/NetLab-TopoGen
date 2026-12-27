"""How `sizing` divides the traffic of a city over its PoPs, and what may route it."""

from collections.abc import Mapping, Sequence
from typing import cast

from netlab_model import Model, RequestNetwork, State, resolved_network

from ._site_routes import (
    Division,
    Domains,
    divide,
    domains_of,
    uses_open_r,
    written_demands,
)

BY_METRIC = "by_metric"
EVEN = "even"
OPTION = "split_over_pops"
_CHOICE = (
    "In the sizing step, "
    f"write {OPTION}: {EVEN} to size every PoP of a city for its share, or "
    f"{OPTION}: {BY_METRIC} to size for ECMP all the same"
)


def check_split(split: object) -> None:
    if split not in (None, BY_METRIC, EVEN):
        raise ValueError(f"{OPTION} must be {BY_METRIC!r} or {EVEN!r}, got {split!r}")


def _serving(model: Model, network: RequestNetwork, division: Division) -> list[int]:
    """The domains with a node that sends some of the traffic on."""
    senders = division.senders
    return [
        domain.row
        for domain in network.routing_domains
        if not senders.isdisjoint(model.nodes.address(domain.nodes))
    ]


def _other_routing(model: Model, network: RequestNetwork) -> dict[int, str]:
    """What the domains use that do not do what `sizing` assumes unasked.

    ECMP by metric sends equal shares over all shortest paths, as Open/R does.
    """
    domains = model.domains
    column = domains.column("forwarding")
    found = {}
    for row in (domain.row for domain in network.routing_domains):
        if domains.column("meshes").state[row] == State.STATED:
            found[row] = "meshes"
        elif column.state[row] == State.STATED:
            forwarding = cast(Mapping, column.value_at(row))
            routing = forwarding["routing"]
            if routing == "shortest_paths":
                if not (
                    forwarding.get("allocation", "equal") == "equal"
                    and forwarding.get("multipath", True)
                    and forwarding.get("parallel_edges", True)
                ):
                    found[row] = (
                        f"routing {routing!r} without equal shares over all "
                        "shortest paths"
                    )
            elif routing != "open_r":
                found[row] = f"routing {routing!r}"
    return found


def refuse_other_routing(
    model: Model, network: RequestNetwork, division: Division
) -> None:
    """Refuse a routing domain that does not do what `sizing` assumes unasked."""
    other = _other_routing(model, network)
    for row in _serving(model, network, division):
        if row in other:
            raise ValueError(
                f"domain {model.domains.addresses[row]!r} has {other[row]}, but sizing "
                "assumes ECMP by metric, which can leave a PoP with little capacity. "
                f"{_CHOICE}"
            )


def refuse_partial_open_r(
    model: Model, network: RequestNetwork, domains: Domains, division: Division
) -> None:
    if domains.open_r:
        return
    for row in _serving(model, network, division):
        if uses_open_r(model, row):
            raise ValueError(
                f"domain {model.domains.addresses[row]!r}: use one open_r domain "
                "covering every router"
            )


def assumed_domains(model: Model) -> dict[str, object]:
    """The routing domains that a sized model has, for its record."""
    domains = domains_of(model, resolved_network(model))
    nodes: dict[str, list[str]] = {}
    for node, names in domains.of.items():
        for name in names:
            nodes.setdefault(name, []).append(node)
    return {
        name: {
            "nodes": sorted(nodes[name]),
            "transit": name in domains.transit,
            "open_r": domains.open_r,
        }
        for name in sorted(nodes)
    }


def _recorded(domains: Mapping[str, Mapping[str, object]], now: Domains) -> Domains:
    """The recorded domains for the routers of a later model.

    A site can have become several routers, and they are in the domains of the site.
    """
    of: dict[str, set[str]] = {}
    for name, domain in domains.items():
        for node in cast(Sequence[str], domain["nodes"]):
            of.setdefault(node, set()).add(name)
    found = {}
    for leaf in now.routers:
        steps = leaf.split("/")
        for end in range(len(steps), 0, -1):
            if names := of.get("/".join(steps[:end])):
                found[leaf] = frozenset(names)
                break
    return Domains(
        found,
        frozenset(name for name, domain in domains.items() if domain["transit"]),
        any(domain["open_r"] for domain in domains.values()),
        now.routers,
    )


def check_assumed_split(
    model: Model,
    parameters: Mapping[str, object],
    recorded: Mapping[str, Mapping[str, object]],
) -> None:
    """Refuse a finished model that routes the traffic unlike `sizing` assumed.

    ``recorded`` has the domains that `sizing` found. Both divisions are computed on
    the network and the demands of ``model``, so only its routing makes them differ.
    """
    network = resolved_network(model)
    domains = domains_of(model, network)
    then = _recorded(recorded, domains)
    if domains == then and not _other_routing(model, network):
        return
    matrix = cast(str, parameters.get("matrix", "default"))
    demands = written_demands(model, network, matrix)
    division = divide(model, network, demands, domains)
    refuse_other_routing(model, network, division)
    refuse_partial_open_r(model, network, domains, division)
    if domains != then and divide(model, network, demands, then) != division:
        names = ", ".join(map(repr, model.domains.addresses))
        raise ValueError(
            f"routing with the domains {names} divides the traffic in another way "
            f"than sizing assumed. Declare them before sizing. Otherwise, {_CHOICE[0].lower()}"
            f"{_CHOICE[1:]}"
        )
