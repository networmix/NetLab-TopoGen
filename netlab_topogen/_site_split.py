"""How `sizing` divides the traffic of a city over its PoPs, and what may route it."""

from collections.abc import Mapping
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


def refuse_other_routing(
    model: Model, network: RequestNetwork, division: Division
) -> None:
    """Refuse a routing domain that does not do what `sizing` assumes unasked.

    ECMP by metric sends equal shares over all shortest paths, as Open/R does.
    """
    domains = model.domains
    column = domains.column("forwarding")
    for row in _serving(model, network, division):
        if domains.column("meshes").state[row] == State.STATED:
            uses = "meshes"
        elif column.state[row] != State.STATED:
            continue
        else:
            forwarding = cast(Mapping, column.value_at(row))
            routing = forwarding["routing"]
            if routing == "open_r":
                continue
            uses = f"routing {routing!r}"
            if routing == "shortest_paths":
                if (
                    forwarding.get("allocation", "equal") == "equal"
                    and forwarding.get("multipath", True)
                    and forwarding.get("parallel_edges", True)
                ):
                    continue
                uses += " without equal shares over all shortest paths"
        raise ValueError(
            f"domain {domains.addresses[row]!r} has {uses}, but sizing assumes ECMP "
            f"by metric, which can leave a PoP with little capacity. {_CHOICE}"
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


def check_assumed_split(
    before: Model, after: Model, parameters: Mapping[str, object]
) -> None:
    """Refuse new domains that divide the traffic in another way than `sizing` did.

    ``before`` has the domains that fitted the assumption so far. Both divisions are
    computed on the network of ``after``, so only the domains can make them differ.
    """
    network = resolved_network(after)
    matrix = cast(str, parameters.get("matrix", "default"))
    demands = written_demands(after, network, matrix)
    domains = domains_of(after, network)
    division = divide(after, network, demands, domains)
    refuse_other_routing(after, network, division)
    refuse_partial_open_r(after, network, domains, division)
    known = domains_of(before, resolved_network(before))
    if divide(after, network, demands, known) != division:
        names = ", ".join(map(repr, after.domains.addresses))
        raise ValueError(
            f"routing with the domains {names} divides the traffic in another way "
            f"than sizing assumed. Declare them before sizing. Otherwise, {_CHOICE[0].lower()}"
            f"{_CHOICE[1:]}"
        )
