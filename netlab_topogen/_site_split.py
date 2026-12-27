"""How `sizing` divides the traffic of a city over its PoPs, and what may route it."""

from collections.abc import Mapping
from typing import cast

from netlab_model import Model, State

BY_METRIC = "by_metric"
EVEN = "even"
OPTION = "split_over_pops"


def check_split(split: object) -> None:
    if split not in (None, BY_METRIC, EVEN):
        raise ValueError(f"{OPTION} must be {BY_METRIC!r} or {EVEN!r}, got {split!r}")


def refuse_other_routing(model: Model, row: int) -> None:
    """Refuse a routing domain that does not do what `sizing` assumes unasked.

    ECMP by metric sends equal shares over all shortest paths, as Open/R does.
    """
    domains = model.domains
    column = domains.column("forwarding")
    if domains.column("meshes").state[row] == State.STATED:
        uses = "meshes"
    elif column.state[row] != State.STATED:
        return
    else:
        forwarding = cast(Mapping, column.value_at(row))
        routing = forwarding["routing"]
        if routing == "open_r":
            return
        uses = f"routing {routing!r}"
        if routing == "shortest_paths":
            if (
                forwarding.get("allocation", "equal") == "equal"
                and forwarding.get("multipath", True)
                and forwarding.get("parallel_edges", True)
            ):
                return
            uses += " without equal shares over all shortest paths"
    raise ValueError(
        f"domain {domains.addresses[row]!r} has {uses}, but sizing assumes ECMP by "
        "metric, which can leave a PoP with little capacity. In the sizing step, "
        f"write {OPTION}: {EVEN} to size every PoP of a city for its share, or "
        f"{OPTION}: {BY_METRIC} to size for ECMP all the same"
    )


def check_assumed_split(model: Model, parameters: Mapping[str, object]) -> None:
    """Compare the finished model with the division that `sizing` assumed unasked.

    A later step can add the routing, so `sizing` itself cannot see it.
    """
    if parameters.get(OPTION) is not None:
        return
    matrix = parameters.get("matrix", "default")
    demands = model.demands
    source = demands.relation("source")
    senders = {
        node
        for row, name in enumerate(demands.address(range(len(demands))))
        if name.startswith(f"{matrix}/")
        for node in model.nodes.address(source.targets_at(row))
    }
    members = model.domains.relation("contains_nodes")
    for row in range(len(model.domains)):
        if not senders.isdisjoint(model.nodes.address(members.targets_at(row))):
            refuse_other_routing(model, row)
