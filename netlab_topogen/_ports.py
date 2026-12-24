"""Write the physical circuits and line cards of an equipped network."""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from fractions import Fraction
from math import ceil, isfinite
from typing import cast
from urllib.parse import quote

from netlab_model import (
    Absent,
    Index,
    Model,
    Refused,
    State,
    build_model,
    installed_equipment,
    model_document,
    resolved_network,
    select,
)

from ._equipment import _site_wires
from ._numeric import decimal
from ._recipe import Step
from ._sizing import _CORRIDOR

_Document = dict[str, object]
_KeyPath = tuple[str | int | float | Index, ...]
_Ends = tuple[str, str]


def _children(physical: _Document, address: str) -> _Document:
    for part in address.split("/"):
        record = cast(_Document, physical.setdefault(part, {}))
        physical = cast(_Document, record.setdefault("physical", {}))
    return physical


def _insert(children: _Document, name: str, record: _Document, holder: str) -> None:
    if name in children:
        raise ValueError(f"generated physical element already exists: {holder}/{name}")
    children[name] = record


def _inside(place: str, outer: str) -> bool:
    return place == outer or place.startswith(outer + "/")


def _aligned(places: _Ends, ends: _Ends) -> _Ends:
    swapped = (ends[1], ends[0])
    for candidate in (ends, swapped):
        if all(
            _inside(place, end) for place, end in zip(places, candidate, strict=True)
        ):
            return candidate

    def fits(a: str, b: str) -> bool:
        return _inside(a, b) or _inside(b, a)

    return ends if fits(places[0], ends[0]) and fits(places[1], ends[1]) else swapped


def _component_limit(declared: object, component: str, field: str) -> int | None:
    if isinstance(declared, Absent):
        return None
    if isinstance(declared, (int, float, Fraction)) and not isinstance(declared, bool):
        finite = not isinstance(declared, float) or isfinite(declared)
        if finite and declared >= 0 and declared == int(declared):
            return int(declared)
    raise ValueError(
        f"component {component!r} needs a nonnegative integer attrs.{field}"
    )


def _check_fit(
    model: Model,
    generated: Mapping[tuple[int, str], int],
    layouts: Mapping[str, int],
) -> None:
    equipment = installed_equipment(model)
    platforms = {use.node: use for use in equipment if use.link is None}
    if not platforms:
        return
    components, nodes = model.components, model.nodes
    budgets = components.effective("attrs.ports").value.decode(range(len(components)))
    slots = components.effective("attrs.slots").value.decode(range(len(components)))
    occupied: dict[tuple[int, str], int | Fraction] = dict(generated)
    for optic in equipment:
        if optic.link is None or optic.node not in platforms:
            continue
        name = components.addresses[optic.component]
        sockets = _component_limit(budgets[optic.component], name, "ports")
        end = optic.link, nodes.addresses[optic.node]
        # A site wire's generated ports and optics use the same sockets.
        occupied[end] = max(
            optic.count * (1 if sockets is None else sockets), occupied.get(end, 0)
        )

    needed: dict[str, Fraction] = defaultdict(Fraction)
    for (_, device), count in occupied.items():
        needed[device] += count
    for node, spec in platforms.items():
        device = nodes.addresses[node]
        count = needed[device]
        platform = components.addresses[spec.component]
        limits: list[int] = []
        if (
            declared := _component_limit(budgets[spec.component], platform, "ports")
        ) is not None:
            limits.append(declared)
        slot_limit = _component_limit(slots[spec.component], platform, "slots")
        if slot_limit is not None and platform in layouts:
            limits.append(slot_limit * layouts[platform])
        if limits and count > (available := min(limits) * spec.count):
            raise ValueError(
                f"device {device!r} needs {count} ports, but platform {platform!r} "
                f"has {available} available"
            )


def _via_paths(model: Model, remove_rows: set[int]) -> dict[_KeyPath, str]:
    links = model.links
    source = links.effective("via").places
    paths: dict[_KeyPath, str] = {}
    for row in sorted(remove_rows):
        code = int(source.places[row])
        if code >= 0:
            for mark in source.pool[code]:
                paths.setdefault(model.place(mark).key_path, links.identity(row))
    if paths:
        for row in range(len(links)):
            code = int(source.places[row])
            if (
                row not in remove_rows
                and code >= 0
                and any(
                    model.place(mark).key_path in paths for mark in source.pool[code]
                )
            ):
                raise ValueError(
                    f"wire {links.identity(row)!r}: via shares a declaration with a port wire"
                )
    return paths


def _remove_via(
    document: _Document, paths: Mapping[_KeyPath, str]
) -> list[tuple[int, _Document]]:
    rules = cast(list[_Document], document.get("rules", []))
    emptied: set[int] = set()
    for path, identity in paths.items():
        if path[:2] == ("network", "links") and path[-1] == "via":
            record = document
            for key in path[:-1]:
                record = cast(_Document, record[cast(str, key)])
            del record["via"]
        elif (
            len(path) == 4
            and path[0] == "rules"
            and isinstance(index := path[1], Index)
            and path[2:] == ("set", "via")
        ):
            settings = cast(_Document, rules[index.position]["set"])
            del settings["via"]
            if not settings:
                emptied.add(index.position)
        else:
            raise ValueError(
                f"wire {identity!r}: write via under network.links or in a top-level link rule, "
                "not inside a node or blueprint"
            )
    return [(i, rule) for i, rule in enumerate(rules) if i not in emptied]


def _wire_rule(name: str, a: str, b: str, settings: _Document) -> _Document:
    return {"links": f"/{name}", "match": {"ends": [f"/{a}", f"/{b}"]}, "set": settings}


def _reads_carrier(
    value: object, variables: Mapping[str, object], *, match: bool = False
) -> bool:
    if isinstance(value, str) and value.startswith("$"):
        return _reads_carrier(variables.get(value[1:]), variables, match=match)
    if isinstance(value, list):
        return any(_reads_carrier(item, variables, match=match) for item in value)
    if not isinstance(value, Mapping):
        return False
    if match:
        return any(key == "via" or key.startswith("via.") for key in value)
    return _reads_carrier(value.get("links"), variables) or _reads_carrier(
        value.get("match"), variables, match=True
    )


def _assignment_places(model: Model, field: str, row: int) -> Iterator[int]:
    column = model.links.get_column(field)
    if column is not None and column.state[row] != State.STATED:
        return
    fact = model.links.effective_at(field, row)
    if fact is None:
        return
    value, places = fact
    yield from places
    # Open attr maps keep the contributing rule on each leaf, not the map.
    if (field == "attrs" or field.startswith("attrs.")) and isinstance(value, Mapping):
        for key in value:
            yield from _assignment_places(model, f"{field}.{key}", row)


def _carrier_rules(document: _Document) -> set[int]:
    variables = cast(Mapping[str, object], document.get("vars", {}))
    return {
        position
        for position, rule in enumerate(
            cast(list[_Document], document.get("rules", []))
        )
        if "links" in rule and _reads_carrier(rule, variables)
    }


def _bind_named(value: object, variables: Mapping[str, object]) -> object:
    if isinstance(value, str) and value.startswith("$") and value[1:] in variables:
        return _bind_named(variables[value[1:]], variables)
    if isinstance(value, Mapping):
        return {key: _bind_named(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_bind_named(item, variables) for item in value]
    return value


def _carrier_refusal(position: int, affected: Sequence[str]) -> ValueError:
    wires = ", ".join(map(repr, affected))
    return ValueError(
        f"rules[{position}] matches via on rewritten wires {wires}. "
        "Write those wires' capacity and metric explicitly, or select them another way."
    )


def _refuse_carrier_rules(
    document: _Document,
    model: Model,
    rewritten: set[int],
    positions: set[int] | Mapping[int, int],
) -> None:
    rules = cast(list[_Document], document.get("rules", []))
    variables = cast(Mapping[str, object], document.get("vars", {}))
    for position in sorted(positions):
        rule = rules[position]
        origin = ("rules", Index(position))
        fields = cast(_Document, rule["set"])
        affected = {
            row
            for row in rewritten
            if any(
                model.place(mark).key_path[:2] == origin
                for field in fields
                for mark in _assignment_places(model, field, row)
            )
        }
        if "expand" not in rule:
            # Selection also covers a rule that writes no facts. Bound
            # selectors are checked through the native assignment places.
            selector = {key: rule[key] for key in ("links", "match") if key in rule}
            try:
                selected = select(model, _bind_named(selector, variables))
            except Refused:
                pass
            else:
                affected.update(rewritten.intersection(selected.rows))
        if affected:
            original = position if isinstance(positions, set) else positions[position]
            raise _carrier_refusal(
                original, [model.links.identity(row) for row in sorted(affected)]
            )


def _build_proposal(
    document: _Document, rewritten: set[str], positions: Mapping[int, int]
) -> Model:
    try:
        return build_model(document)
    except Refused as error:
        # A newly selected rule can conflict with existing facts before
        # there is a model to inspect. Use the module's located conflict.
        affected: dict[int, set[str]] = defaultdict(set)
        for issue in error.refusals:
            wires = rewritten.intersection(issue.elements)
            if wires:
                for place in issue.places:
                    path = place.key_path
                    if (
                        path[:1] == ("rules",)
                        and isinstance(index := path[1], Index)
                        and index.position in positions
                    ):
                        affected[positions[index.position]].update(wires)
        if affected:
            original = min(affected)
            raise _carrier_refusal(original, sorted(affected[original])) from error
        error.add_note("ports must preserve healthy wire capacities and metrics")
        raise


def _healthy_fields(model: Model) -> dict[str, tuple[Fraction, ...]]:
    network = resolved_network(model)
    fields = (
        network.capacity.from_a,
        network.capacity.from_b,
        network.metric.from_a,
        network.metric.from_b,
    )
    return dict(
        zip(
            (model.links.identity(int(row)) for row in network.link_rows),
            zip(*(map(decimal, column.values()) for column in fields), strict=True),
            strict=True,
        )
    )


def _check_healthy(before: Model, after: Model) -> None:
    old, new = _healthy_fields(before), _healthy_fields(after)
    if different := old.keys() ^ new.keys():
        raise ValueError(
            f"wire {min(different)!r}: adding ports would change the healthy network"
        )
    for identity, values in old.items():
        for field, first in (("capacity", 0), ("metric", 2)):
            initial = values[first : first + 2]
            current = new[identity][first : first + 2]
            if initial != current:
                raise ValueError(
                    f"wire {identity!r}: adding ports would change healthy {field} "
                    f"from {initial} to {current}"
                )


def _place_ports(
    model: Model,
    /,
    *,
    port_size: int | float = 800,
    ports_per_card: dict[str, int] | None = None,
) -> Model:
    if (
        type(port_size) not in (int, float)
        or (isinstance(port_size, float) and not isfinite(port_size))
        or port_size <= 0
    ):
        raise ValueError("port_size must be finite and positive")
    layouts = {} if ports_per_card is None else ports_per_card
    if not isinstance(layouts, dict) or any(
        not isinstance(platform, str)
        or not platform.strip()
        or type(size) is not int
        or size <= 0
        for platform, size in layouts.items()
    ):
        raise ValueError("ports_per_card must map platform names to positive integers")

    links, places, nodes = model.links, model.physical, model.nodes
    installed = installed_equipment(model) if layouts else ()
    platforms = {
        nodes.addresses[use.node]: model.components.addresses[use.component]
        for use in installed
        if use.link is None
    }
    if unused := layouts.keys() - set(platforms.values()):
        raise ValueError(f"ports_per_card has no installed platforms: {sorted(unused)}")
    size = decimal(port_size)
    wires = sorted(
        (
            (row, name, a, b, ceil(rate / size))
            for row, name, a, b, rate in _site_wires(model)
        ),
        key=lambda wire: (wire[1], *sorted(wire[2:4])),
    )
    if not wires:
        _check_fit(model, {}, layouts)
        return model
    location = dict(
        zip(
            nodes.addresses,
            nodes.effective("location").value.decode(range(len(nodes))),
            strict=True,
        )
    )
    named_via = links.relation("via")
    route_ends = places.effective("ends").value
    kinds = links.effective("attrs.kind").value
    carrier_kinds = places.effective("attrs.kind").value
    forwards = links.column("forwards")
    held_by = links.column("held_by")
    touched: set[int] = set()
    remove_rows: set[int] = set()
    assignments = []

    for row, name, a, b, count in wires:
        targets = named_via.targets_at(row)
        circuits = links.circuit_carriers(row)
        if count and not circuits and not len(targets):
            top = row
            while (holder := cast(int, held_by.value_at(top))) != -1:
                top = holder
            raise ValueError(
                f"link {links.addresses[top]!r} has no route: write `via` with the "
                "cable or corridor it runs over"
            )
        if circuits:
            raise ValueError(
                f"wire {links.identity(row)!r}: ports require one bare carrier in via"
            )
        if not len(targets):
            continue
        if not count:
            # Remove the bare reference only if other wires add ports to its carrier.
            continue
        carrier_row = int(targets[0])
        carrier = places.addresses[carrier_row]
        kind = "lh_port" if kinds.value_at(row) == _CORRIDOR else "port"
        if kind == "port" and (
            carrier_kinds.state[carrier_row] != State.STATED
            or carrier_kinds.value_at(carrier_row) != "metro_cable"
        ):
            raise ValueError(
                f"wire {links.identity(row)!r}: {carrier!r} must be a metro cable"
            )
        touched.add(carrier_row)
        remove_rows.add(row)
        device_places = cast(_Ends, (location[a], location[b]))
        end_a, end_b = _aligned(
            device_places, cast(_Ends, route_ends.value_at(carrier_row))
        )
        for node, place, end in zip((a, b), device_places, (end_a, end_b), strict=True):
            if end != place and _inside(end, place):
                raise ValueError(
                    f"device {node!r} at {place!r}: carrier {carrier!r} ends at the finer place {end!r}. "
                    f"Locate the device at {end!r}"
                )
        assignments.append(
            (name, a, b, count, carrier, kind, device_places, (end_a, end_b))
        )

    if not touched:
        _check_fit(model, {}, layouts)
        return model
    zero_rows = {row for row, _, _, _, count in wires if not count}
    runs_over = links.relation("runs_over")
    for row in range(len(links)):
        if row not in remove_rows and touched.intersection(runs_over.targets_at(row)):
            if forwards.value_at(row) and row not in zero_rows:
                raise ValueError(
                    f"wire {links.identity(row)!r}: shares a carrier without a port assignment"
                )
            remove_rows.add(row)

    proposed = cast(_Document, model_document(model))
    positions = _carrier_rules(proposed)
    _refuse_carrier_rules(proposed, model, remove_rows, positions)
    rewritten = {links.identity(row) for row in remove_rows}
    kept = _remove_via(proposed, _via_paths(model, remove_rows))
    proposed_positions = {
        row: original for row, (original, _) in enumerate(kept) if original in positions
    }
    rules = [rule for _, rule in kept]
    card_size = {
        node: layouts[component]
        for node, component in platforms.items()
        if component in layouts
    }
    used: dict[str, int] = defaultdict(int)
    physical = cast(_Document, proposed["physical"])

    def port_end(node: str, place: str, end: str) -> str:
        if node not in card_size:
            return end
        card, position = divmod(used[node], card_size[node])
        used[node] += 1
        name = f"card:{quote(node, safe='')}:{card + 1}"
        if position == 0:
            _insert(_children(physical, place), name, {"attrs.kind": "card"}, place)
        return f"{place}/{name}"

    for name, a, b, count, carrier, kind, device_places, (end_a, end_b) in assignments:
        children = _children(physical, carrier)
        stem = ":".join(quote(part, safe="") for part in (name, *sorted((a, b))))
        circuits = {}
        for i in range(1, count + 1):
            port = f"port:{stem}:{i}"
            ends = [
                f"/{port_end(a, device_places[0], end_a)}",
                f"/{port_end(b, device_places[1], end_b)}",
            ]
            _insert(children, port, {"ends": ends, "attrs.kind": kind}, carrier)
            circuits[f"/{carrier}/{port}"] = 1
        rules.append(_wire_rule(name, a, b, {"via": circuits}))
    proposed["rules"] = rules
    after = _build_proposal(proposed, rewritten, proposed_positions)
    if proposed_positions:
        after_rows = {
            row
            for row in range(len(after.links))
            if after.links.identity(row) in rewritten
        }
        _refuse_carrier_rules(proposed, after, after_rows, proposed_positions)
    _check_healthy(model, after)
    wired_rows = after.links.link_rows((name, a, b) for name, a, b, *_ in assignments)
    generated = {
        (int(row), device): count
        for row, (_, a, b, count, *_) in zip(wired_rows, assignments, strict=True)
        for device in (a, b)
    }
    _check_fit(after, generated, layouts)
    return after


ports = Step(
    _place_ports,
    reads=("physical", "network.nodes"),
    writes=("physical", "network.links", "rules"),
)
