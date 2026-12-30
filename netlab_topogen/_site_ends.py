"""Choose the devices of a site at which the wires of its links end."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence


class _Part:
    """A site, a record in it that holds devices, or one device."""

    __slots__ = ("device", "needed", "parts", "size", "taken")

    def __init__(self) -> None:
        self.device: str | None = None
        self.parts: dict[str, _Part] = {}
        self.size = 0
        self.needed = 0
        self.taken = 0

    def walk(self) -> Iterator[_Part]:
        yield self
        for part in self.parts.values():
            yield from part.walk()


def _tree(devices: Sequence[str]) -> _Part:
    site = _Part()
    for device in devices:
        part = site
        part.size += 1
        for name in device.split("/"):
            part = part.parts.setdefault(name, _Part())
            part.size += 1
        part.device = device
    return site


def _level(part: _Part, wires: int) -> tuple[int, int]:
    """How many wires each inner part gets, or all it can hold, and how many remain.

    Each remaining wire goes to another inner part that can hold one more.
    """
    level = 0
    while wires and wires >= (open_parts := _open(part, level)):
        wires -= open_parts
        level += 1
    return level, wires


def _open(part: _Part, level: int) -> int:
    return sum(inner.size > level for inner in part.parts.values())


def _need(part: _Part, wires: int) -> None:
    """Count the wires that each part must take whatever is chosen."""
    part.needed += wires
    if part.parts:
        level, _ = _level(part, wires)
        for inner in part.parts.values():
            _need(inner, min(inner.size, level))


def _take(part: _Part, wires: int, places: int) -> Iterator[str]:
    """The devices for some wires of one link, at most one wire for each."""
    if not wires:
        return
    part.taken += wires
    if part.device is not None:
        yield part.device
        return
    level, rest = _level(part, wires)
    larger = [inner for inner in part.parts.values() if inner.size > level]
    larger.sort(key=lambda inner: inner.taken - inner.size * places)
    more = {id(inner) for inner in larger[:rest]}
    for inner in part.parts.values():
        yield from _take(inner, min(inner.size, level) + (id(inner) in more), places)


def _choose(devices: Sequence[str], counts: Sequence[int]) -> list[set[str]]:
    """The devices of each link beyond its whole rounds over the site.

    Every device has the same number of places, the smallest with which the choice
    succeeds. The search starts with what the parts need in any case.
    """
    site = _tree(devices)
    for count in counts:
        _need(site, count % len(devices))
    parts = list(site.walk())
    places = max(-(-part.needed // part.size) for part in parts)
    while True:
        for part in parts:
            part.taken = 0
        chosen = [set(_take(site, count % len(devices), places)) for count in counts]
        if all(part.taken <= places for part in parts if part.device is not None):
            return chosen
        places += 1


def _turn(devices: Sequence[str]) -> list[str]:
    """The devices in a fixed order: the first of each group, then the second ones."""
    members = Counter[str]()
    number = {}
    for device in devices:
        group = device.rpartition("/")[0]
        number[device] = members[group]
        members[group] += 1
    return sorted(devices, key=number.__getitem__)


def spread_wires(devices: Sequence[str], counts: Sequence[int]) -> Iterator[list[str]]:
    """The devices at one site for the wires of each link, wire by wire.

    A link first takes whole rounds, one wire on every device in each. The wires that
    remain are divided equally among the parts, from the top level down, as far as
    these have devices. A wire left over goes to the part with the most places left.
    The order of the wires follows from the devices chosen for the remaining wires,
    or from the wires of earlier links if none remain.
    """
    turn = _turn(devices)
    position = {device: i for i, device in enumerate(turn)}
    earlier = 0
    for count, chosen in zip(counts, _choose(devices, counts), strict=True):
        start = earlier % len(turn)
        if chosen:
            # The same chosen devices give the same wires: begin after the longest gap.
            at = sorted(position[device] for device in chosen)
            gaps = (
                (b - a - 1) % len(turn) for a, b in zip([at[-1], *at], at, strict=False)
            )
            start = max(zip(gaps, at, strict=True), key=lambda gap: gap[0])[1]
        order = turn[start:] + turn[:start]
        first = [device for device in order if device in chosen]
        others = [device for device in order if device not in chosen]
        yield (first + others) * (count // len(turn)) + first
        earlier += count
