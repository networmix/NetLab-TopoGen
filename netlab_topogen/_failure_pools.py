"""Measure the failure law's pools on a finished model."""

from collections.abc import Mapping
from fractions import Fraction
from typing import TypedDict

from netlab_model import Model, Refused, Rows, failure_pool

from ._numeric import decimal

_SELECTORS = {
    "segment": {"physical": "**", "match": {"attrs.kind": "segment"}},
    "metro_cable": {"physical": "**", "match": {"attrs.kind": "metro_cable"}},
    "port": {"physical": "**", "match": {"attrs.kind": "port"}},
    "device": {"nodes": "**", "match": {"attrs.role": ["core", "leaf", "spine"]}},
    "card": {"physical": "**", "match": {"attrs.kind": "card"}},
    "fabric": {"links": "**", "match": {"attrs.kind": "fabric"}},
}


class FailurePools(TypedDict):
    segment: int
    segment_length: int | float
    metro_cable: int
    port: int
    device: int
    card: int
    fabric: int


def _pool(model: Model, selection: Mapping[str, object]) -> Rows | None:
    try:
        return failure_pool(model, selection)
    except Refused as error:
        if (
            len(error.refusals) == 1
            and error.refusals[0].rule == "selection-finds-nothing"
        ):
            return None
        raise


def failure_pools(model: Model) -> FailurePools:
    """Measure failure-set membership on the built model."""
    pools = {name: _pool(model, selection) for name, selection in _SELECTORS.items()}
    counts = {
        name: len(pool.rows) if pool is not None else 0 for name, pool in pools.items()
    }
    length = Fraction()
    if (segments := pools["segment"]) is not None:
        physical = model.physical
        lengths = physical.effective("length").value.decode(segments.rows)
        for address, value in zip(
            physical.address(segments.rows), lengths, strict=True
        ):
            if not isinstance(value, (int, float, Fraction)):
                raise ValueError(f"segment pool: {address!r} needs a length")
            length += decimal(value)
    return {
        "segment": counts["segment"],
        "segment_length": length.numerator
        if length.denominator == 1
        else float(length),
        "metro_cable": counts["metro_cable"],
        "port": counts["port"],
        "device": counts["device"],
        "card": counts["card"],
        "fabric": counts["fabric"],
    }
