"""Insert declarations at a validated model boundary."""

from collections.abc import Callable, Iterator, Mapping
from copy import copy
from dataclasses import replace
from typing import cast

from netlab_model import (
    Document,
    Index,
    Model,
    Place,
    Refusal,
    Refused,
    build_model,
    model_document,
)

from ._nested import nested


def _merge(target: dict, additions: Mapping, path: tuple = ()) -> None:
    for key, value in additions.items():
        here = (*path, key)
        if key not in target:
            target[key] = value
        elif here == ("rules",) and isinstance(value, list):
            target[key].extend(value)
        elif (
            (not path or path == ("network",))
            and isinstance(value, dict)
            and isinstance(target[key], dict)
        ):
            _merge(target[key], value, here)
        else:
            raise Refused(
                (
                    Refusal(
                        "stated-twice",
                        f"{'.'.join(map(str, here))} already declared",
                        (
                            Place("<before>", key_path=here),
                            Place("<add>", key_path=here),
                        ),
                    ),
                )
            )


def insert(
    model: Model, /, *, file: Document | None = None, **sections: object
) -> Model:
    """Merge a document or inline sections into the model and validate the result."""
    if file is not None:
        sections = cast(dict, file.data())
    result = cast(dict, model_document(model))
    _merge(result, sections)
    return build_model(result)


def _tables(document: Mapping):
    for section, table in document.items():
        if section == "network":
            for child, records in table.items():
                yield (section, child), records
        elif isinstance(table, dict):
            yield (section,), table


def _record_size(path: tuple) -> int:
    """How many keys of a path name its record."""
    return 3 if path[:1] == ("network",) else 2


def _changes(before: object, after: object, path: tuple = ()) -> Iterator[tuple]:
    """List the paths of the values that differ or that only one side has."""
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        for key in dict.fromkeys((*before, *after)):
            if key in before and key in after:
                yield from _changes(before[key], after[key], (*path, key))
            else:
                yield (*path, key)
    elif type(before) is not type(after) or before != after:
        yield path


def _maps(path: tuple) -> Iterator[tuple]:
    """List the maps around a value, inside the innermost record that has a name."""
    start = _record_size(path)
    for at in range(start, len(path) - 1):
        if path[at] in ("nodes", "links", "physical"):
            start = at + 2
    return (path[:size] for size in range(start + 1, len(path)))


def _below(place: Place, path: tuple) -> Place:
    """The place of a value in a record. A line of a file stands for the whole record."""
    return place if place.line else replace(place, key_path=(*place.key_path, *path))


class Origins:
    """Remembers which step declared each named record and which wrote each value.

    ``run`` uses it to point a refusal of an ``add`` step to the original
    declaration, also when later steps have rewritten the model since. A value or a
    rule leads to the step that wrote it last.
    """

    def __init__(self, start: Model):
        self.start = start.sources[0]
        # By record, and by value for what a later step wrote in a record.
        self.places: dict[tuple, Place] = {}
        # By map in a record: the step that last changed anything in it.
        self.maps: dict[tuple, Place] = {}
        # In the order of the rules of the model.
        self.rules: list[Place] = []

    def copy(self) -> "Origins":
        """Return a tracker with the same locations that records new ones separately."""
        other = copy(self)
        other.places = self.places.copy()
        other.maps = self.maps.copy()
        other.rules = self.rules.copy()
        return other

    def remember(
        self, before: Mapping, after: Mapping, step: Place, file: object
    ) -> None:
        """Track the declarations and values changed by this step or input document."""

        def here(*path) -> Place:
            if isinstance(file, Document):
                return file.place(*path)
            return _below(step, path)

        previous = dict(_tables(before))
        written: dict[tuple, Place] = {}
        for path, records in _tables(after):
            earlier = previous.get(path, {})
            if not isinstance(records, dict):
                # The whole table is read from a variable.
                if records != earlier:
                    written[path] = here(*path)
                continue
            if not isinstance(earlier, dict):
                earlier = {}
            for key, record in records.items():
                if key not in earlier:
                    written[*path, key] = here(*path, key)
                elif record != earlier[key]:
                    old, new = nested(earlier[key]), nested(record)
                    for value in _changes(old, new, (*path, key)):
                        written[value] = _below(step, value)
        if written:
            # What earlier steps wrote inside a replaced value is gone.
            self.places, self.maps = (
                {
                    path: place
                    for path, place in known.items()
                    if not any(path[:size] in written for size in range(2, len(path)))
                }
                for known in (self.places, self.maps)
            )
            self.places |= written
            for path in written:
                self.maps.pop(path, None)
                self.maps |= {outer: _below(step, outer) for outer in _maps(path)}
        self._remember_rules(before.get("rules", []), after.get("rules", []), here)

    def _remember_rules(
        self, before: list, after: list, here: Callable[..., Place]
    ) -> None:
        known = self.rules
        if len(known) != len(before):
            known = [self._started("rules", Index(i)) for i in range(len(before))]
        if after[: len(before)] == before:
            kept = known
        else:
            origins: dict[str, list[Place]] = {}
            for rule, place in zip(before, known, strict=True):
                origins.setdefault(repr(rule), []).append(place)
            kept = [
                places.pop(0) if (places := origins.get(repr(rule))) else here("rules")
                for rule in after
            ]
        new = range(len(after) - len(kept))
        self.rules = [*kept, *(here("rules", Index(i)) for i in new)]

    def _started(self, *path) -> Place:
        return Place(self.start.name, key_path=(*self.start.part, *path))

    def _place(self, path: tuple) -> Place:
        """Where the start or an earlier step wrote a value."""
        if len(path) > 1 and path[0] == "rules" and isinstance(path[1], Index):
            if (position := path[1].position) < len(self.rules):
                return _below(self.rules[position], path[2:])
        steps = tuple(
            step
            for key in path
            for step in (key.split(".") if isinstance(key, str) else (key,))
        )
        # An error on a whole map can lie in any of its values.
        if place := self.maps.get(steps):
            return place
        for size in range(len(steps), 1, -1):
            if place := self.places.get(steps[:size]):
                return _below(place, steps[size:])
        return self._started(*path)

    def locate(
        self, error: Refused, step: Place, file: object, skip_rules: int
    ) -> Refused:
        """Resolve merge locations to the step, input file or earlier declaration.

        `skip_rules` is the number of rules that were already in the model.
        """
        added = file.data() if isinstance(file, Document) else file

        def original(place: Place) -> Place:
            path = place.key_path
            if place.source == "<before>":
                return self._place(path)
            if place.source not in ("<add>", "<records#1>"):
                return place
            if len(path) >= 2 and path[0] == "rules" and isinstance(path[1], Index):
                if path[1].position < skip_rules:
                    return self._place(path)
                path = ("rules", Index(path[1].position - skip_rules), *path[2:])
            elif place.source == "<records#1>":
                section: object = added
                for key in path[: _record_size(path)]:
                    if not isinstance(section, Mapping) or key not in section:
                        return self._place(path)
                    section = cast(Mapping[object, object], section)[key]
            if isinstance(file, Document):
                while path:
                    try:
                        return file.place(*path)
                    except KeyError:
                        path = path[:-1]
                return file.place()
            return replace(step, key_path=(*step.key_path, *path))

        return Refused(
            tuple(
                replace(issue, places=tuple(map(original, issue.places)))
                for issue in error.refusals
            )
        )
