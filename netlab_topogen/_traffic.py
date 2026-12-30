"""Generate site demand matrices or replay them from a saved model."""

from __future__ import annotations

import heapq
import math
import random
import sys
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields, replace
from fractions import Fraction
from inspect import signature
from typing import TYPE_CHECKING, TypeGuard, TypeVar, cast

import numpy as np
from netlab_model import Model, build_model, model_document, select
from numpy.typing import NDArray

from ._geography import _units_per_kilometre
from ._numeric import decimal
from ._recipe import Step, _ModelFileStep
from ._sites import _metro_places

if TYPE_CHECKING:
    from pyproj import Transformer

_Pair = tuple[int, int]
_Rates = dict[_Pair, Fraction]
_Shares = list[tuple[int, Fraction]]
_Array = NDArray[np.float64]
_Point = tuple[Fraction, Fraction]
_Distances = list[list[Fraction]]
_Matrix = dict[str, dict[str, object]]
_WrittenDemands = dict[str, dict[str, _Matrix]]


@dataclass(frozen=True, slots=True)
class _DC:
    address: str
    place: str | None
    power: Fraction


@dataclass(frozen=True, slots=True)
class _Gravity:
    alpha: float = 1.0
    beta: float = 1.0
    min_distance: float | None = None
    exclude_same_metro: bool = False
    max_partners_per_dc: int | None = None
    jitter_stddev: float = 0.0


@dataclass(frozen=True, slots=True)
class _RandomHose:
    tilt_exponent: float = 0.0
    beta: float = 1.0
    min_distance: float | None = None
    exclude_same_metro: bool = False
    carve_top_k: int | None = None


def _number(value: object, field: str, *, positive: bool = False) -> int | float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value) and (value > 0 if positive else value >= 0):
                return value
        except OverflowError:
            pass
    bound = "positive" if positive else "nonnegative"
    raise ValueError(f"{field} must be a finite {bound} number")


def _positive_integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


_Options = TypeVar("_Options", _Gravity, _RandomHose)


def _options(cls: type[_Options], data: object, section: str) -> _Options:
    if not isinstance(data, dict):
        raise ValueError(f"{section} must be a mapping")
    defaults = {field.name: field.default for field in fields(cls)}
    for key, value in data.items():
        name = f"{section}.{key}"
        if key not in defaults:
            raise ValueError(f"unknown traffic option {name}")
        default = defaults[key]
        if key == "min_distance":
            _number(value, name, positive=True)
        elif default is None:
            if value is not None:
                _positive_integer(value, name)
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be a boolean")
        else:
            assert isinstance(default, (int, float))
            _number(value, name, positive=default > 0)
    return cls(**data)


def _inventory(model: Model, dc_power: object) -> list[_DC]:
    if not isinstance(dc_power, dict):
        raise ValueError("dc_power must map DC node addresses to power in watts")
    rows = select(model, {"nodes": "**", "match": {"attrs.role": "dc"}}).rows
    # The model's address order assigns seeded draws to pairs.
    addresses = model.nodes.address(rows)
    known = set(addresses)
    if extra := sorted(dc_power.keys() - known):
        raise ValueError(f"dc_power names nodes that are not DCs: {extra!r}")
    if missing := sorted(known - dc_power.keys()):
        raise ValueError(f"dc_power is missing power for DCs: {missing!r}")
    locations = model.nodes.column("location").decode(rows)
    return [
        _DC(
            address,
            location if isinstance(location, str) else None,
            decimal(_number(dc_power[address], f"dc_power[{address!r}]")),
        )
        for address, location in zip(addresses, locations, strict=True)
    ]


def _priorities(ratios: object) -> _Shares:
    if ratios is None:
        return [(0, Fraction(1))]
    if not isinstance(ratios, dict) or not ratios:
        raise ValueError("priority_ratios must be a nonempty mapping")
    shares = []
    for key, value in ratios.items():
        if not (isinstance(key, str) and key.isascii() and key.isdecimal()):
            raise ValueError("priority_ratios keys must be decimal strings")
        priority = int(key)
        if str(priority) != key:
            raise ValueError("priority_ratios keys must be canonical decimal strings")
        shares.append((priority, decimal(_number(value, f"priority_ratios[{key!r}]"))))
    if sum(share for _, share in shares) != 1:
        raise ValueError("priority_ratios must sum to 1")
    return sorted(shares)


def _metro_dcs(model: Model, dcs: list[_DC]) -> list[_DC]:
    metros = set(_metro_places(model))
    result = []
    for dc in dcs:
        place = dc.place or ""
        while place and place not in metros:
            place = place.rpartition("/")[0]
        if not place:
            raise ValueError(f"DC {dc.address!r} has no enclosing metro place")
        result.append(replace(dc, place=place))
    return result


def _projector(
    target_crs: str | None, coordinate_precision: int | None
) -> tuple[Transformer, int]:
    try:
        from pyproj import Transformer
    except ModuleNotFoundError as error:
        if error.name != "pyproj":
            raise
        raise ValueError(
            "gravity and random_hose require the geography extra: install netlab-topogen[geography]"
        ) from None

    from ._config import ClusteringConfig, ProjectionConfig

    projection = (
        ProjectionConfig() if target_crs is None else ProjectionConfig(target_crs)
    )
    precision = (
        ClusteringConfig().coordinate_precision
        if coordinate_precision is None
        else coordinate_precision
    )
    if isinstance(precision, bool) or not isinstance(precision, int) or precision < 0:
        raise ValueError("coordinate_precision must be a nonnegative integer")
    return Transformer.from_crs(
        "EPSG:4326", projection.target_crs, always_xy=True
    ), precision


def _coordinates(
    model: Model, metro_dcs: list[_DC], project: Transformer, precision: int
) -> list[_Point]:
    metros = []
    for dc in metro_dcs:
        assert dc.place is not None
        metros.append(dc.place)
    places = list(dict.fromkeys(metros))
    rows = model.physical.rows(places)
    coordinates = {}
    for name, lat, lon in zip(
        places,
        model.physical.column("attrs.lat").decode(rows),
        model.physical.column("attrs.lon").decode(rows),
        strict=True,
    ):
        if not (_bounded(lat, 90) and _bounded(lon, 180)):
            raise ValueError(f"{name!r} must state valid attrs.lat and attrs.lon")
        x, y = project.transform(float(lon), float(lat), errcheck=True)
        # Census took the same rounding when it created the projected metre centres.
        coordinates[name] = (
            round(Fraction(x), precision),
            round(Fraction(y), precision),
        )
    return [coordinates[metro] for metro in metros]


def _bounded(value: object, limit: float = math.inf) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and abs(value) <= limit
        and abs(value) < math.inf
    )


def _integer_root(value: int, degree: int) -> int | None:
    if value <= 1:
        return value
    if degree == 2:
        root = math.isqrt(value)
        return root if root**2 == value else None
    bits = value.bit_length()
    if degree >= bits:
        return None
    low, high = 2, 1 << ((bits + degree - 1) // degree)
    while low <= high:
        root = (low + high) // 2
        power = root**degree
        if power == value:
            return root
        if power < value:
            low = root + 1
        else:
            high = root - 1
    return None


def _power(value: Fraction, exponent: Fraction) -> Fraction:
    degree = exponent.denominator
    if degree == 1:
        return value**exponent.numerator
    # A reduced rational exponent has a rational result only when both
    # parts of the reduced base have exact roots of its denominator's degree.
    top = _integer_root(value.numerator, degree)
    bottom = _integer_root(value.denominator, degree)
    if top is not None and bottom is not None:
        return Fraction(top, bottom) ** exponent.numerator
    approximate = (
        math.sqrt(value)
        if exponent == Fraction(1, 2)
        else float(value) ** float(exponent)
    )
    if not math.isfinite(approximate):
        raise ValueError("traffic weight must be finite")
    return Fraction(approximate)


def _distances(xy: list[_Point], minimum: Fraction) -> _Distances:
    """Minimum-clamped Euclidean centre distance, in kilometres."""
    distances = [[minimum] * len(xy) for _ in xy]
    half = Fraction(1, 2)
    for i, (x, y) in enumerate(xy):
        for j in range(i + 1, len(xy)):
            u, v = xy[j]
            distances[i][j] = distances[j][i] = max(
                minimum, _power((x - u) ** 2 + (y - v) ** 2, half) / 1000
            )
    return distances


def _top_pairs(weights: _Rates, k: int) -> _Rates:
    by_site: dict[int, list[tuple[_Pair, Fraction]]] = {}
    for pair, weight in weights.items():
        for endpoint in pair:
            by_site.setdefault(endpoint, []).append((pair, weight))
    keep = {
        pair
        for entries in by_site.values()
        for pair, _ in heapq.nlargest(k, entries, key=lambda item: item[1])
    }
    return {pair: value for pair, value in weights.items() if pair in keep}


def _quantize(
    allocations: _Rates, total: Fraction, step: Fraction, policy: str
) -> _Rates:
    if step == 0:
        return allocations
    quantizer = {"nearest": round, "ceil": math.ceil, "floor": math.floor}[policy]
    rounded = [
        (pair, quantizer(value / step) * step, value)
        for pair, value in allocations.items()
    ]
    rounded.sort(key=lambda item: item[2] - item[1], reverse=True)
    steps = max(0, round((total - sum(value for _, value, _ in rounded)) / step))
    return {
        pair: value + (step if index < steps else 0)
        for index, (pair, value, _) in enumerate(rounded)
    }


def _gravity_weights(
    dcs: list[_DC], distances: _Distances, gravity: _Gravity
) -> _Rates:
    alpha, beta = decimal(gravity.alpha), decimal(gravity.beta)
    powers = [_power(dc.power, alpha) for dc in dcs]
    weights = {}
    for i, a in enumerate(dcs):
        for j in range(i + 1, len(dcs)):
            b = dcs[j]
            if gravity.exclude_same_metro and a.place == b.place:
                continue
            weight = powers[i] * powers[j] / _power(distances[i][j], beta)
            if weight > 0:
                weights[i, j] = weight
    if gravity.max_partners_per_dc is not None:
        weights = _top_pairs(weights, gravity.max_partners_per_dc)
    if not weights:
        raise ValueError("gravity produced zero or non-finite total pair weight")
    return weights


def _fit_random_hose(values: _Array, margins: _Array) -> _Array:
    if not np.all(np.isfinite(values)) or not np.all(np.isfinite(margins)):
        raise ValueError("random_hose requires finite weights and totals")
    total = math.fsum(margins)
    for _ in range(2000):
        for axis in (1, 0):
            sums = values.sum(axis=axis)
            if np.any((sums == 0) & (margins > 0)):
                raise ValueError(
                    "random_hose support is infeasible: a DC has no eligible peers"
                )
            factors = np.divide(
                margins, sums, out=np.zeros_like(margins), where=sums > 0
            )
            values *= factors[:, None] if axis == 1 else factors[None, :]
        if all(
            np.allclose(values.sum(axis=axis), margins, rtol=1e-9, atol=total * 1e-12)
            for axis in (0, 1)
        ):
            return values
    raise ValueError(
        "random_hose fitting did not converge. Adjust DC totals or retained partners."
    )


def _random_hose_pairs(
    dcs: list[_DC],
    distances: _Distances,
    random_hose: _RandomHose,
    margins: list[Fraction],
    rng: random.Random,
    keep: set[_Pair] | None = None,
) -> _Rates:
    n = len(dcs)
    weights = np.zeros((n, n))
    beta, tilt_exponent = decimal(random_hose.beta), decimal(random_hose.tilt_exponent)
    largest = max(range(n), key=margins.__getitem__)
    total = sum(margins)
    top = margins[largest]
    rest = total - top
    gap = rest - top
    near_star = 0 < gap <= rest / 10**12
    balanced_metro = None
    if random_hose.exclude_same_metro:
        by_metro = defaultdict(Fraction)
        for dc, margin in zip(dcs, margins, strict=True):
            by_metro[dc.place] += margin
        metro = max(by_metro, key=by_metro.__getitem__)
        twice_largest = 2 * by_metro[metro]
        if twice_largest > total:
            raise ValueError(
                f"random_hose margins are infeasible: metro {metro!r} exceeds all other metros combined"
            )
        if twice_largest == total:
            balanced_metro = metro
        near_star = (
            near_star and balanced_metro is None and by_metro[dcs[largest].place] == top
        )
    if gap < 0:
        raise ValueError(
            "random_hose margins are infeasible: one DC exceeds all peers combined"
        )
    for i, a in enumerate(dcs):
        for j, b in enumerate(dcs):
            if i == j or (keep is not None and (min(i, j), max(i, j)) not in keep):
                continue
            if random_hose.exclude_same_metro and a.place == b.place:
                continue
            if balanced_metro is not None and balanced_metro not in (a.place, b.place):
                # This metro uses all the sending and receiving capacity outside it.
                continue
            value = Fraction(1, 10**9) + Fraction(rng.random())
            if tilt_exponent > 0:
                value *= _power(1 / _power(distances[i][j], beta), tilt_exponent)
            weights[i, j] = float(value)
    if gap == 0 or near_star:
        # At equality only a star can meet the margins. Close to that boundary
        # use its shape as the numerical fit would, without rounding the rates.
        star = {}
        for peer, margin in enumerate(margins):
            if peer == largest or not margin:
                continue
            if weights[largest, peer] <= 0 or weights[peer, largest] <= 0:
                raise ValueError(
                    "random_hose support is infeasible for the requested margins"
                )
            star[min(largest, peer), max(largest, peer)] = 2 * margin
        return star
    matrix = _fit_random_hose(weights, np.array(margins, dtype=float)).tolist()
    pairs = {}
    for i in range(n):
        for j in range(i + 1, n):
            if weight := Fraction(matrix[i][j]) + Fraction(matrix[j][i]):
                pairs[i, j] = weight
    return pairs


def _pair_rates(
    pairs: _Rates,
    offered: Fraction,
    shares: _Shares,
    step: Fraction,
    policy: str,
    *,
    rng: random.Random | None = None,
    sigma: Fraction = Fraction(0),
) -> Iterator[tuple[int, int, int, Fraction]]:
    for priority, ratio in shares:
        total = offered * ratio
        if total <= 0:
            continue
        weights = pairs
        if rng is not None and sigma > 0:
            weights = {}
            for pair, value in pairs.items():
                draw = rng.lognormvariate(float(-(sigma**2) / 2), float(sigma))
                if not math.isfinite(draw):
                    raise ValueError("gravity jitter produced an invalid total")
                weights[pair] = value * Fraction(draw)
        weight = sum(weights.values(), Fraction())
        if weight <= 0:
            raise ValueError("traffic distribution has no positive pair weight")
        allocations = {pair: total * value / weight for pair, value in weights.items()}
        for (i, j), value in _quantize(allocations, total, step, policy).items():
            each = value / 2
            if each > 0:
                yield priority, i, j, each
                yield priority, j, i, each


def _uniform_rates(
    n: int, offered: Fraction, shares: _Shares
) -> Iterator[tuple[int, int, int, Fraction]]:
    if offered == 0:
        return
    if n < 2:
        raise ValueError(
            "uniform traffic with positive offer requires at least two DCs"
        )
    for priority, ratio in shares:
        if ratio > 0:
            rate = offered * ratio / (n * (n - 1))
            for i in range(n):
                for j in range(n):
                    if i != j:
                        yield priority, i, j, rate


def _matrix(
    dcs: list[_DC],
    rates: Iterator[tuple[int, int, int, Fraction]],
    distances: _Distances | None = None,
    units_per_kilometre: int = 1,
    *,
    pair_sets: bool,
) -> _Matrix:
    """Write a demand for each direction and priority.

    With ``pair_sets`` the demands of one pair of DCs form a set, so that a rule on
    the sets, such as one with an uncertain scale, applies to the pair as a whole.
    """
    matrix = {}
    pairs: dict[_Pair, dict[str, object]] = {}
    for index, (priority, i, j, rate) in enumerate(rates, 1):
        value = rate.numerator if rate.denominator == 1 else float(rate)
        entry: dict[str, object] = {
            "source": dcs[i].address,
            "destination": dcs[j].address,
            "priority": priority,
            "rate": value,
        }
        if distances is not None:
            entry["attrs"] = {
                "euclidean_distance": math.ceil(distances[i][j] * units_per_kilometre)
            }
        matrix[f"pair-{index}"] = entry
        way = "there" if i < j else "back"
        pairs.setdefault((min(i, j), max(i, j)), {})[f"{way}-p{priority}"] = entry
    if pair_sets:
        return {
            f"pair-{index}": {"demands": demands}
            for index, demands in enumerate(pairs.values(), 1)
        }
    return matrix


def _generate(
    network: Model,
    *,
    model: str,
    seed: int,
    dc_power: dict[str, int | float],
    rate_per_power: int | float,
    matrix: str = "default",
    pair_sets: bool = False,
    priority_ratios: dict[str, int | float] | None = None,
    samples: int = 1,
    rounding: float = 0.0,
    rounding_policy: str = "nearest",
    gravity: dict[str, object] | None = None,
    random_hose: dict[str, object] | None = None,
    target_crs: str | None = None,
    coordinate_precision: int | None = None,
) -> _WrittenDemands:
    if model not in ("uniform", "gravity", "random_hose"):
        raise ValueError(f"unknown traffic model {model!r}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    if not isinstance(matrix, str) or not matrix:
        raise ValueError("matrix must be a nonempty string")
    if not isinstance(pair_sets, bool):
        raise ValueError("pair_sets must be a boolean")
    _positive_integer(samples, "samples")
    rate = decimal(_number(rate_per_power, "rate_per_power"))
    step = decimal(_number(rounding, "rounding"))
    if rounding_policy not in ("nearest", "ceil", "floor"):
        raise ValueError(f"unknown rounding_policy {rounding_policy!r}")
    if model != "random_hose" and samples != 1:
        raise ValueError("only random_hose uses samples")
    if (model != "gravity" and gravity is not None) or (
        model != "random_hose" and random_hose is not None
    ):
        raise ValueError("traffic options must belong to the selected model")
    if model == "uniform" and (step or rounding_policy != "nearest"):
        raise ValueError("uniform does not round pair rates")
    g = _options(_Gravity, {} if gravity is None else gravity, "gravity")
    h = _options(_RandomHose, {} if random_hose is None else random_hose, "random_hose")
    shares = _priorities(priority_ratios)
    dcs = _inventory(network, dc_power)
    power = sum((dc.power for dc in dcs), Fraction())
    offer = power * rate
    if offer > sys.float_info.max:
        raise ValueError("offered traffic must be a finite nonnegative number")
    if model == "uniform":
        if target_crs is not None or coordinate_precision is not None:
            raise ValueError("uniform does not project metro centres")
        rows = _matrix(
            dcs, _uniform_rates(len(dcs), offer, shares), pair_sets=pair_sets
        )
        return {matrix: {"demands": rows}} if rows else {}

    project, precision = _projector(target_crs, coordinate_precision)
    if not dcs:
        return {}
    if model == "random_hose" and offer == 0:
        return {}
    dcs = _metro_dcs(network, dcs)
    xy = _coordinates(network, dcs, project, precision)
    units_per_kilometre = _units_per_kilometre(network)
    minimum = g.min_distance if model == "gravity" else h.min_distance
    distances = _distances(
        xy, Fraction(1) if minimum is None else decimal(minimum) / units_per_kilometre
    )
    if model == "gravity":
        pairs = _gravity_weights(dcs, distances, g)
        rates = _pair_rates(
            pairs,
            offer,
            shares,
            step,
            rounding_policy,
            rng=random.Random(seed),
            sigma=decimal(g.jitter_stddev),
        )
        rows = _matrix(dcs, rates, distances, units_per_kilometre, pair_sets=pair_sets)
        return {matrix: {"demands": rows}} if rows else {}

    # Fit the shape at unit total, independently of the offer.
    margins = [dc.power / power for dc in dcs]
    matrices = {}
    for sample in range(1, samples + 1):
        rng = random.Random(seed * 1000003 + sample)
        pairs = _random_hose_pairs(dcs, distances, h, margins, rng)
        if h.carve_top_k is not None:
            keep = set(_top_pairs(pairs, h.carve_top_k))
            pairs = _random_hose_pairs(dcs, distances, h, margins, rng, keep)
        name = matrix if samples == 1 else f"{matrix}_{sample}"
        rates = _pair_rates(pairs, offer, shares, step, rounding_policy)
        rows = _matrix(dcs, rates, distances, units_per_kilometre, pair_sets=pair_sets)
        if rows:
            matrices[name] = {"demands": rows}
    return matrices


def _has_reference(value: object) -> bool:
    if isinstance(value, dict):
        return any(_has_reference(child) for child in value.values())
    if isinstance(value, list):
        return any(_has_reference(child) for child in value)
    return isinstance(value, str) and "$" in value


def _demand_records(demands: object) -> Iterator[tuple[str, Mapping[str, object]]]:
    assert isinstance(demands, dict)
    for name, record in demands.items():
        yield name, record
        if "demands" in record:
            yield from _demand_records(record["demands"])


def _check_literal_demands(demands: object, filename: str) -> bool:
    message = (
        f"{filename}: traffic demands use references, blueprint or expand; "
        "materialize the matrix first"
    )
    if _has_reference(demands):
        raise ValueError(message)
    has_distance = False
    for name, record in _demand_records(demands):
        if "$" in name or "blueprint" in record or "expand" in record:
            raise ValueError(message)
        attrs = record.get("attrs")
        if isinstance(attrs, dict) and "euclidean_distance" in attrs:
            has_distance = True
    return has_distance


def _traffic(model: Model, /, *, file: Model | None = None, **parameters) -> Model:
    """Replace demands with generated traffic matrices or replay them from a model file."""
    document = cast(dict[str, object], model_document(model))
    if file is None:
        return build_model({**document, "demands": _generate(model, **parameters)})
    saved = model_document(file)
    (source,) = file.sources
    if "demands" not in saved:
        raise ValueError(f"{source.name}: a traffic file must contain demands")
    demands = saved["demands"]
    has_distance = _check_literal_demands(demands, source.name)
    source_unit = file.units.effective_rate
    target_unit = model.units.effective_rate
    if source_unit != target_unit:
        raise ValueError(
            f"{source.name}: traffic rate unit {source_unit!r} differs "
            f"from recipe rate unit {target_unit!r}"
        )
    if has_distance:
        source_length = file.units.effective_length
        target_length = model.units.effective_length
        if source_length != target_length:
            raise ValueError(
                f"{source.name}: traffic length unit {source_length!r} differs "
                f"from recipe length unit {target_length!r} for attrs.euclidean_distance"
            )
    return build_model({**document, "demands": demands})


class _TrafficStep(_ModelFileStep):
    def option_names(self) -> tuple[str, ...]:
        return (*self.files, *tuple(signature(_generate).parameters)[1:])

    def _file_parameters(self, parameters: Mapping[str, object]) -> tuple[str, ...]:
        if "file" not in parameters:
            return ()
        if len(parameters) != 1:
            raise ValueError(
                "traffic file cannot be combined with generation parameters"
            )
        return self.files


traffic: Step = _TrafficStep(
    _traffic, reads=("physical", "network.nodes"), writes=("demands",), files=("file",)
)
