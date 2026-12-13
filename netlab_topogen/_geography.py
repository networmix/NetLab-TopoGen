"""Read a geography model file as a recipe step."""

from collections.abc import Mapping

from netlab_model import Model, State, Table, build_model, model_document

from ._recipe import Step, _ModelFileStep

_CARRIER_KINDS = ("segment", "access")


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


def _length_unit(document: Mapping[str, object]) -> str:
    units = document.get("units", {})
    assert isinstance(units, Mapping)
    unit = units.get("length", "km")  # NetLab-Model's default
    assert isinstance(unit, str)
    return unit


def _units_per_kilometre(document: Mapping[str, object]) -> int:
    return 1000 if _length_unit(document) == "m" else 1


def _read_geography(model: Model, /, *, file: Model) -> Model:
    document = model_document(model)
    geography_document = model_document(file)
    try:
        sections = geography_document.keys()
        if "physical" not in sections or sections - {"physical", "units"}:
            raise ValueError(
                "a geography file must contain physical and may also contain units"
            )
        source_unit, recipe_unit = (
            _length_unit(geography_document),
            _length_unit(document),
        )
        if source_unit != recipe_unit:
            raise ValueError(
                f"geography length unit {source_unit!r} differs "
                f"from recipe length unit {recipe_unit!r}"
            )
        _check_geography(file.physical)
    except ValueError as error:
        (source,) = file.sources
        raise ValueError(f"{source.name}: {error}") from None
    return build_model({**document, "physical": geography_document["physical"]})


geography: Step = _ModelFileStep(_read_geography, writes=("physical",), files=("file",))
