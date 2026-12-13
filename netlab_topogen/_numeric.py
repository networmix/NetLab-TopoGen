"""Decimal arithmetic for configuration and written model numbers."""

from __future__ import annotations

from fractions import Fraction


def decimal(value: int | float | Fraction) -> Fraction:
    """Read a numeric scalar as the decimal its repr writes."""
    if isinstance(value, Fraction):
        return value
    return Fraction(repr(value)) if isinstance(value, float) else Fraction(value)
