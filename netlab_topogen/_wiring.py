"""Expand a sized site network into a model of devices and wires."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from fractions import Fraction
from importlib.resources import files
from itertools import accumulate
from math import isfinite
from typing import cast

from netlab_model import (
    Absent,
    Model,
    Number,
    build_model,
    model_document,
    read_document,
)

from ._numeric import decimal
from ._recipe import Step, StepRecord, _same, _StepAnswer
from ._sites import _metro_places
from ._sizing import _KINDS
from ._split import split_capacity

_Document = dict[str, object]
_Records = dict[str, _Document]
_Rates = Number | Mapping[str, Number]
_Ends = tuple[str, str]
_Budget = tuple[_Ends, tuple[Fraction, Fraction]]
_Carrier = str | dict[str, int]
_SiteLinks = dict[str, tuple[_Ends, str, _Rates, _Carrier | None]]
_DCEnd = tuple[_Document, str, str, str]


def _site_record(nodes: _Records, site: str) -> _Document:
    *ancestors, name = site.split("/")
    for ancestor in ancestors:
        nodes = cast(_Records, nodes.setdefault(ancestor, {}).setdefault("nodes", {}))
    return nodes.setdefault(name, {})


def _site_designs(model: Model, pop: str, at: list[str] | None) -> dict[str, str]:
    metros = set(_metro_places(model)) if at is not None else set()
    for name in at or ():
        if name not in metros:
            raise ValueError(f"at names a place that is not a metro: {name!r}")
    selected = set(at or ())

    nodes = model.nodes
    rows = range(len(nodes))
    designs = {}
    for site, role, leaf, location in zip(
        nodes.addresses,
        nodes.effective("attrs.role").value.decode(rows),
        nodes.column("is_leaf").decode(rows),
        nodes.effective("location").value.decode(rows),
        strict=True,
    ):
        if role not in ("pop", "dc"):
            continue
        if not leaf:
            raise ValueError(f"site {site!r} already holds devices")
        place = location if isinstance(location, str) else ""
        if role == "pop" and at is not None:
            while place and place not in metros:
                place = place.rpartition("/")[0]
        designs[site] = (
            "dc_region"
            if role == "dc"
            else pop
            if at is None or place in selected
            else "single_router"
        )
    return designs


def _library() -> dict[str, _Records]:
    resource = files("netlab_topogen").joinpath("site_blueprints.yml")
    return cast(
        dict[str, _Records],
        read_document(resource.read_bytes(), name=str(resource)).data(),
    )


def _with_library(document: _Document, library: dict[str, _Records]) -> _Document:
    blueprints = cast(_Records, document.get("blueprints", {}))
    for name, definition in library["blueprints"].items():
        if name in blueprints and not _same(
            blueprints[name], definition, mapping_order=False
        ):
            raise ValueError(
                f"blueprints definition {name!r} conflicts with the site library"
            )
    combined = {
        section: {**definitions, **cast(_Records, document.get(section, {}))}
        for section, definitions in library.items()
    }
    return {**document, **combined}


def _check_parts(model: Model, parts: _Records) -> None:
    """The designs state how many library optics an end has, so their size is fixed."""
    table = model.components
    sizes = table.effective("attrs.capacity").value.decode(table.rows(tuple(parts)))
    for (name, part), size in zip(parts.items(), sizes, strict=True):
        needed = cast(_Document, part["attrs"])["capacity"]
        if size != needed:
            states = (
                "no attrs.capacity"
                if isinstance(size, Absent)
                else f"attrs.capacity {size}"
            )
            raise ValueError(
                f"component {name!r} has {states}, but the site library counts its "
                f"optics for {needed}. Write attrs.capacity: {needed}, or give this "
                "part another name and select it with fabric_optics in the "
                "equipment step"
            )


def _edge_devices(model: Model, designs: Mapping[str, str]) -> dict[str, list[str]]:
    devices: dict[str, list[str]] = {site: [] for site in designs}
    nodes = model.nodes
    rows = range(len(nodes))
    for node, leaf, edge in zip(
        nodes.addresses,
        nodes.column("is_leaf").decode(rows),
        nodes.effective("attrs.edge").value.decode(rows),
        strict=True,
    ):
        if leaf and edge is True:
            parent = node
            while parent := parent.rpartition("/")[0]:
                if parent in devices:
                    devices[parent].append(node)
                    break
    return devices


def _literal_address(operand: object) -> str | None:
    if isinstance(operand, list) and len(operand) == 1:
        operand = operand[0]
    elif isinstance(operand, dict) and operand.keys() == {"nodes"}:
        operand = operand["nodes"]
    return operand if isinstance(operand, str) else None


def _dc_demand_ends(
    document: _Document, model: Model, dc_sites: set[str]
) -> list[_DCEnd]:
    edits = []
    table = model.demands
    for end in ("source", "destination"):
        relation = table.relation(end)
        for row, name in enumerate(table.addresses):
            targets = model.nodes.address(relation.targets_at(row))
            site = next((target for target in targets if target in dc_sites), None)
            if site is None:
                continue
            message = (
                f"demand {name!r}: {end} selects DC site {site!r}. "
                f"Write the DC device's address {site + '/dc/dc'!r}."
            )

            # Only edit an operand declared on this demand itself, not an
            # operand in a template or shared by expanded demand instances.
            path = tuple(key for part in name.split("/") for key in ("demands", part))
            place = int(relation.places[row])
            marks = relation.pool[place] if place >= 0 else ()
            if (
                len(targets) != 1
                or len(marks) != 1
                or model.place(marks[0]).key_path != (*path, end)
            ):
                raise ValueError(message)

            record = document
            for key in path:
                record = cast(_Document, record[key])
            address = _literal_address(record[end])
            if address is None or address not in (site, f"/{site}"):
                raise ValueError(message)
            edits.append((record, end, site, address))
    return edits


def _retarget_demands(ends: list[_DCEnd], devices: Mapping[str, list[str]]) -> None:
    for record, end, site, address in ends:
        (device,) = devices[site]
        if address.startswith("/"):
            device = "/" + device
        form = record[end]
        if isinstance(form, list):
            record[end] = [device]
        elif isinstance(form, dict):
            record[end] = {"nodes": device}
        else:
            record[end] = device


def _rates(capacity: _Rates, ends: _Ends) -> tuple[Fraction, Fraction]:
    if isinstance(capacity, Mapping):
        a, b = ends
        return decimal(capacity[a]), decimal(capacity[b])
    rate = decimal(capacity)
    return rate, rate


def _parts(devices: list[str]) -> list[list[str]]:
    # The records that hold each device, from the top down, and the device itself. It
    # stands for the missing levels too, so a device beside a rack counts as a rack.
    paths = [
        list(accumulate(device.split("/"), lambda above, name: f"{above}/{name}"))
        for device in devices
    ]
    depth = max(map(len, paths))
    return [path + path[-1:] * (depth - len(path)) for path in paths]


def _spread(devices: list[str], counts: Iterable[int]) -> Iterator[list[str]]:
    """The devices at one site for the wires of each link.

    A link takes its wires one at a time. The next one goes to a part of the site
    that the link does not touch yet, from the top level down. Among such parts it
    goes to the one with the most places left.
    """
    counts = list(counts)
    parts = _parts(devices)
    size = Counter(part for path in parts for part in set(path))
    # Whole rounds over the site need the same of every device, so only the wires
    # beyond them compete for places.
    places = -(-sum(count % len(devices) for count in counts) // len(devices))
    while (chosen := _choose(parts, size, counts, places)) is None:
        places += 1
    return ([devices[i] for i in link] for link in chosen)


def _choose(
    parts: list[list[str]], size: Mapping[str, int], counts: list[int], places: int
) -> list[list[int]] | None:
    """The devices for each link, or None if one of them runs out of places."""
    left = {part: count * places for part, count in size.items()}
    chosen = []
    for count in counts:
        rounds, extra = divmod(count, len(parts))
        touched = set(size) if rounds else set[str]()
        # Beyond the extra wires, this is only the order of the whole rounds.
        after = dict(left)
        unused = list(range(len(parts)))
        link = []
        for wire in range(len(parts) if rounds else extra):
            device = min(
                unused,
                key=lambda i: (
                    [part in touched for part in parts[i]],
                    [-after[part] for part in parts[i]],
                ),
            )
            unused.remove(device)
            link.append(device)
            for part in set(parts[device]):
                after[part] -= 1
            touched.update(parts[device])
            if wire + 1 == extra:
                left = dict(after)
                if min(left[parts[i][-1]] for i in link) < 0:
                    return None
        chosen.append(link * rounds + link[:extra])
    return chosen


def _node_order(nodes: _Records, prefix: str = "") -> Iterator[str]:
    for name, node in nodes.items():
        address = prefix + name
        yield address
        if children := node.get("nodes"):
            yield from _node_order(cast(_Records, children), address + "/")


def _line_counts(
    model: Model, nodes: _Records, links: _SiteLinks, wire_capacity: int | float
) -> dict[str, int]:
    # Link declarations and blueprint names must not choose the first device.
    rank = {node: i for i, node in enumerate(_node_order(nodes))}
    table = model.links
    metric = table.effective("metric").value
    per_wire = decimal(wire_capacity)
    counts = {}
    keys = {}
    total = len(table)
    for name, row in zip(links, table.rows(tuple(links)), strict=True):
        ends, kind, budget, via = links[name]
        forward, reverse = _rates(budget, ends)
        count, remainder = divmod(forward, per_wire)
        if forward != reverse or remainder or count <= 0:
            raise ValueError(
                f"link {name!r}: budget {budget} must be the same positive "
                f"multiple of wire_capacity {wire_capacity} in both directions"
            )
        # Reject impossible builds before materializing any wires. Model
        # also checks the remaining rows against its default build limit.
        total += count
        if total > 10_000_000:
            raise ValueError(f"link {name!r}: line count exceeds model row limit")
        counts[name] = count
        costs = _rates(cast(_Rates, metric.value_at(row)), ends)
        a, b = (rank[site] for site in ends)
        if a > b:
            a, b = b, a
            costs = costs[::-1]
        carrier = sorted(via.items()) if isinstance(via, dict) else [(via or "", 0)]
        keys[name] = (a, b, kind, forward, costs, carrier, name)
    return {name: counts[name] for name in sorted(links, key=keys.__getitem__)}


def _wire_link(
    name: str,
    record: _Document,
    ends: _Ends,
    capacity: _Rates,
    kind: str,
    devices: Mapping[str, list[str]],
    via: _Carrier | None = None,
    *,
    wire_capacity: int | float | None = None,
) -> _Document:
    left, right = (devices[site] for site in ends)
    count = max(len(left), len(right))
    few = min(len(left), len(right))
    if not few:
        site = ends[0] if not left else ends[1]
        raise ValueError(f"link {name!r}: site {site!r} has no edge devices")
    if count % few:
        raise ValueError(
            f"link {name!r}: {len(left)} and {len(right)} edge devices cannot be paired"
        )
    width = max(2, len(str(count)))
    names = [f"w{i:0{width}d}" for i in range(1, count + 1)]
    if wire_capacity is None:
        try:
            forward, reverse = (
                split_capacity(budget, names) for budget in _rates(capacity, ends)
            )
        except ValueError as exc:
            raise ValueError(f"link {name!r}: {exc}") from exc
    else:
        forward = reverse = dict.fromkeys(names, wire_capacity)

    wires = {}
    for i, wire in enumerate(names):
        a, b = left[i % len(left)], right[i % len(right)]
        wires[wire] = {
            "ends": [f"/{a}", f"/{b}"],
            "capacity": {a: forward[wire], b: reverse[wire]}
            if isinstance(capacity, Mapping)
            else forward[wire],
            "attrs": {"kind": kind},
        }
        if via is not None:
            wires[wire]["via"] = via
    return {
        **{
            key: value
            for key, value in record.items()
            if key not in ("capacity", "via")
        },
        "links": wires,
    }


def _site_ends(
    links: _SiteLinks, counts: Mapping[str, int], devices: Mapping[str, list[str]]
) -> dict[str, dict[str, list[str]]]:
    """The devices for the wires of each link, in the order of `counts`, by site."""
    at: dict[str, list[str]] = defaultdict(list)
    for name in counts:
        for site in links[name][0]:
            at[site].append(name)
    ends: dict[str, dict[str, list[str]]] = {
        name: {site: [] for site in links[name][0]} for name in counts
    }
    for site, names in at.items():
        if not devices[site]:
            continue
        spread = _spread(devices[site], [counts[name] for name in names])
        for name, group in zip(names, spread, strict=True):
            ends[name][site] = group
    return ends


def _plain_links(
    model: Model, links: _Records, designs: Mapping[str, str]
) -> _SiteLinks:
    found = {}
    table = model.links
    cols = ("attrs.kind", "end_a", "end_b", "capacity", "forwards", "held_by")
    carriers = table.relation("via")
    for row, (name, kind, a, b, capacity, forwards, holder) in enumerate(
        zip(
            table.addresses,
            *(table.effective(col).value.decode(range(len(table))) for col in cols),
            strict=True,
        )
    ):
        if kind not in _KINDS and not (a in designs and b in designs):
            continue
        if (
            name not in links
            or name in found
            or "[" in name
            or not forwards
            or holder != -1
        ):
            raise ValueError(
                f"link {name!r}: wiring requires one plain named site link"
            )
        if (
            not isinstance(kind, str)
            or kind not in _KINDS
            or a not in designs
            or b not in designs
        ):
            raise ValueError(
                f"link {name!r}: expected a site link with two site endpoints"
            )
        via: _Carrier | None = None
        if len(named := carriers.targets_at(row)):
            via = "/" + model.physical.addresses[int(named[0])]
        elif circuits := table.circuit_carriers(row):
            via = {
                "/" + model.physical.addresses[circuit.named]: circuit.count
                for circuit in circuits
            }
        found[name] = ((cast(str, a), cast(str, b)), kind, cast(_Rates, capacity), via)
    return found


def _wire(
    model: Model,
    /,
    *,
    pop: str = "single_router",
    at: list[str] | None = None,
    wire_capacity: int | float | None = None,
) -> Model:
    if wire_capacity is not None and (
        type(wire_capacity) not in (int, float)
        or (isinstance(wire_capacity, float) and not isfinite(wire_capacity))
        or wire_capacity <= 0
    ):
        raise ValueError("wire_capacity must be finite and positive")
    if not isinstance(pop, str) or not pop:
        raise ValueError("pop must be a nonempty blueprint name")
    if at is not None and (
        not isinstance(at, list) or not all(isinstance(name, str) for name in at)
    ):
        raise ValueError("at must be a list of metro names")
    designs = _site_designs(model, pop, at)
    dc_sites = {site for site, design in designs.items() if design == "dc_region"}
    document = cast(_Document, model_document(model))
    demand_ends = _dc_demand_ends(document, model, dc_sites) if dc_sites else []
    library = _library()
    combined = _with_library(document, library)
    blueprints = cast(_Records, combined["blueprints"])
    if pop not in blueprints or pop == "dc_region":
        raise ValueError(f"unknown PoP blueprint {pop!r}")
    if not designs:
        return model
    document = combined

    network = cast(_Document, document["network"])
    nodes = cast(_Records, network["nodes"])
    links = cast(_Records, network.get("links", {}))
    site_links = _plain_links(model, links, designs)
    for site, design in designs.items():
        _site_record(nodes, site)["blueprint"] = design

    # The skeleton expands device addresses before either site links or
    # site-level demand endpoints can be written against those devices.
    sections = ("units", "vars", "physical", "components", "blueprints")
    skeleton = {
        **{key: document[key] for key in sections if key in document},
        "network": {"nodes": nodes},
    }
    # The inventory contains no sites' external links or demands yet. Keep
    # the rules for the tables that are present so node marks are resolved.
    rules = cast(list[_Document], document.get("rules", []))
    if inventory_rules := [
        rule for rule in rules if rule.keys() & {"nodes", "physical", "components"}
    ]:
        skeleton["rules"] = inventory_rules
    sites = build_model(skeleton)
    _check_parts(sites, library["components"])
    devices = _edge_devices(sites, designs)
    _retarget_demands(demand_ends, devices)

    budgets: dict[str, _Budget] = {}
    counts = (
        _line_counts(model, nodes, site_links, wire_capacity)
        if wire_capacity is not None
        else {}
    )
    spread = _site_ends(site_links, counts, devices)
    for name in counts or site_links:
        ends, kind, budget, via = site_links[name]
        links[name] = _wire_link(
            name,
            links[name],
            ends,
            budget,
            kind,
            spread[name] if counts else devices,
            via,
            wire_capacity=wire_capacity,
        )
        budgets[name] = (ends, _rates(budget, ends))

    wired = build_model(document)
    if budgets:
        _check_budgets(wired, budgets)
    return wired


def _check_budgets(model: Model, budgets: Mapping[str, _Budget]) -> None:
    table = model.links
    rows = table.rows(tuple(budgets))
    column = table.effective("capacity").value
    for name, amount in zip(table.address(rows), column.decode(rows), strict=True):
        ends, budgets_by_end = budgets[name]
        for end, actual, budget in zip(
            ends, _rates(cast(_Rates, amount), ends), budgets_by_end, strict=True
        ):
            if actual != budget:
                raise ValueError(
                    f"link {name!r}: wires from {end!r} total {actual}, "
                    f"not budget {budget}"
                )


class _WiringStep(Step):
    def _answer(
        self,
        before: Model,
        after: Model,
        record: Sequence[StepRecord],
        parameters: Mapping[str, object],
    ) -> _StepAnswer:
        # Without wire_capacity every link reaches all devices of both sites.
        if parameters.get("wire_capacity") is None:
            return {}
        sites = _site_designs(before, "", None)
        devices = _edge_devices(after, sites)
        table = after.links
        rows = range(len(table))
        a, b, holders = (
            table.effective(field).value.decode(rows)
            for field in ("end_a", "end_b", "held_by")
        )
        used: dict[str, dict[str, set[str]]] = {}
        site_of = {device: site for site, group in devices.items() for device in group}
        for row, holder in enumerate(holders):
            pair = cast(_Ends, (a[row], b[row]))
            if holder == -1 or not all(device in site_of for device in pair):
                continue
            if site_of[pair[0]] == site_of[pair[1]]:
                continue
            link = used.setdefault(table.addresses[cast(int, holder)], {})
            for device in pair:
                link.setdefault(site_of[device], set()).add(device)
        single = {
            name: found
            for name, link in used.items()
            if (
                found := {
                    site: min(group)
                    for site, group in link.items()
                    if len(group) == 1 < len(devices[site])
                }
            )
        }
        return {"single_device_links": single} if single else {}


wiring: Step = _WiringStep(
    _wire,
    reads=("network.nodes",),
    writes=("network.nodes", "network.links", "components", "blueprints", "demands"),
)
