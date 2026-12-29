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
from ._recipe import Step, StepRecord, _same, _StepAnswer
from ._roles import role_optics
from ._sizing import _KINDS
from ._wiring import _literal_address

_Document = dict[str, object]
_KeyPath = tuple[str | int | float | Index, ...]
_LINK_FIELDS = ("hardware", "ends")
_Ends = tuple[str, str]
_EndOptics = tuple[_Document | None, _Document | None]
# The address of a wire, its two devices and the facts to state on it.
_WireFacts = tuple[str, str, str, _Document]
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


def _node_path(document: _Document, address: str) -> tuple[str, ...]:
    """The keys under which a record can add to this node and to like ones beside it.

    A step of the address that has a record of its own, such as `pop[1]`, keeps its
    index. The others take the name of their family, as `leaf` for `leaf[3]`.
    """
    children: object = cast(_Document, document["network"]).get("nodes")
    path = []
    for part in address.split("/"):
        records = children if isinstance(children, dict) else {}
        key = part if part in records else _COPY.sub("", part)
        children = cast(_Document, records.get(key, {})).get("nodes")
        path.append(key)
    return tuple(path)


def _node_paths(address: str) -> Iterator[tuple[str, ...]]:
    """Every such path that reaches this node."""
    return product(*({part, _COPY.sub("", part)} for part in address.split("/")))


def _state_platforms(
    model: Model,
    document: _Document,
    roles: Mapping[str, str],
    platforms: Mapping[str, str],
) -> bool:
    """Give each leaf device the platform of its role. Return whether any is new.

    The record of the site states it once for the like devices of the site. Devices
    that no record selects alone, or that already have hardware, get a rule for each
    platform: the model then compares both statements.
    """
    nodes = model.nodes
    rows = range(len(nodes))
    groups: dict[tuple[str, ...], list[tuple[str, str]]] = defaultdict(list)
    ruled: dict[str, list[str]] = defaultdict(list)
    for node, leaf, hardware in zip(
        nodes.addresses,
        nodes.effective("is_leaf").value.decode(rows),
        nodes.column("hardware").decode(rows),
        strict=True,
    ):
        component = platforms.get(roles.get(node, ""))
        if not leaf or component is None:
            continue
        if not isinstance(hardware, Mapping):
            groups[_node_path(document, node)].append((node, component))
        elif (hardware.get("component"), hardware.get("count")) != (component, 1):
            ruled[component].append(node)
    if not groups and not ruled:
        return False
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
        record["hardware"] = {"component": components.pop(), "count": 1}
    _append_rules(
        document,
        (
            {
                "nodes": [f"/{node}" for node in names],
                "set": {"hardware": {"component": component, "count": 1}},
            }
            for component, names in ruled.items()
        ),
    )
    return True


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
    children = cast(_Document, document["network"]).get("links")
    record: object = None
    for part in name.split("/"):
        record = children.get(part) if isinstance(children, dict) else None
        if not isinstance(record, dict):
            return None
        children = record.get("links")
    assert isinstance(record, dict)
    if "[" in name or "blueprint" in record:
        return None
    written = record.get("ends")
    names = map(_literal_address, written) if isinstance(written, list) else ()
    if {address and address.removeprefix("/") for address in names} != set(ends):
        return None
    return record


def _state_facts(document: _Document, wires: Iterable[_WireFacts]) -> None:
    """Write facts of single wires, each in the record of its wire.

    A wire that shares its record with others gets a rule of its own. So does one
    whose record already states the fact with another value: the model compares them.
    """
    rules = []
    for name, a, b, facts in wires:
        record = _own_record(document, name, (a, b))
        if record is None:
            rules.append(_wire_rule(name, a, b, facts))
            continue
        stated = {key.partition(".")[0] for key in record}
        for field, value in facts.items():
            if field not in stated:
                record[field] = value
            elif not _same(record.get(field), value, mapping_order=False):
                rules.append(_wire_rule(name, a, b, {field: value}))
    _append_rules(document, rules)


def _wire_optics(
    model: Model,
    roles: Mapping[str, str],
    optics: Mapping[tuple[str, str], str],
) -> list[_WireFacts]:
    if not optics:
        return []
    sizes = _optic_sizes(model)
    wires: list[_WireFacts] = []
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
        wires.append((name, a, b, {"hardware": hardware}))
    return wires


def _bound_steps(address: str, variables: Mapping[str, object]) -> str:
    """Fill the steps of an address that `vars` names, as in `$site/leaf`."""
    return _VARIABLE.sub(lambda m: str(variables.get(m[1], m[0])), address)


def _declaration(
    document: _Document, path: _KeyPath
) -> tuple[_Document, _Ends, _Document] | None:
    """The record of a link, its two ends and its optics, if both ends have a name.

    The ends and the optics have the values of the variables that they read. The
    optics are empty if the record states none.
    """
    record = document
    for key in path[:-1]:
        record = cast(dict, record)[key.position if isinstance(key, Index) else key]
    variables = cast(Mapping[str, object], document.get("vars", {}))
    written, ends = (_bind_named(record.get(key), variables) for key in _LINK_FIELDS)
    written = {} if written is None else written
    names = [_literal_address(end) for end in ends] if isinstance(ends, list) else []
    if path[-1] != "hardware" or len(names) != 2 or not isinstance(written, dict):
        return None
    first, second = names
    if first is None or second is None:
        return None
    first, second = (_bound_steps(name, variables) for name in (first, second))
    if "component" not in written:
        written = {_bound_steps(end, variables): use for end, use in written.items()}
        if not written.keys() <= {first, second}:
            return None
    return record, (first, second), written


def _names_end(written: str, node: str) -> bool:
    """Whether an end written in a design can stand for a device of its copies."""
    family, device = (_COPY.sub("", address) for address in (written, node))
    if family.startswith("/"):
        return device == family[1:]
    return f"/{device}".endswith(f"/{family}")


def _state_optics(
    record: _Document, ends: _Ends, written: _Document, optics: _EndOptics
) -> None:
    """Write the optics of a link beside its ends. An end with None keeps its own."""
    shared = "component" in written
    if None not in optics and optics[0] == optics[1]:
        record["hardware"] = optics[0]
        return
    record["hardware"] = {
        end: use
        for end, new in zip(ends, optics, strict=True)
        if (use := new or (written if shared else written.get(end)))
    }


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


def _orders(ends: _Ends, a: str, b: str) -> tuple[bool, bool]:
    """Whether devices `a` and `b` can be the ends in this order and in the other."""
    straight, crossed = (
        _names_end(ends[0], first) and _names_end(ends[1], second)
        for first, second in ((a, b), (b, a))
    )
    return straight, crossed


def _can_name_ends(record: _Document, ends: _Ends) -> bool:
    """Whether the ends can be keys of a map in this record.

    A variable that only relates the two ends to each other has no value there.
    """
    expand = record.get("expand")
    columns = expand.get("vars") if isinstance(expand, dict) else None
    bound = {name for column in columns for name in column} if columns else set()
    return bound.issuperset(name for end in ends for name in _VARIABLE.findall(end))


def _add_optics(
    model: Model,
    document: _Document,
    links: Iterable[tuple[int, str, str, str, _EndOptics]],
) -> None:
    """State the optics of links that have none.

    A record takes them once for all of its links if they need the same optics. Each
    link of another record gets a rule.
    """
    makers = model.links.effective("forwards").places
    made = Counter(makers.places.tolist())
    groups: dict[int, list[tuple[str, str, str, _EndOptics]]] = defaultdict(list)
    for row, *link in links:
        groups[int(makers.places[row])].append(cast(tuple, tuple(link)))
    rules = []
    for code, group in groups.items():
        marks = makers.pool[code]
        path = (*model.place(marks[0]).key_path, "hardware")
        found = _declaration(document, path) if len(marks) == 1 else None
        if found and len(group) == made[code]:
            record, ends, written = found
            named = _can_name_ends(record, ends)
            needs: list[_EndOptics | None] = []
            for _, a, b, optics in group:
                if optics[0] != optics[1]:
                    straight, crossed = _orders(ends, a, b)
                    if straight == crossed or not named:
                        needs = [None]
                        break
                    optics = (optics[1], optics[0]) if crossed else optics
                needs.append(optics)
            if (need := needs[0]) and all(one == need for one in needs):
                _state_optics(record, ends, written, need)
                continue
        for name, a, b, optics in group:
            by_end = zip((a, b), optics, strict=True)
            hardware: _Document = {f"/{end}": use for end, use in by_end if use}
            rules.append(_wire_rule(name, a, b, {"hardware": hardware}))
    _append_rules(document, rules)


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
    expected = _link_optics(model)
    bare: list[tuple[int, str, str, str, _EndOptics]] = []
    document = cast(_Document, model_document(model))
    # Every copy of a site design shares the declarations of its links.
    stated: dict[_KeyPath, tuple[_Document, _Ends, _Document, _EndOptics]] = {}
    for row, name, a, b, rate in _site_wires(model, ("fabric",)):
        if not rate:
            continue
        a_role, b_role = roles.get(a, ""), roles.get(b, "")
        part_a, part_b = optics.get((a_role, b_role)), optics.get((b_role, a_role))
        new = (
            None if part_a is None else _optic(name, a, part_a, rate, sizes),
            None if part_b is None else _optic(name, b, part_b, rate, sizes),
        )
        by_end = {end: optic for end, optic in zip((a, b), new, strict=True) if optic}
        if not by_end:
            continue
        expected.update({(row, node_rows[end]): use for end, use in by_end.items()})
        fact = table.effective_at("hardware", row)
        if fact is None:
            bare.append((row, name, a, b, new))
            continue
        path = model.place(fact[1][0]).key_path
        found = _declaration(document, path) if len(fact[1]) == 1 else None
        if found is None:
            raise _unplaced_optics(name)
        record, ends, written = found
        if new[0] != new[1]:
            # The model may list the ends of a link in the other order.
            straight, crossed = _orders(ends, a, b)
            if straight == crossed:
                raise _shared_optics(name) if straight else _unplaced_optics(name)
            if crossed:
                new = (new[1], new[0])
        if stated.setdefault(path, (record, ends, written, new))[3] != new:
            raise _shared_optics(name)
    if not stated and not bare:
        return model
    for record, ends, written, new in stated.values():
        _state_optics(record, ends, written, new)
    _add_optics(model, document, bare)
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
            raise ValueError(
                f"device {device!r} needs {count} ports, but platform {platform!r} "
                f"has {available} available. Choose a larger platform or wire more devices."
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
        equipped = _state_platforms(model, document, roles, platforms)
        _state_facts(document, wires)
        if equipped or wires:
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
