"""Insert declarations at a validated model boundary."""

from collections.abc import Mapping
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

SECTIONS = (
    "network",
    "physical",
    "domains",
    "demands",
    "failures",
    "questions",
    "components",
    "results",
    "vars",
    "blueprints",
    "rules",
    "units",
    "maintenance",
    "health",
    "campaigns",
)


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


class Origins:
    """Track where a named record first appeared, even across model rewrites."""

    def __init__(self, start: Model):
        self.start = start.sources[0]
        self.places: dict[tuple, Place] = {}

    def copy(self) -> "Origins":
        """Share immutable locations but keep subsequent declarations branch-local."""
        other = copy(self)
        other.places = self.places.copy()
        return other

    def remember(
        self, before: Mapping, after: Mapping, step: Place, file: object
    ) -> None:
        previous = dict(_tables(before))
        for path, records in _tables(after):
            for key in records.keys() - previous.get(path, {}).keys():
                here = (*path, key)
                self.places[here] = (
                    file.place(*here)
                    if isinstance(file, Document)
                    else replace(step, key_path=(*step.key_path, *here))
                )

    def locate(
        self, error: Refused, step: Place, file: object, skip_rules: int
    ) -> Refused:
        def original(place: Place) -> Place:
            path = place.key_path
            if place.source == "<before>":
                return self.places.get(
                    path, Place(self.start.name, key_path=(*self.start.part, *path))
                )
            if place.source not in ("<add>", "<records#1>"):
                return place
            if len(path) >= 2 and path[0] == "rules" and isinstance(path[1], Index):
                path = ("rules", Index(path[1].position - skip_rules), *path[2:])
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
