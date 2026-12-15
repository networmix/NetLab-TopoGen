"""Read a geography model file as a recipe step."""

from netlab_model import (
    Absent,
    Model,
    Refused,
    State,
    Table,
    build_model,
    model_document,
)

from ._recipe import Step, _ModelFileStep

_CARRIER_KINDS = ("segment", "access")
_TIME_FIELDS = {
    "delay",
    "delay_per_length",
    "mitigation_time",
    "time_to_failure",
    "time_to_repair",
}


def _check_geography(table: Table) -> None:
    if not table:
        return
    rows = range(len(table))
    kinds = table.column("attrs.kind").decode(rows)
    ends = table.effective("ends").value.state
    lengths = table.column("length").state
    chains = table.relation("segments")

    for row, name in enumerate(table.addresses):
        corridor = chains.state[row] == State.STATED
        place = ends[row] != State.STATED and not corridor
        leaf_carrier = not (place or corridor)
        kind = kinds[row]
        if kind in _CARRIER_KINDS and not leaf_carrier:
            raise ValueError(f"{name!r}: only a carrier may have attrs.kind: {kind}")
        if kind == "metro" and not place:
            raise ValueError(f"{name!r}: only a place may have attrs.kind: metro")
        if leaf_carrier and kind not in _CARRIER_KINDS:
            raise ValueError(
                f"{name!r}: write attrs.kind: segment or access on a carrier"
            )
        if leaf_carrier and lengths[row] != State.STATED:
            raise ValueError(f"{name!r}: write length on a carrier")
    for row, name in enumerate(table.addresses):
        if chains.state[row] == State.STATED:
            for part in chains.targets_at(row):
                if kinds[part] not in _CARRIER_KINDS:
                    raise ValueError(
                        f"{name!r}: {table.addresses[part]!r} is not a segment or access carrier"
                    )


def _length_unit(model: Model) -> str:
    unit = model.units.length
    if isinstance(unit, Absent):
        return "km"
    assert isinstance(unit.value, str)
    return unit.value


def _units_per_kilometre(model: Model) -> int:
    return 1000 if _length_unit(model) == "m" else 1


def _time_unit(model: Model) -> str:
    unit = model.units.time
    if isinstance(unit, Absent):
        return "s"
    assert isinstance(unit.value, str)
    return unit.value


def _declares_time(physical: object) -> bool:
    # Inspect declarations so that a family with no rows retains its unit too.
    return isinstance(physical, dict) and any(
        not _TIME_FIELDS.isdisjoint(record) or _declares_time(record.get("physical"))
        for record in physical.values()
        if isinstance(record, dict)
    )


def _read_geography(model: Model, /, *, file: Model) -> Model:
    document = model_document(model)
    geography_document = model_document(file)
    (source,) = file.sources
    try:
        sections = geography_document.keys()
        if "physical" not in sections or sections - {"physical", "units"}:
            raise ValueError(
                "a geography file must contain physical and may also contain units"
            )
        source_unit, recipe_unit = _length_unit(file), _length_unit(model)
        if source_unit != recipe_unit:
            raise ValueError(
                f"geography length unit {source_unit!r} differs "
                f"from recipe length unit {recipe_unit!r}"
            )
        _check_geography(file.physical)
        physical = geography_document["physical"]
        source_time, recipe_time = _time_unit(file), _time_unit(model)
        if source_time != recipe_time and _declares_time(physical):
            raise ValueError(
                f"geography time unit {source_time!r} differs "
                f"from recipe time unit {recipe_time!r}"
            )
    except ValueError as error:
        raise ValueError(f"{source.name}: {error}") from None
    try:
        return build_model({**document, "physical": physical})
    except Refused as error:
        error.add_note(f"geography file: {source.name}")
        raise


geography: Step = _ModelFileStep(_read_geography, writes=("physical",), files=("file",))
