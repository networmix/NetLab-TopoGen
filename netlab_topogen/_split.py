"""Divide site-link budgets into whole wire capacities."""

import math
from collections.abc import Iterable
from fractions import Fraction
from numbers import Integral, Rational
from operator import index


def split_capacity(
    budget: int | float | Rational, wire_names: Iterable[str]
) -> dict[str, int]:
    """Divide the budget of one direction among wires in whole units.

    Every wire gets the whole quotient, and the first names in Python's string
    order get one unit more until the remainder is used up. The result has the
    names in that order. A float counts at its exact binary value. An invalid
    budget, an empty iterable or an invalid name raises ``ValueError``.
    Passing a string or bytes as the iterable raises ``TypeError``.
    """
    if isinstance(budget, bool) or not isinstance(budget, (float, Rational)):
        raise ValueError(f"budget must be a number, not {type(budget).__name__}")

    message = "budget must be a finite nonnegative whole number"
    if isinstance(budget, Integral):
        whole = index(budget)
    else:
        if isinstance(budget, float):
            if not math.isfinite(budget):
                raise ValueError(message)
            budget = Fraction(budget)
        whole, fraction = divmod(index(budget.numerator), index(budget.denominator))
        if fraction:
            raise ValueError(message)
    if whole < 0:
        raise ValueError(message)

    if isinstance(wire_names, (str, bytes)):
        raise TypeError("wire_names must be an iterable other than str or bytes")
    names = []
    seen = set()
    for position, name in enumerate(wire_names):
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"wire_names[{position}]: expected a nonempty name, got {name!r}"
            )
        if name in seen:
            raise ValueError(
                f"wire_names[{position}]: wire names must be distinct, got {name!r} again"
            )
        seen.add(name)
        names.append(name)
    if not names:
        raise ValueError("at least one wire name is required")
    base, remainder = divmod(whole, len(names))
    return {name: base + (i < remainder) for i, name in enumerate(sorted(names))}
