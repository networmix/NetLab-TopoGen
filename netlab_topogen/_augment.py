"""Raise the capacity of chosen links by a factor."""

from collections.abc import Mapping, Sequence
from fractions import Fraction
from math import isfinite
from typing import cast

from netlab_model import (
    Index,
    Model,
    Number,
    Refused,
    build_model,
    model_document,
    select,
)

from ._numeric import decimal
from ._recipe import Capacity, CapacityChange, Step, StepRecord, _StepAnswer


def _factor(value: object, label: str) -> Fraction:
    if (
        type(value) not in (int, float)
        or not isfinite(cast(float, value))
        or cast(float, value) <= 1
    ):
        raise ValueError(f"{label}: factor {value!r} must be a finite number above 1")
    return decimal(cast(float, value))


def _chosen(model: Model, match: object, label: str) -> list[int]:
    try:
        rows = select(model, {"links": "**", "match": match}).rows
    except Refused as error:
        issue = error.refusals[0]
        path = "".join(
            f"[{key.position}]" if isinstance(key, Index) else f".{key}"
            for key in issue.places[0].key_path
        )
        raise ValueError(f"{label}{path}: {issue.message}") from error
    if not len(rows):
        raise ValueError(f"{label}: match {match!r} selects no link")
    return [int(row) for row in rows]


def _raised(capacity: Number, factor: Fraction, written: object, name: str) -> int:
    value = decimal(capacity) * factor
    if value.denominator != 1:
        raise ValueError(
            f"{name}: capacity {capacity} times {written} is not a whole number "
            "of model units"
        )
    return value.numerator


def _augment(model: Model, /, *, links: list[dict[str, object]]) -> Model:
    """Multiply selected plain link budgets by their factors before wiring."""
    if not isinstance(links, list):
        raise ValueError("links must be a list of entries")
    document = model_document(model)
    network = cast(dict[str, object], document.get("network", {}))
    records = cast(dict[str, dict[str, object]], network.get("links", {}))
    table = model.links
    updated: dict[str, dict[str, object]] = {}
    for index, entry in enumerate(links):
        label = f"links[{index}]"
        if not isinstance(entry, dict) or entry.keys() != {"match", "factor"}:
            raise ValueError(f"{label} must have exactly 'match' and 'factor'")
        factor = _factor(entry["factor"], label)
        for row in _chosen(model, entry["match"], label):
            name = table.addresses[row]
            link = f"{label}: link {name!r}"
            if name not in records or "links" in records[name]:
                raise ValueError(
                    f"{link}: augment raises one named link per declaration at the "
                    "top level. Run it before wiring"
                )
            if name in updated:
                raise ValueError(f"{link} is already augmented. Select each link once")
            if "capacity" not in records[name]:
                raise ValueError(
                    f"{link}: write its capacity on the link, not in a rule"
                )
            capacity = cast(Number | Mapping[str, Number], table.value("capacity", row))
            rates = capacity if isinstance(capacity, Mapping) else {"": capacity}
            if not any(rates.values()):
                raise ValueError(f"{link} has zero capacity, which no factor raises")
            raised = {
                end: _raised(rate, factor, entry["factor"], link)
                for end, rate in rates.items()
            }
            updated[name] = {
                **records[name],
                "capacity": raised if isinstance(capacity, Mapping) else raised[""],
            }
    if not updated:
        return model
    return build_model(
        {**document, "network": {**network, "links": {**records, **updated}}}
    )


def _capacities(model: Model) -> dict[str, Capacity]:
    table = model.links
    values = table.effective("capacity").value.decode(range(len(table)))
    return {
        name: cast(Capacity, dict(value) if isinstance(value, Mapping) else value)
        for name, value in zip(table.addresses, values, strict=True)
    }


class _AugmentStep(Step):
    def _answer(
        self,
        before: Model,
        after: Model,
        record: Sequence[StepRecord],
        parameters: Mapping[str, object],
    ) -> _StepAnswer:
        old = {} if after is before else _capacities(before)
        new = {} if after is before else _capacities(after)
        raised: dict[str, CapacityChange] = {
            name: {"before": capacity, "after": new[name]}
            for name, capacity in old.items()
            if new[name] != capacity
        }
        for index, step in enumerate(record, 1):
            for name in step.get("augmented_links", {}):
                if name in raised:
                    raise ValueError(
                        f"link {name!r} is already augmented by recipe entry {index}. "
                        "Select each link once"
                    )
        return {"augmented_links": raised}


augment: Step = _AugmentStep(
    _augment, reads=("network.links",), writes=("network.links",)
)
