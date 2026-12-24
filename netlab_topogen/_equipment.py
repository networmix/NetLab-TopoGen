"""Fit platforms and optics to a wired model."""

from collections import defaultdict
from collections.abc import Iterator, Mapping
from fractions import Fraction
from math import ceil, isfinite
from typing import cast

from netlab_model import Model, Number, build_model, installed_equipment, model_document

from ._numeric import decimal
from ._recipe import Step
from ._roles import role_optics
from ._sizing import _KINDS

_Document = dict[str, object]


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


def _platform_rules(
    model: Model, roles: Mapping[str, str], platforms: Mapping[str, str]
) -> list[_Document]:
    nodes = model.nodes
    targets: dict[str, list[str]] = defaultdict(list)
    unused = set(platforms)
    for node, leaf in zip(
        nodes.addresses,
        nodes.effective("is_leaf").value.decode(range(len(nodes))),
        strict=True,
    ):
        role = roles.get(node, "")
        if leaf and role in platforms:
            component = platforms[role]
            targets[component].append(f"/{node}")
            unused.discard(role)
    if unused:
        raise ValueError(f"platforms has no devices for roles: {sorted(unused)}")
    return [
        {"nodes": names, "set": {"hardware": {"component": component, "count": 1}}}
        for component, names in targets.items()
    ]


def _site_wires(model: Model) -> Iterator[tuple[int, str, str, str, Fraction]]:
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
        if not forwards or kind not in _KINDS:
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


def _optic_rules(
    model: Model, roles: Mapping[str, str], optics: Mapping[tuple[str, str], str]
) -> list[_Document]:
    if not optics:
        return []
    sizes = dict(
        zip(
            model.components.addresses,
            model.components.effective("attrs.capacity").value.decode(
                range(len(model.components))
            ),
            strict=True,
        )
    )
    rules: list[_Document] = []
    unused = set(optics)
    for _, name, a, b, rate in _site_wires(model):
        a_role, b_role = roles.get(a), roles.get(b)
        if a_role is not None and b_role is not None:
            unused.discard((a_role, b_role))
            unused.discard((b_role, a_role))
        if not rate:
            continue
        hardware = {}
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
            size = sizes[component]
            if (
                not isinstance(size, (int, float, Fraction))
                or isinstance(size, bool)
                or (isinstance(size, float) and not isfinite(size))
                or size <= 0
            ):
                raise ValueError(
                    f"wire {name!r}: optic {component!r} at {local!r} "
                    "needs a finite positive attrs.capacity"
                )
            hardware[f"/{local}"] = {
                "component": component,
                "count": ceil(rate / decimal(size)),
            }
        rules.append(
            {
                "links": f"/{name}",
                "match": {"ends": [f"/{a}", f"/{b}"]},
                "set": {"hardware": hardware},
            }
        )
    if unused:
        names = sorted(f"{local}->{remote}" for local, remote in unused)
        raise ValueError(f"optics has no site wires for role pairs: {names}")
    return rules


def _equip(
    model: Model,
    /,
    *,
    platforms: dict[str, str] | None = None,
    optics: dict[str, str] | None = None,
) -> Model:
    platforms = _assignments(platforms, "platforms")
    pairs = role_optics(_assignments(optics, "optics"))
    components = set(model.components.addresses)
    if unknown := (set(platforms.values()) | set(pairs.values())) - components:
        raise ValueError(f"unknown components: {sorted(unknown)}")
    nodes = model.nodes
    roles = {
        name: role
        for name, role in zip(
            nodes.addresses,
            nodes.effective("attrs.role").value.decode(range(len(nodes))),
            strict=True,
        )
        if isinstance(role, str) and role
    }

    rules = _platform_rules(model, roles, platforms) if platforms else []
    rules.extend(_optic_rules(model, roles, pairs))
    if rules:
        document = cast(_Document, model_document(model))
        document["rules"] = [*cast(list[object], document.get("rules", [])), *rules]
        model = build_model(document)
    _check_zero_wires(model)
    return model


equipment = Step(_equip, reads=("network.nodes", "components"), writes=("rules",))
