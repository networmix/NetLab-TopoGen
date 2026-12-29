"""One form for the dotted and the nested spelling of a record."""

from collections.abc import Mapping


def nested(value: object) -> object:
    """Write `attrs.kind: x` as `attrs: {kind: x}`, at every level.

    A model that reads a map or a list from `vars` keeps the form of its source.
    Once nothing reads one, all its sections are written in the nested form.
    """
    if isinstance(value, (list, tuple)):
        return [nested(item) for item in value]
    if not isinstance(value, Mapping):
        return value
    result: dict[object, object] = {}
    for key, item in value.items():
        item = nested(item)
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
