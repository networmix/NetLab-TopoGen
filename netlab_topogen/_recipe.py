"""Run ordered steps that each turn a validated model into the next one."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from netlab_model import (
    MODEL_SECTIONS,
    Document,
    Index,
    Model,
    Place,
    Refused,
    build_model,
    build_session,
    model_document,
    read_document,
    write_model,
)

from ._add import Origins, insert
from ._failure_pools import FailurePools, failure_pools

_Document = dict[str, object]
_Parameters = Mapping[str, object]
Capacity = int | float | dict[str, int | float]
_MISSING = object()


@dataclass(frozen=True, slots=True)
class RecipePosition:
    """Zero-based recipe entry and its step name, when the entry supplies one."""

    index: int
    name: str | None


@dataclass(frozen=True, slots=True)
class Step:
    """A function from a model to a model, its required and writable sections, and its file parameters.

    The function takes the model positionally and the entry's parameters by
    keyword. A custom Step receives the bytes of each declared input file.
    Built-in steps that read a NetLab-Model file receive the parsed model.
    Return the validated model or return the input unchanged.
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

    def _answer(
        self, before: Model, after: Model, record: Sequence[StepRecord]
    ) -> _StepAnswer:
        """What the step adds to its record, given the entries before it."""
        return {}


class _ModelFileStep(Step):
    def _file_argument(self, path: str | Path, data: bytes) -> Model:
        return build_model(read_document(data, name=str(path)))


class _AddStep(Step):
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


class StepRecord(_StepAnswer):
    """A recipe step's parameters, digests and recorded results."""

    name: str
    parameters: _Document
    input_digest: str
    input_digests: dict[str, str]
    output_digest: str
    failure_pools: NotRequired[FailurePools]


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
        if not _same(old, new):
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
    if name is not None:
        error.add_note(f"recipe[{index}][{name!r}]")


def run(
    recipe: Iterable[Mapping[str, _Parameters]],
    *,
    steps: Mapping[str, Step],
    start: Model | None = None,
    prefix: Sequence[StepRecord] = (),
    origins: Origins | None = None,
    checkpoint: Callable[[Model, list[StepRecord]], None] | None = None,
) -> tuple[Model, list[StepRecord]]:
    """Return the final model and its step records, the last with final failure pools.

    Each step receives the previous step's model, starting from ``start`` (an empty
    model when omitted). A step may write only the sections it declares: the written
    documents before and after the step differ nowhere else.
    To continue a recipe, pass its remaining entries, the matching model as
    ``start`` and its preceding records as ``prefix``. The written model's digest
    must match the prefix's last ``output_digest``. Pass the same
    ``origins`` tracker (or a copy) to preserve earlier declaration locations.
    ``checkpoint`` observes the model and the current record after each new step.
    Copy the record entries to retain them and copy the tracker before running another branch.
    """
    if isinstance(recipe, (Mapping, Set, str, bytes)):
        raise ValueError("recipe must be an ordered iterable of step entries")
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
            if document_digest != record[-1]["output_digest"]:
                raise ValueError(
                    "start model digest does not match the prefix's last output_digest"
                )
            record[-1].pop("failure_pools", None)
        for index, entry in enumerate(recipe, len(record)):
            if document_digest is None:
                try:
                    document_digest = _written_digest(model)
                except Exception as exc:
                    exc.add_note("start")
                    raise
            location = f"recipe[{index}]"
            name = None
            try:
                if not isinstance(entry, Mapping) or len(entry) != 1:
                    raise ValueError(f"{location}: expected a mapping naming one step")
                ((key, parameters),) = entry.items()
                if not isinstance(key, str) or not key.strip():
                    raise ValueError(
                        f"{location}: expected a nonempty step name, got {key!r}"
                    )
                name = key
                if name not in steps:
                    raise ValueError("no step definition")
                if not isinstance(parameters, Mapping):
                    raise ValueError("expected a parameter mapping")
                step = steps[name]
                if step.reads and document is None:
                    document = cast(_Document, model_document(model))
                for section in step.reads:
                    if _section(document, section) is _MISSING:
                        raise ValueError(f"missing required section {section!r}")
                arguments, recorded, input_digests = _arguments(parameters, step)
                position = Place("<recipe>", key_path=("recipe", Index(index), name))
                file = arguments.get("file") if isinstance(step, _AddStep) else None
                try:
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
                answer = step._answer(model, after, record)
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
            last = record[-1]
            try:
                last["failure_pools"] = failure_pools(model)
            except ValueError as exc:
                _locate_error(exc, len(record) - 1, last["name"])
                raise
        return model, record
