"""Fit platforms and optics to a wired model."""

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from fractions import Fraction
from itertools import product
from math import ceil, isfinite
from typing import cast

from netlab_model import (
    Absent,
    Index,
    Model,
    Number,
    build_model,
    installed_equipment,
    model_document,
)

from ._numeric import decimal
from ._recipe import Step, StepRecord, _StepAnswer
from ._roles import role_optics
from ._sizing import _KINDS
from ._wiring import _literal_address

_Document = dict[str, object]
_KeyPath = tuple[str | int | float | Index, ...]
_Ends = tuple[str, str]
# Where a record states an optic: under a key of `hardware`, or for a position of `ends`.
_Slot = str | int
# The address of a wire, its two devices and the value of one field of it.
_WireFact = tuple[str, str, str, _Document]
# The number of a copy or its variable, as in `leaf[3]` and `leaf[$i]`.
_COPY = re.compile(r"\[[^\]]*\]")
_VARIABLE = re.compile(r"\$([^/\[\]]+)")


def _assignments(value: dict[str, str] | None, name: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or any(
        not isinstance(item, str) or not item.strip()
        for pair in value.items()
        for item in pair
    ):
        raise ValueError(f"{name} must map nonempty names to component names")
    return value


def _allows_unused(unused_names: str) -> bool:
    if unused_names not in ("refuse", "allow"):
        raise ValueError(
            f"unused_names must be 'refuse' or 'allow', got {unused_names!r}"
        )
    return unused_names == "allow"


def _bind_named(value: object, variables: Mapping[str, object]) -> object:
    if isinstance(value, str) and value.startswith("$") and value[1:] in variables:
        return variables[value[1:]]
    if isinstance(value, Mapping):
        return {key: _bind_named(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_bind_named(item, variables) for item in value]
    return value


def _device_roles(model: Model) -> dict[str, str]:
    nodes = model.nodes
    roles = nodes.effective("attrs.role").value.decode(range(len(nodes)))
    return {
        name: role
        for name, role in zip(nodes.addresses, roles, strict=True)
        if isinstance(role, str) and role
    }


def _unused_names(
    model: Model,
    roles: Mapping[str, str],
    platforms: Mapping[str, str],
    optics: Mapping[tuple[str, str], str],
    fabric: Mapping[tuple[str, str], str],
) -> dict[str, list[str]]:
    """The names in each map that match nothing in the model."""
    nodes = model.nodes
    leaves = nodes.effective("is_leaf").value.decode(range(len(nodes)))
    devices = zip(nodes.addresses, leaves, strict=True)
    unused = {
        "platforms": set(platforms) - {roles.get(n) for n, leaf in devices if leaf}
    }
    for option, pairs, kinds in (
        ("optics", optics, _KINDS),
        ("fabric_optics", fabric, ("fabric",)),
    ):
        found = set()
        for _, _, a, b, _ in _site_wires(model, kinds) if pairs else ():
            found |= {(roles.get(a), roles.get(b)), (roles.get(b), roles.get(a))}
        unused[option] = {f"{a}->{b}" for a, b in pairs.keys() - found}
    return {option: sorted(names) for option, names in unused.items() if names}


def _append_rules(document: _Document, rules: Iterable[_Document]) -> None:
    if added := list(rules):
        document["rules"] = [*cast(list[object], document.get("rules", [])), *added]


def _literal_record(document: _Document, path: Iterable[object]) -> _Document | None:
    """The record at these keys, or None if a variable stands on the way to it."""
    record: object = document
    for key in path:
        position = key.position if isinstance(key, Index) else key
        try:
            record = cast(dict, record)[position]
        except (KeyError, IndexError, TypeError):
            return None
    return cast(_Document, record) if isinstance(record, dict) else None


def _node_path(document: _Document, address: str) -> tuple[str, ...] | None:
    """The keys under which a record can add to this node and to like ones beside it.

    A step of the address that has a record of its own, such as `pop[1]`, keeps its
    index. The others take the name of their family, as `leaf` for `leaf[3]`. None if
    a record or a table on the way is not written there but read from a variable.
    """
    record: object = document["network"]
    path = []
    for part in address.split("/"):
        children = record.get("nodes", {}) if isinstance(record, dict) else None
        if not isinstance(children, dict):
            return None
        key = part if part in children else _COPY.sub("", part)
        record = children.get(key, {})
        path.append(key)
    return tuple(path) if isinstance(record, dict) else None


def _node_paths(address: str) -> Iterator[tuple[str, ...]]:
    """Every such path that reaches this node."""
    return product(*({part, _COPY.sub("", part)} for part in address.split("/")))


def _platform(component: str) -> _Document:
    return {"component": component, "count": 1}


def _platform_rule(nodes: list[object], component: str) -> _Document:
    return {"nodes": nodes, "set": {"hardware": _platform(component)}}


def _state_platforms(
    model: Model,
    document: _Document,
    roles: Mapping[str, str],
    platforms: Mapping[str, str],
) -> None:
    """Give each leaf device the platform of its role.

    The record of the site states it once for the like devices of the site, if they
    have no hardware from anywhere else. The others get a rule for each platform.
    What the record or such a rule says in these words is not written again.
    """
    nodes = model.nodes
    rows = range(len(nodes))
    groups: dict[tuple[str, ...], list[tuple[str, str]]] = defaultdict(list)
    ruled: dict[str, list[str]] = defaultdict(list)
    present: dict[str, set[object]] = {name: set() for name in platforms.values()}
    for rule in cast(list[object], document.get("rules", [])):
        if isinstance(rule, dict) and isinstance(rule.get("nodes"), list):
            names = [name for name in rule["nodes"] if isinstance(name, str)]
            for component, named in present.items():
                if rule == _platform_rule(rule["nodes"], component):
                    named.update(names)
    for node, leaf, hardware in zip(
        nodes.addresses,
        nodes.effective("is_leaf").value.decode(rows),
        nodes.column("hardware").decode(rows),
        strict=True,
    ):
        component = platforms.get(roles.get(node, ""))
        if not leaf or component is None:
            continue
        if f"/{node}" in present[component]:
            continue
        path = _node_path(document, node)
        if path is not None and isinstance(hardware, Mapping):
            keys = [key for part in path for key in ("nodes", part)]
            record = _literal_record(document, ("network", *keys))
            if record and record.get("hardware") == _platform(component):
                continue
            path = None
        if path is None:
            ruled[component].append(node)
        else:
            groups[path].append((node, component))
    reached = Counter(
        path for node in nodes.addresses for path in _node_paths(node) if path in groups
    )
    for path, devices in groups.items():
        components = {component for _, component in devices}
        if len(components) > 1 or reached[path] != len(devices):
            for node, component in devices:
                ruled[component].append(node)
            continue
        record = cast(_Document, document["network"])
        for key in path:
            children = cast(_Document, record.setdefault("nodes", {}))
            record = cast(_Document, children.setdefault(key, {}))
        record["hardware"] = _platform(components.pop())
    _append_rules(
        document,
        (
            _platform_rule([f"/{node}" for node in names], component)
            for component, names in ruled.items()
        ),
    )


def _site_wires(
    model: Model, kinds: Collection[str] = _KINDS
) -> Iterator[tuple[int, str, str, str, Fraction]]:
    links = model.links
    rows = range(len(links))
    cols = ("attrs.kind", "forwards", "end_a", "end_b", "capacity")
    for row, (name, kind, forwards, a, b, capacity) in enumerate(
        zip(
            links.addresses,
            *(links.effective(col).value.decode(rows) for col in cols),
            strict=True,
        )
    ):
        if not forwards or kind not in kinds:
            continue
        # A full-duplex optic at either end carries the larger direction.
        rate = (
            max(map(decimal, cast(Mapping[str, Number], capacity).values()))
            if isinstance(capacity, Mapping)
            else decimal(cast(Number, capacity))
        )
        yield row, name, cast(str, a), cast(str, b), rate


def _check_zero_wires(model: Model) -> None:
    zeroes = {row for row, _, _, _, rate in _site_wires(model) if not rate}
    if not zeroes:
        return
    for use in installed_equipment(model):
        if (row := use.link) is not None and row in zeroes:
            raise ValueError(
                f"wire {model.links.identity(row)!r}: zero capacity conflicts with "
                f"optic hardware at {model.nodes.addresses[use.node]!r}"
            )


def _optic_sizes(model: Model) -> dict[str, object]:
    table = model.components
    sizes = table.effective("attrs.capacity").value
    return dict(zip(table.addresses, sizes.decode(range(len(table))), strict=True))


def _optic(
    wire: str, node: str, component: str, rate: Fraction, sizes: Mapping[str, object]
) -> _Document:
    size = sizes[component]
    if (
        not isinstance(size, (int, float, Fraction))
        or isinstance(size, bool)
        or (isinstance(size, float) and not isfinite(size))
        or size <= 0
    ):
        raise ValueError(
            f"wire {wire!r}: optic {component!r} at {node!r} "
            "needs a finite positive attrs.capacity"
        )
    return {"component": component, "count": ceil(rate / decimal(size))}


def _wire_rule(name: str, a: str, b: str, settings: _Document) -> _Document:
    return {"links": f"/{name}", "match": {"ends": [f"/{a}", f"/{b}"]}, "set": settings}


def _own_record(document: _Document, name: str, ends: _Ends) -> _Document | None:
    """The record under `network.links` that makes this wire and no other."""
    path = [key for part in name.split("/") for key in ("links", part)]
    record = _literal_record(document, ("network", *path))
    if record is None or "[" in name or "blueprint" in record:
        return None
    written = record.get("ends")
    names = map(_literal_address, written) if isinstance(written, list) else ()
    if {address and address.removeprefix("/") for address in names} != set(ends):
        return None
    return record


def _state_facts(
    document: _Document,
    field: str,
    wires: Iterable[_WireFact],
    known: Collection[str] = (),
) -> None:
    """Write a field of single wires, each in the record of its wire.

    A wire that shares its record with others gets a rule of its own. So does one in
    `known`: it has the field already, and the model compares both statements. What the
    record or a rule says in these words is not written again.
    """
    present = defaultdict(list)
    for rule in cast(list[object], document.get("rules", [])):
        if isinstance(rule, dict) and isinstance(rule.get("links"), str):
            present[rule["links"]].append(rule)
    rules = []
    for name, a, b, value in wires:
        record = _own_record(document, name, (a, b))
        if record is not None and record.get(field) == value:
            continue
        if record is None or name in known or field in record:
            rule = _wire_rule(name, a, b, {field: value})
            if rule not in present[rule["links"]]:
                rules.append(rule)
        else:
            record[field] = value
    _append_rules(document, rules)


def _equipped_links(model: Model) -> set[str]:
    """The links that state any hardware, wherever it is written."""
    links = model.links
    values = links.column("hardware").decode(range(len(links)))
    return {
        name
        for name, value in zip(links.addresses, values, strict=True)
        if isinstance(value, Mapping)
    }


def _wire_optics(
    model: Model,
    roles: Mapping[str, str],
    optics: Mapping[tuple[str, str], str],
) -> list[_WireFact]:
    if not optics:
        return []
    sizes = _optic_sizes(model)
    wires: list[_WireFact] = []
    for _, name, a, b, rate in _site_wires(model):
        if not rate:
            continue
        hardware: _Document = {}
        for local, peer in ((a, b), (b, a)):
            local_role, peer_role = roles.get(local), roles.get(peer)
            if local_role is None or peer_role is None:
                missing = local if local_role is None else peer
                raise ValueError(f"wire {name!r}: device {missing!r} has no role")
            component = optics.get((local_role, peer_role))
            if component is None:
                raise ValueError(
                    f"wire {name!r}: no optic mapping for {local_role + '->' + peer_role!r} "
                    f"at {local!r}"
                )
            hardware[f"/{local}"] = _optic(name, local, component, rate, sizes)
        wires.append((name, a, b, hardware))
    return wires


def _bound_steps(address: str, variables: Mapping[str, object]) -> str:
    """Fill the steps of an address that `vars` names, as in `$site/leaf`."""
    return _VARIABLE.sub(lambda m: str(variables.get(m[1], m[0])), address)


def _read(value: object, variables: Mapping[str, object]) -> object:
    """The value itself, or that of the variable which stands for the whole of it."""
    if isinstance(value, str) and value[:1] == "$":
        return variables.get(value[1:], value)
    return value


def _end_positions(model: Model, row: int, side: str) -> tuple[int, ...]:
    """Where `ends` of a link has this end.

    In `[r, r]` both names stand for both ends, and the model gives no position.
    """
    fact = model.links.effective_at(side, row)
    last = model.place(fact[1][0]).key_path[-1] if fact and fact[1] else None
    return (last.position,) if isinstance(last, Index) else (0, 1)


def _end_name(
    record: _Document, position: int, variables: Mapping[str, object]
) -> str | None:
    """What the record of a link calls one of its ends, if that can be a key."""
    ends = _read(record["ends"], variables)
    if not isinstance(ends, list) or position >= len(ends):
        return None
    value = _read(ends[position], variables)
    return ends[position] if isinstance(value, str) else _literal_address(value)


def _shares_optics(written: object) -> bool:
    return not isinstance(written, dict) or "component" in written


def _optic_slots(
    model: Model,
    row: int,
    ends: _Ends,
    record: _Document,
    variables: Mapping[str, object],
) -> dict[str, list[_Slot]]:
    """Where the record of a link states or can state the optics of each end.

    An optic for both ends has the positions of `ends`. Optics by end have keys, and
    the model says which end a key means. An end without a place has no optics yet,
    and the record has no name for it.
    """
    written = _read(record["hardware"], variables)
    slots: dict[str, list[_Slot]] = {end: [] for end in ends}
    if not _shares_optics(written):
        for key in cast(_Document, written):
            named = model.links.end_rows(row, _bound_steps(key, variables))
            for node in model.nodes.address(named):
                slots[node].append(key)
    for end, side in zip(ends, ("end_a", "end_b"), strict=True):
        if slots[end]:
            continue
        positions = _end_positions(model, row, side)
        if _shares_optics(written):
            slots[end] = [*positions]
        elif (name := _end_name(record, positions[0], variables)) is not None:
            slots[end] = [name]
    return slots


def _replace_optics(
    wire: str,
    record: _Document,
    new: Mapping[_Slot, _Document],
    variables: Mapping[str, object],
) -> None:
    """Write new optics by end. The other end keeps what its record says, word for word."""
    whole = record["hardware"]
    written = _read(whole, variables)
    if not _shares_optics(written):
        record["hardware"] = {**cast(_Document, written), **new}
        return
    first, second = (new.get(position, whole) for position in (0, 1))
    if first == second:
        record["hardware"] = first
        return
    names = [_end_name(record, position, variables) for position in (0, 1)]
    if None in names:
        raise _unplaced_optics(wire)
    record["hardware"] = dict(zip(names, (first, second), strict=True))


def _unplaced_optics(wire: str) -> ValueError:
    return ValueError(
        f"wire {wire!r}: fabric_optics replaces only optics that the link itself "
        "states beside its ends, one for both or one under the name of each end"
    )


def _shared_optics(wire: str) -> ValueError:
    return ValueError(
        f"wire {wire!r}: the design states these optics once for several ends, and "
        "fabric_optics needs different ones there. State the links separately"
    )


def _link_optics(model: Model) -> dict[tuple[int, int], _Document]:
    names = model.components.addresses
    return {
        (use.link, use.node): {"component": names[use.component], "count": use.count}
        for use in installed_equipment(model)
        if use.link is not None
    }


def _refit_fabric(
    model: Model,
    roles: Mapping[str, str],
    optics: Mapping[tuple[str, str], str],
) -> Model:
    if not optics:
        return model
    sizes = _optic_sizes(model)
    table = model.links
    node_rows = {name: row for row, name in enumerate(model.nodes.addresses)}
    installed = _link_optics(model)
    expected = dict(installed)
    bare: list[_WireFact] = []
    document = cast(_Document, model_document(model))
    variables = cast(Mapping[str, object], document.get("vars", {}))
    # Every copy of a site design shares the declarations of its links.
    stated: dict[_KeyPath, tuple[str, _Document, dict[_Slot, _Document]]] = {}
    for row, name, a, b, rate in _site_wires(model, ("fabric",)):
        if not rate:
            continue
        a_role, b_role = roles.get(a, ""), roles.get(b, "")
        part_a, part_b = optics.get((a_role, b_role)), optics.get((b_role, a_role))
        by_end = {
            end: _optic(name, end, part, rate, sizes)
            for end, part in ((a, part_a), (b, part_b))
            if part is not None
        }
        new = {
            end: use
            for end, use in by_end.items()
            if installed.get((row, node_rows[end])) != use
        }
        if not new:
            continue
        expected.update({(row, node_rows[end]): use for end, use in new.items()})
        fact = table.effective_at("hardware", row)
        if fact is None:
            bare.append((name, a, b, {f"/{end}": use for end, use in new.items()}))
            continue
        path = model.place(fact[1][0]).key_path
        record = _literal_record(document, path[:-1]) or {}
        if len(fact[1]) != 1 or path[-1] != "hardware" or "ends" not in record:
            raise _unplaced_optics(name)
        slots = _optic_slots(model, row, (a, b), record, variables)
        noted = stated.setdefault(path, (name, record, {}))[2]
        for end, use in new.items():
            if not slots[end]:
                raise _unplaced_optics(name)
            if any(noted.setdefault(slot, use) != use for slot in slots[end]):
                raise _shared_optics(name)
    if expected == installed:
        return model
    for name, record, noted in stated.values():
        _replace_optics(name, record, noted, variables)
    _state_facts(document, "hardware", bare)
    refitted = build_model(document)
    # A declaration can reach links that the map does not name.
    actual = _link_optics(refitted)
    for end in expected.keys() | actual.keys():
        if expected.get(end) != actual.get(end):
            raise _shared_optics(table.addresses[end[0]])
    return refitted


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


def _port_uses(
    model: Model, occupied: Mapping[tuple[int, str], int | Fraction], device: str
) -> str:
    """The links with ports on this device, the ones with the most ports first."""
    held_by = model.links.column("held_by")
    uses: dict[str, Fraction] = defaultdict(Fraction)
    for (row, node), count in occupied.items():
        if node == device and count:
            top = row
            while (holder := cast(int, held_by.value_at(top))) != -1:
                top = holder
            uses[model.links.addresses[top]] += count
    ranked = sorted(uses.items(), key=lambda use: (-use[1], use[0]))
    return ", ".join(f"{name!r} {count}" for name, count in ranked)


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
        if platform in layouts:
            slot_limit = _component_limit(slots[spec.component], platform, "slots")
            if slot_limit is not None:
                limits.append(slot_limit * layouts[platform])
        if limits and count > (available := min(limits) * spec.count):
            uses = _port_uses(model, occupied, device)
            raise ValueError(
                f"device {device!r} needs {count} ports, but platform {platform!r} "
                f"has {available} available. Links and their ports here: {uses}. Choose a "
                "larger platform, wire more devices, or end a wire between sites on "
                "another device."
            )


_NOTHING = {
    "platforms": "devices for roles",
    "optics": "site wires for role pairs",
    "fabric_optics": "fabric links for role pairs",
}


def _equip(
    model: Model,
    /,
    *,
    platforms: dict[str, str] | None = None,
    optics: dict[str, str] | None = None,
    fabric_optics: dict[str, str] | None = None,
    unused_names: str = "refuse",
) -> Model:
    """Assign platforms by device role and fit optics by the roles at both ends.

    `optics` applies to site wires. `fabric_optics` replaces optics inside sites.
    """
    allow_unused = _allows_unused(unused_names)
    platforms = _assignments(platforms, "platforms")
    pairs = role_optics(_assignments(optics, "optics"))
    fabric = role_optics(_assignments(fabric_optics, "fabric_optics"))
    components = set(model.components.addresses)
    named = {*platforms.values(), *pairs.values(), *fabric.values()}
    if unknown := named - components:
        raise ValueError(f"unknown components: {sorted(unknown)}")
    roles = _device_roles(model)
    wires = _wire_optics(model, roles, pairs)
    if not allow_unused:
        for option, names in _unused_names(
            model, roles, platforms, pairs, fabric
        ).items():
            raise ValueError(f"{option} has no {_NOTHING[option]}: {names}")
    if platforms or wires:
        document = cast(_Document, model_document(model))
        _state_platforms(model, document, roles, platforms)
        _state_facts(document, "hardware", wires, _equipped_links(model))
        model = build_model(document)
    model = _refit_fabric(model, roles, fabric)
    _check_zero_wires(model)
    _check_fit(model, {}, {})
    return model


class _EquipmentStep(Step):
    def _answer(
        self,
        before: Model,
        after: Model,
        record: Sequence[StepRecord],
        parameters: Mapping[str, object],
    ) -> _StepAnswer:
        # Without `allow` the step has refused every such name.
        if parameters.get("unused_names") != "allow":
            return {}
        platforms, optics, fabric = (
            cast(dict[str, str], parameters.get(option) or {}) for option in _NOTHING
        )
        unused = _unused_names(
            before,
            _device_roles(before),
            platforms,
            role_optics(optics),
            role_optics(fabric),
        )
        return {"unused_names": unused} if unused else {}


equipment: Step = _EquipmentStep(
    _equip,
    reads=("network.nodes", "components"),
    writes=("rules", "blueprints", "network.nodes", "network.links"),
)
