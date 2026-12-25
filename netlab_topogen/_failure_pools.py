"""Count the elements of a finished model from which failure studies draw."""

from fractions import Fraction
from typing import TypedDict

from netlab_model import Model, failure_pool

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


def failure_pools(model: Model) -> FailurePools:
    """Count the members of each pool and add up the length of the segments."""
    pools = {
        name: failure_pool(model, selection, allow_empty=True).rows
        for name, selection in _SELECTORS.items()
    }
    counts = {name: len(rows) for name, rows in pools.items()}
    length = Fraction()
    physical = model.physical
    segments = pools["segment"]
    lengths = physical.effective("length").value.decode(segments)
    for address, value in zip(physical.address(segments), lengths, strict=True):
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
