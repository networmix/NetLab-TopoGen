"""Exact capacities and refusal boundaries for one direction of a site link."""

from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from netlab_topogen import split_capacity


def test_split_3200_over_21():
    names = [f"w{i:02d}" for i in range(1, 22)]
    shares = split_capacity(3200, reversed(names))
    assert list(shares.items()) == list(zip(names, [153] * 8 + [152] * 13, strict=True))
    assert sum(shares.values()) == 3200


def test_split_3200_over_16():
    names = {f"w{i:02d}" for i in range(1, 17)}
    assert split_capacity(3200, names) == dict.fromkeys(names, 200)


def test_split_3200_over_one():
    assert split_capacity(3200, ("w01",)) == {"w01": 3200}


def test_split_remainder_uses_name_order():
    expected = [("w01", 6), ("w02", 5)]
    assert list(split_capacity(11, ["w02", "w01"]).items()) == expected
    assert list(split_capacity(11, ["w01", "w02"]).items()) == expected


def test_split_name_order_is_code_point_order_not_natural_order():
    names = ["é", "w2", "w10", "W2"]
    assert list(split_capacity(6, names).items()) == [
        ("W2", 2),
        ("w10", 2),
        ("w2", 1),
        ("é", 1),
    ]


def test_split_directions_independently():
    names = ["w01", "w02"]
    forward = split_capacity(306, names)
    reverse = split_capacity(200, names)
    assert forward == {"w01": 153, "w02": 153}
    assert reverse == {"w01": 100, "w02": 100}


@pytest.mark.parametrize("budget", [3200.5, Fraction(2**64 + 1, 2**64)])
def test_split_refuses_fractional_budget(budget):
    names = ["w01"]
    assert split_capacity(3200.0, names) == {"w01": 3200}
    with pytest.raises(
        ValueError, match="^budget must be a finite nonnegative whole number$"
    ):
        split_capacity(budget, names)


def test_split_preserves_budget_unlike_binary_equal_shares():
    old_share = Fraction(152.38095238095238)
    assert 21 * old_share == 3200 - Fraction(1, 2**45)
    shares = split_capacity(3200, (f"w{i}" for i in range(21)))
    assert sum(shares.values()) == 3200


def test_split_7_over_three():
    assert split_capacity(7, ["w03", "w02", "w01"]) == {
        "w01": 3,
        "w02": 2,
        "w03": 2,
    }


@pytest.mark.parametrize(("budget", "first"), [(0, 0), (1, 1)])
def test_split_allows_zero_shares(budget, first):
    assert split_capacity(budget, ["w02", "w01"]) == {"w01": first, "w02": 0}


def test_split_refuses_empty_wire_names():
    assert split_capacity(0, iter(["w01"])) == {"w01": 0}
    with pytest.raises(ValueError, match="^at least one wire name is required$"):
        split_capacity(0, iter(()))


def test_split_refuses_duplicate_wire_names():
    assert split_capacity(2, ["w01", "w02"]) == {"w01": 1, "w02": 1}
    with pytest.raises(
        ValueError, match=r"^wire_names\[1\]: wire names must be distinct"
    ):
        split_capacity(2, ["w01", "w01"])


@pytest.mark.parametrize("wire_names", ["w01", b"w01"])
def test_split_refuses_a_bare_string_in_place_of_wire_names(wire_names):
    assert split_capacity(11, ["w01"]) == {"w01": 11}
    with pytest.raises(
        TypeError, match="^wire_names must be an iterable other than str or bytes$"
    ):
        split_capacity(11, wire_names)


@pytest.mark.parametrize("budget", [-1, float("inf"), float("nan")])
def test_split_refuses_invalid_budget(budget):
    assert split_capacity(1, ["w01"]) == {"w01": 1}
    with pytest.raises(
        ValueError, match="^budget must be a finite nonnegative whole number$"
    ):
        split_capacity(budget, ["w01"])


@pytest.mark.parametrize(
    ("budget", "kind"), [(True, "bool"), ("invalid", "str"), (Decimal("11"), "Decimal")]
)
def test_split_refuses_non_numeric_budget_types(budget, kind):
    assert split_capacity(11, ["w01"]) == {"w01": 11}
    with pytest.raises(ValueError, match=rf"^budget must be a number, not {kind}$"):
        split_capacity(budget, ["w01"])


@pytest.mark.parametrize("names", [[2, 1], ["a", None], ["a", ""]])
def test_split_refuses_invalid_names_before_sorting(names):
    position = next(
        i for i, name in enumerate(names) if not isinstance(name, str) or not name
    )
    with pytest.raises(
        ValueError, match=rf"wire_names\[{position}\]: expected a nonempty name"
    ):
        split_capacity(5, names)
    assert split_capacity(5, ["b", "a"]) == {"a": 3, "b": 2}


def test_split_accepts_integral_budget_scalars():
    assert split_capacity(np.int64(11), ["w02", "w01"]) == {"w01": 6, "w02": 5}
    shares = split_capacity(np.uint64(2**64 - 1), ["w02", "w01"])
    assert shares == {"w01": 2**63, "w02": 2**63 - 1}
    assert all(type(share) is int for share in shares.values())


def test_split_accepts_whole_numeric_values():
    expected = {"w01": 6, "w02": 5}
    assert split_capacity(11.0, ["w02", "w01"]) == expected
    assert split_capacity(Fraction(22, 2), ["w02", "w01"]) == expected
    # The stored binary value is half a binary64 spacing below 10**23.
    assert split_capacity(1e23, ["w01"]) == {"w01": 10**23 - 2**23}
    assert type(split_capacity(11.0, ["w01"])["w01"]) is int


def test_split_keeps_wide_integer_exact():
    assert split_capacity(2**64 + 1, ["w02", "w01"]) == {
        "w01": 2**63 + 1,
        "w02": 2**63,
    }


def test_docs_split_example():
    page = Path(__file__).resolve().parents[2] / "docs" / "recipes.md"
    section = page.read_text(encoding="utf-8").split("## Split a wire budget", 1)[1]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    exec(compile(example, str(page), "exec"), {})
