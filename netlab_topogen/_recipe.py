"""Run ordered steps that each turn a validated model into the next one."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from inspect import Parameter, signature
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from netlab_model import (
    MODEL_SECTIONS,
    Document,
    Index,
    Model,
    Place,
    Refusal,
    Refused,
    build_model,
    build_session,
    model_document,
    read_document,
    write_model,
)

from ._add import Origins, insert
from ._failure_pools import FailurePools, failure_pools
from ._site_split import OPTION, check_assumed_split

_Document = dict[str, object]
_Parameters = Mapping[str, object]
Capacity = int | float | dict[str, int | float]
_MISSING = object()


@dataclass(frozen=True, slots=True)
class RecipePosition:
    """The zero-based index of a recipe entry and its step name, or None without one."""

    index: int
    name: str | None


@dataclass(frozen=True, slots=True)
class Step:
    """A recipe step: a function and what it may read and write.

    The function receives the model as its first positional argument and the
    parameters of the recipe entry as keyword arguments. It returns a validated
    model, which can be its input unchanged.

    ``reads`` names the sections that the model must contain, and ``writes`` those
    that the function may add, replace or remove, such as ``network.nodes``.
    ``files`` names the parameters that are paths of input files. The function
    receives the bytes of such a file in place of its path.
    """

    function: Callable[..., Model]
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    files: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field in ("reads", "writes", "files"):
            if isinstance(getattr(self, field), str):
                raise TypeError(f"{field} must be a sequence of names, not a string")

    def _file_argument(self, path: str | Path, data: bytes) -> object:
        return data

    def _file_parameters(self, parameters: _Parameters) -> tuple[str, ...]:
        return self.files

    def option_names(self) -> tuple[str, ...] | None:
        """Return the option names checked before running this step.

        None means no fixed list is declared. This describes top-level names.
        The step checks which combinations and values it accepts.
        """
        try:
            parameters = signature(self.function).parameters.values()
        except (TypeError, ValueError):
            # Some extension callables publish no Python signature.
            return None
        if any(p.kind == Parameter.VAR_KEYWORD for p in parameters):
            return None
        return tuple(
            p.name
            for i, p in enumerate(parameters)
            if p.kind == Parameter.KEYWORD_ONLY
            or (i > 0 and p.kind == Parameter.POSITIONAL_OR_KEYWORD)
        )

    def check_options(self, name: str, parameters: _Parameters) -> None:
        """Check option names before binding values or reading input files."""
        options = self.option_names()
        if options is None:
            return
        for key in parameters:
            if isinstance(key, str) and key not in options:
                choices = ", ".join(options) or "no options"
                message = f"unknown option {key!r}. Step {name!r} accepts {choices}."
                if isinstance(self, _AddStep):
                    # Inline sections have their own source locations.
                    place = Place("<add>", key_path=(key,))
                    raise Refused((Refusal("unknown-key", message, (place,)),))
                raise TypeError(message)

    def _answer(
        self,
        before: Model,
        after: Model,
        record: Sequence[StepRecord],
        parameters: _Parameters,
    ) -> _StepAnswer:
        """What the step adds to its record, given the entries before it."""
        return {}


class _ModelFileStep(Step):
    def _file_argument(self, path: str | Path, data: bytes) -> Model:
        return build_model(read_document(data, name=str(path)))


class _AddStep(Step):
    def option_names(self) -> tuple[str, ...]:
        return (*self.files, *MODEL_SECTIONS)

    def _file_argument(self, path: str | Path, data: bytes) -> Document:
        return read_document(data, name=str(path))

    def _file_parameters(self, parameters: _Parameters) -> tuple[str, ...]:
        if "file" not in parameters:
            return ()
        if len(parameters) != 1:
            raise ValueError("add file cannot be combined with inline sections")
        return self.files


add: Step = _AddStep(insert, writes=MODEL_SECTIONS, files=("file",))


class CapacityChange(TypedDict):
    before: Capacity
    after: Capacity


class _StepAnswer(TypedDict):
    augmented_links: NotRequired[dict[str, CapacityChange]]
    unused_names: NotRequired[dict[str, list[str]]]
    assumptions: NotRequired[dict[str, object]]


class StepRecord(_StepAnswer):
    """What ``run`` records about one step: its parameters, digests and results."""

    name: str
    parameters: _Document
    input_digest: str
    input_digests: dict[str, str]
    output_digest: str
    failure_pools: NotRequired[FailurePools]


_IS_DIGEST = re.compile("sha256:[0-9a-f]{64}").fullmatch
_RESULTS = ("failure_pools", "augmented_links", "unused_names", "assumptions")


def _digest(data: bytes) -> str:
    return "sha256:" + sha256(data).hexdigest()


def _written_digest(model: Model) -> str:
    return _digest(write_model(model, compact=True).encode("utf-8"))


def _start(start: Model | None) -> Model:
    if start is not None and not isinstance(start, Model):
        raise TypeError(f"start must be a Model, got {type(start).__name__}")
    try:
        return build_model({}) if start is None else start
    except Exception as exc:
        exc.add_note("start")
        raise


def _section(document: object, section: str) -> object:
    for key in section.split("."):
        if not isinstance(document, Mapping) or key not in document:
            return _MISSING
        document = document[key]
    return document


def _same(before: object, after: object, *, mapping_order: bool = True) -> bool:
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        old_keys, new_keys = list(before), list(after)
        if not mapping_order:
            old_keys.sort(key=repr)
            new_keys.sort(key=repr)
        return _same(old_keys, new_keys) and all(
            _same(value, after[key], mapping_order=mapping_order)
            for key, value in before.items()
        )
    if isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)):
        return len(before) == len(after) and all(
            _same(a, b, mapping_order=mapping_order)
            for a, b in zip(before, after, strict=True)
        )
    if isinstance(before, float) and isinstance(after, float):
        return before.hex() == after.hex()
    return type(before) is type(after) and before == after


def _nested(value: object) -> object:
    """Write `attrs.kind: x` as `attrs: {kind: x}`, at every level.

    A model that reads a map or a list from `vars` keeps the form of its source.
    Once nothing reads one, all its sections are written in the nested form.
    """
    if isinstance(value, (list, tuple)):
        return [_nested(item) for item in value]
    if not isinstance(value, Mapping):
        return value
    result: dict[object, object] = {}
    for key, item in value.items():
        item = _nested(item)
        steps = key.split(".") if isinstance(key, str) else [key]
        for step in reversed(steps[1:]):
            item = {step: item}
        _merge(result, steps[0], item)
    return result


def _merge(fields: dict[object, object], key: object, value: object) -> None:
    old = fields.get(key)
    if isinstance(old, dict) and isinstance(value, dict):
        for name, item in value.items():
            _merge(old, name, item)
    else:
        fields[key] = value


def _check_writes(
    before: Mapping[str, object],
    after: Mapping[str, object],
    writes: tuple[str, ...],
    prefix: str = "",
) -> None:
    # Adding, removing or moving a declared section does not reorder the
    # unchanged siblings relative to each other.
    fixed = {key for key in before.keys() & after.keys() if prefix + key not in writes}
    old_order = [key for key in before if key in fixed]
    new_order = [key for key in after if key in fixed]
    for old_key, new_key in zip(old_order, new_order, strict=True):
        if old_key != new_key:
            raise ValueError(f"undeclared write to section {prefix + old_key!r}")

    for key in sorted(before.keys() | after.keys()):
        section = prefix + key
        if section in writes:
            continue
        old, new = before.get(key, _MISSING), after.get(key, _MISSING)
        child_prefix = section + "."
        if any(path.startswith(child_prefix) for path in writes):
            # A declared child can bring along its parent mapping, but not an
            # otherwise empty parent or changes to its siblings.
            if isinstance(old, Mapping) and (
                isinstance(new, Mapping) or (old and new is _MISSING)
            ):
                _check_writes(
                    old, new if isinstance(new, Mapping) else {}, writes, child_prefix
                )
                continue
            if old is _MISSING and isinstance(new, Mapping) and new:
                _check_writes({}, new, writes, child_prefix)
                continue
        if not _same(old, new) and not _same(_nested(old), _nested(new)):
            raise ValueError(f"undeclared write to section {section!r}")


def _arguments(
    parameters: _Parameters, step: Step
) -> tuple[_Document, _Document, dict[str, str]]:
    files = step._file_parameters(parameters)
    recorded = {key: value for key, value in parameters.items() if key not in files}
    message = "non-file parameters must use plain JSON values"
    try:
        encoded = json.dumps(recorded, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise type(error)(message) from None
    plain = json.loads(encoded)
    if not _same(recorded, plain):
        raise TypeError(message)
    arguments = deepcopy(plain)
    digests: dict[str, str] = {}
    for key in files:
        path = parameters.get(key)
        if not isinstance(path, (str, Path)):
            raise ValueError(f"input file parameter {key!r} requires a path")
        data = Path(path).read_bytes()
        arguments[key] = step._file_argument(path, data)
        digests[key] = _digest(data)
    return arguments, plain, digests


def _locate_error(error: Exception, index: int, name: str | None) -> None:
    error.recipe_position = RecipePosition(index, name)  # pyright: ignore[reportAttributeAccessIssue]
    error.add_note(f"recipe[{index}]" + ("" if name is None else f"[{name!r}]"))


def _parameter_values(parameters: _Parameters) -> _Parameters:
    # A generator may change the same map for its next entry.
    values = dict(parameters)
    try:
        return deepcopy(values)
    except Exception:
        # No plain value does this: the step refuses it at its turn.
        return values


def _entries(
    recipe: object, steps: Mapping[str, Step], first: int = 0
) -> list[tuple[int, str, _Parameters]]:
    if isinstance(recipe, (Mapping, Set, str, bytes)) or not isinstance(
        recipe, Iterable
    ):
        raise ValueError("recipe must be an ordered iterable of step entries")
    entries = []
    for index, entry in enumerate(recipe, first):
        name = None
        try:
            if not isinstance(entry, Mapping):
                raise ValueError("expected a mapping naming one step")
            if len(entry) != 1:
                names = ", ".join(map(str, entry)) or "none"
                raise ValueError(f"expected one step, got {names}")
            ((key, parameters),) = entry.items()
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"expected a nonempty step name, got {key!r}")
            name = key
            if name not in steps:
                raise ValueError("no step definition")
            if not isinstance(parameters, Mapping):
                raise ValueError("expected a parameter mapping")
        except ValueError as exc:
            _locate_error(exc, index, name)
            raise
        entries.append((index, name, _parameter_values(parameters)))
    return entries


def check_recipe(recipe: Iterable[object], steps: Mapping[str, Step]) -> None:
    """Check that each entry maps the name of one of *steps* to its parameters.

    ``run`` makes the same check before it calls the first step. The parameters
    themselves are checked only by the step when it runs. A malformed entry raises
    a ``ValueError`` whose ``recipe_position`` is the ``RecipePosition`` of the entry.
    """
    _entries(recipe, steps)


def check_records(
    records: Sequence[Mapping[str, object]], *, model_digest: str | None = None
) -> None:
    """Check the fields of step records and that each continues the one before.

    With *model_digest*, the last record must also end with the model of that
    digest. ``run`` checks its ``prefix`` in this way against the start model. A
    ``ValueError`` names the record that fails.
    """
    if not isinstance(records, Sequence) or not records:
        raise ValueError("expected a nonempty list of step records")
    previous, where = None, ""
    for index, record in enumerate(records):
        where = f"record[{index}]"
        if not isinstance(record, Mapping):
            raise ValueError(f"{where}: expected a mapping")
        if unknown := [key for key in record if key not in StepRecord.__annotations__]:
            raise ValueError(f"{where}: unknown field {unknown[0]!r}")
        name = record.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{where}: expected a nonempty step name, got {name!r}")
        where += f"[{name!r}]"
        results = (field for field in _RESULTS if field in record)
        for field in ("parameters", "input_digests", *results):
            value = record.get(field)
            if not isinstance(value, Mapping) or any(
                type(key) is not str for key in value
            ):
                raise ValueError(f"{where}: {field} must map names to values")
        first, last = record.get("input_digest"), record.get("output_digest")
        for digest in (first, last, *cast(_Document, record["input_digests"]).values()):
            if not isinstance(digest, str) or not _IS_DIGEST(digest):
                raise ValueError(f"{where}: {digest!r} is not a SHA-256 digest")
        if previous is not None and first != previous:
            raise ValueError(
                f"{where}: does not continue the digest of the step before"
            )
        previous = last
    if model_digest is not None and previous != model_digest:
        raise ValueError(f"{where}: output_digest does not match the model")


def _check_assumptions(model: Model, record: Sequence[StepRecord]) -> None:
    for index, entry in enumerate(record):
        parameters = entry["parameters"]
        if "assumptions" in entry and parameters.get(OPTION) is None:
            recorded = cast(
                Mapping[str, _Parameters], entry["assumptions"].get("domains", {})
            )
            try:
                check_assumed_split(model, parameters, recorded)
            except ValueError as exc:
                # The step has returned, so only the type says that its input is refused.
                error = Refused((Refusal("invalid-recipe", str(exc)),))
                _locate_error(error, index, entry["name"])
                raise error from exc


def run(
    recipe: Iterable[Mapping[str, _Parameters]],
    *,
    steps: Mapping[str, Step],
    start: Model | None = None,
    prefix: Sequence[StepRecord] = (),
    origins: Origins | None = None,
    checkpoint: Callable[[Model, list[StepRecord]], None] | None = None,
) -> tuple[Model, list[StepRecord]]:
    """Run the steps of a recipe and return the final model and the step records.

    Each step receives the model of the previous one. The first receives ``start``,
    or an empty model without it. ``run`` checks the form of all entries before it
    calls the first step, as ``check_recipe`` does, and refuses a step that changes
    a section outside its ``writes``. It also refuses a final model whose routing
    divides the traffic in another way than ``sizing`` assumed without being told. The
    last record also has the failure pools of the final model.

    To continue an earlier run, pass the remaining entries, the model it returned as
    ``start`` and its records as ``prefix``. The records must form a chain that ends
    at that model, as ``check_records`` checks. To keep the locations of earlier
    declarations in refusals, also pass the ``origins`` tracker of that run, or a copy
    of it if several runs continue from the same point.

    ``checkpoint`` is called with the model and the record after each new step. The
    record is still extended afterwards, so copy its entries to keep them.
    """
    entries = _entries(recipe, steps, len(prefix))
    if prefix and start is None:
        raise ValueError("prefix requires its matching start model")
    model = _start(start)
    if origins is None and any(isinstance(s, _AddStep) for s in steps.values()):
        origins = Origins(model)
    del start
    # A decorator's wrapper would keep the start model until the recipe ends.
    with build_session():
        document: _Document | None = None
        record = [step.copy() for step in prefix]
        document_digest = None
        if record:
            document_digest = _written_digest(model)
            check_records(prefix, model_digest=document_digest)
            record[-1].pop("failure_pools", None)
        for index, name, parameters in entries:
            if document_digest is None:
                try:
                    document_digest = _written_digest(model)
                except Exception as exc:
                    exc.add_note("start")
                    raise
            try:
                step = steps[name]
                if step.reads and document is None:
                    document = cast(_Document, model_document(model))
                for section in step.reads:
                    if _section(document, section) is _MISSING:
                        raise ValueError(f"missing required section {section!r}")
                position = Place("<recipe>", key_path=("recipe", Index(index), name))
                file = None
                try:
                    step.check_options(name, parameters)
                    arguments, recorded, input_digests = _arguments(parameters, step)
                    if isinstance(step, _AddStep):
                        file = arguments.get("file")
                    after = step.function(model, **arguments)
                except Refused as error:
                    if origins is None or not isinstance(step, _AddStep):
                        raise
                    rules = model_document(model).get("rules", [])
                    raise origins.locate(
                        error, position, file, len(cast(list, rules))
                    ) from error
                del arguments
                if not isinstance(after, Model):
                    raise TypeError(
                        f"a step must return a Model, got {type(after).__name__}"
                    )
                answer = step._answer(model, after, record, recorded)
                output_digest = document_digest
                if after is not model:
                    if document is None:
                        document = cast(_Document, model_document(model))
                    next_document = cast(_Document, model_document(after))
                    _check_writes(document, next_document, step.writes)
                    if origins is not None:
                        origins.remember(document, next_document, position, file)
                    model, document = after, next_document
                    output_digest = _written_digest(model)
            except Exception as exc:
                _locate_error(exc, index, name)
                raise
            record.append(
                {
                    "name": name,
                    "parameters": recorded,
                    "input_digest": document_digest,
                    "input_digests": input_digests,
                    "output_digest": output_digest,
                    **answer,
                }
            )
            document_digest = output_digest
            if checkpoint is not None:
                checkpoint(model, record)
        if record:
            _check_assumptions(model, record)
            last = record[-1]
            try:
                last["failure_pools"] = failure_pools(model)
            except ValueError as exc:
                _locate_error(exc, len(record) - 1, last["name"])
                raise
        return model, record
