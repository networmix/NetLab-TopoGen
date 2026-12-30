"""Read network link lists without supplying missing measurements."""

from __future__ import annotations

import csv
import html
import io
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from math import isfinite
from typing import Any

from netlab_model._grammar import valid_name

from ._link_places import PlaceGroup, group_places

_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_GML = re.compile(
    r'\s+|#[^\n]*|"[^"]*"|[\[\]]|[A-Za-z][A-Za-z0-9_]*|' + _NUMBER.pattern
)
_LIST_DELIMITER = re.compile(r""""(?:[^"\\]|\\.|"")*"|'[^']*'|\\.|[,#]""")


class LinkImportError(ValueError):
    """An invalid field or record. The `line` attribute is the one-based input line."""

    def __init__(self, line: int, message: str) -> None:
        self.line = line
        super().__init__(f"Line {line}: {message}")


@dataclass(frozen=True, slots=True)
class MissingMeasurement:
    """An absent measurement, with its table, record address, field and input line.

    The line is one-based. For missing node coordinates, it is the first mention
    of the node.
    """

    kind: str
    address: str
    field: str
    line: int


@dataclass(frozen=True, slots=True)
class LinkList:
    """An imported model draft, its missing measurements, format and place groups.

    Complete the missing capacities in `document` before building the model.
    The groups in `places` contain only nodes with known coordinates.
    """

    document: dict[str, Any]
    missing: tuple[MissingMeasurement, ...]
    format: str | None = None
    places: tuple[PlaceGroup, ...] = ()


def _number(text: str, line: int, field: str) -> Fraction:
    if len(text) > 400 or not _NUMBER.fullmatch(text):
        raise LinkImportError(line, f"{field} must be a decimal number")
    approx = float(text)
    if not isfinite(approx):
        raise LinkImportError(line, f"{field} must be finite")
    if not approx:
        mantissa = text.lower().partition("e")[0]
        if any(c in "123456789" for c in mantissa):
            raise LinkImportError(line, f"{field} is too small to represent")
        return Fraction(0)
    return Fraction(text)


def _coordinates(lat: str, lon: str, line: int) -> tuple[Fraction, Fraction]:
    a = _number(lat, line, "latitude")
    b = _number(lon, line, "longitude")
    if not (-90 <= a <= 90 and -180 <= b <= 180):
        raise LinkImportError(line, "latitude or longitude is out of range")
    return a, b


def _scalar(value: Fraction, line: int) -> int | float:
    if value.denominator == 1:
        return value.numerator
    number = float(value)
    if Fraction(repr(number)) != value:
        raise LinkImportError(
            line, "capacity cannot be represented exactly as a model number"
        )
    return number


def _node_name(name: str, line: int) -> str:
    if not name.isprintable() or not valid_name(name):
        raise LinkImportError(line, f"{name!r} is not a model node name")
    return name


def _csv_rows(text: str) -> Iterator[tuple[int, list[str], int | None]]:
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    first = True
    width = None
    while True:
        line = reader.line_num + 1
        try:
            row = [value.strip() for value in next(reader)]
        except StopIteration:
            return
        except csv.Error as error:
            raise LinkImportError(line, str(error)) from error
        if not any(row) or row[0].startswith("#"):
            continue
        if first:
            first = False
            header = [value.lower() for value in row]
            if header in (["source", "target"], ["source", "target", "capacity"]):
                width = len(header)
                continue
        yield line, row, width


def _text_rows(text: str) -> Iterator[tuple[int, list[str], None]]:
    for line, source in enumerate(text.splitlines(), 1):
        try:
            row = shlex.split(source, comments=True)
        except ValueError as error:
            raise LinkImportError(line, str(error)) from error
        if row:
            yield line, row, None


def _records(text: str, format: str):
    rows = _csv_rows(text) if format == "csv" else _text_rows(text)
    for line, row, width in rows:
        if width is not None and len(row) > width:
            raise LinkImportError(line, "more columns than the CSV header")
        if width is None and row[0] == "node":
            if len(row) != 4:
                raise LinkImportError(line, "expected node NAME LAT LON")
            yield line, row[1], _coordinates(row[2], row[3], line), None
            continue
        explicit = width is None and row[0] == "link"
        if explicit:
            row = row[1:]
        if (
            format == "text"
            and len(row) >= 3
            and row[1] in {"-", "->", "<->", "--", "–"}
        ):
            row = [row[0], *row[2:]]
            explicit = True
        if len(row) not in (2, 3):
            raise LinkImportError(line, "expected two ends and an optional capacity")
        a, b, *capacity = row
        if (
            not explicit
            and format == "text"
            and capacity
            and _NUMBER.fullmatch(b)
            and _NUMBER.fullmatch(capacity[0])
        ):
            raise LinkImportError(
                line, "ambiguous row, write node NAME LAT LON or link A B CAPACITY"
            )
        rate = (
            _number(capacity[0], line, "capacity") if capacity and capacity[0] else None
        )
        yield line, a, b, rate


def _gml_tokens(text: str) -> Iterator[tuple[int, str]]:
    position, line = 0, 1
    while position < len(text):
        match = _GML.match(text, position)
        if match is None:
            raise LinkImportError(
                line, f"invalid GML at {text[position : position + 20]!r}"
            )
        token = match[0]
        if not (token[0].isspace() or token.startswith("#")):
            yield line, token
        line += token.count("\n")
        position = match.end()


def _has_csv_separator(line: str) -> bool:
    if "," not in line or line.lstrip().startswith("#"):
        return False
    for match in _LIST_DELIMITER.finditer(line):
        if match[0] == ",":
            return True
        if match[0] == "#":
            break
    # A bare CSV field may contain a hash or a quote. A text row with an
    # inline comment has several whitespace-separated fields before its comma.
    try:
        row = next(csv.reader([line], strict=True))
    except csv.Error:
        return False
    return len(row) > 1 and valid_name(row[0].strip())


def _detect_format(text: str) -> str:
    tokens = _gml_tokens(text)
    depth = 0
    try:
        for _, key in tokens:
            if key == "]" and depth:
                depth -= 1
                continue
            if not key[0].isascii() or not key[0].isalpha():
                break
            _, value = next(tokens, (1, ""))
            if value == "[":
                if key == "graph" and depth == 0:
                    return "gml"
                depth += 1
            elif not (value.startswith('"') or _NUMBER.fullmatch(value)):
                break
    except LinkImportError:
        pass
    return (
        "csv" if any(_has_csv_separator(line) for line in text.splitlines()) else "text"
    )


def _gml_graph(text: str) -> list[tuple[int, str, Any]]:
    tokens = iter(_gml_tokens(text))
    stack: list[tuple[int, str, list]] = [(1, "", [])]
    for line, key in tokens:
        if key == "]" and len(stack) > 1:
            line, key, values = stack.pop()
            stack[-1][2].append((line, key, values))
            continue
        if not key[0].isascii() or not key[0].isalpha():
            raise LinkImportError(line, "expected a GML attribute name")
        at, value = next(tokens, (line, ""))
        if value == "[":
            stack.append((line, key, []))
        elif value.startswith('"') or _NUMBER.fullmatch(value):
            stack[-1][2].append(
                (
                    line,
                    key,
                    html.unescape(value[1:-1]) if value.startswith('"') else value,
                )
            )
        else:
            raise LinkImportError(at, f"expected a value for {key}")
    if len(stack) != 1:
        raise LinkImportError(stack[-1][0], "unclosed GML list")
    graphs = [(line, value) for line, key, value in stack[0][2] if key == "graph"]
    if len(graphs) != 1 or not isinstance(graphs[0][1], list):
        raise LinkImportError(1, "expected one GML graph")
    return graphs[0][1]


def _gml_records(text: str):
    graph = _gml_graph(text)
    nodes: dict[str, str] = {}
    labels: set[str] = set()
    edges: list[tuple[int, dict]] = []
    for line, key, body in graph:
        if key == "directed" and body != "0":
            raise LinkImportError(
                line, "a directed GML graph cannot be read as two-way links"
            )
        if key not in {"node", "edge"}:
            continue
        if not isinstance(body, list):
            raise LinkImportError(line, f"expected a list for {key}")
        values = {}
        places = {}
        for at, name, value in body:
            name = name.lower()
            if name in {
                "id",
                "label",
                "latitude",
                "longitude",
                "source",
                "target",
                "linkspeedraw",
            }:
                if name in values or not isinstance(value, str):
                    raise LinkImportError(at, f"expected one scalar {name}")
                values[name] = value
                places[name] = at
        if key == "edge":
            speed = values.pop("linkspeedraw", None)
            if speed is not None:
                at = places["linkspeedraw"]
                rate = _number(speed, at, "LinkSpeedRaw") / 10**9
                if rate < 0:
                    raise LinkImportError(at, "capacity must be nonnegative")
                values["capacity"] = _scalar(rate, at)
            edges.append((line, values))
            continue
        identifier = values.get("id")
        if identifier is None or identifier in nodes:
            raise LinkImportError(line, "expected a unique node id")
        label = values.get("label", identifier)
        _node_name(label, line)
        if label in labels:
            raise LinkImportError(line, f"duplicate node label {label!r}")
        labels.add(label)
        nodes[identifier] = label
        lat, lon = values.get("latitude"), values.get("longitude")
        if (lat is None) != (lon is None):
            raise LinkImportError(line, "latitude and longitude must be given together")
        at = () if lat is None or lon is None else _coordinates(lat, lon, line)
        yield line, label, at, None
    for line, edge in edges:
        if edge.get("source") not in nodes or edge.get("target") not in nodes:
            raise LinkImportError(line, "edge names an unknown or missing node id")
        yield line, nodes[edge["source"]], nodes[edge["target"]], edge.get("capacity")


def read_links(
    data: bytes | str,
    *,
    format: str | None = None,
    places: Mapping[str, tuple[int | float, int | float]] | None = None,
    near_km: float = 30,
) -> LinkList:
    """Read CSV, text or GML into a draft with missing facts and nearby places.

    Omit *format* to detect it from the input. Bytes must be UTF-8. Link rows in
    text and CSV give two ends and an optional capacity in Gb/s. Text and
    headerless CSV also accept node rows with a name, latitude and longitude.
    Undirected GML gives `LinkSpeedRaw` in bits per second. `places` may supply
    a position by exact node name where the input gives none.

    Two positioned nodes at most *near_km* apart by great-circle distance
    join the same group. The default is 30 km. Groups are connected components,
    so A and C can join through B. Each group gives the mean direction of its
    nodes on the sphere and is ordered by its first node name. Nodes without
    coordinates appear in the missing facts. An invalid row raises
    `LinkImportError` with its input line.
    """
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise LinkImportError(
                data.count(b"\n", 0, error.start) + 1, "expected UTF-8"
            ) from error
    else:
        data = data.removeprefix("\ufeff")
    if format is None:
        format = _detect_format(data)
    elif format not in ("csv", "text", "gml"):
        raise ValueError(f"Unknown link list format {format!r}")
    nodes: dict[str, dict] = {}
    links: dict[str, dict] = {}
    first: dict[str, int] = {}
    missing: list[MissingMeasurement] = []
    rows = _gml_records(data) if format == "gml" else _records(data, format)
    for line, a, endpoint, rate in rows:
        _node_name(a, line)
        first.setdefault(a, line)
        node = nodes.setdefault(a, {})
        if isinstance(endpoint, tuple):
            if endpoint:
                if "attrs" in node:
                    raise LinkImportError(
                        line, f"coordinates for {a!r} are stated twice"
                    )
                lat, lon = endpoint
                node["attrs"] = {"lat": float(lat), "lon": float(lon)}
            continue
        b = _node_name(endpoint, line)
        if a == b:
            raise LinkImportError(line, "a link must have two distinct ends")
        first.setdefault(b, line)
        nodes.setdefault(b, {})
        name = f"link-{len(links) + 1}"
        link: dict = {"ends": [a, b]}
        if rate is None:
            missing.append(MissingMeasurement("links", name, "capacity", line))
        elif rate < 0:
            raise LinkImportError(line, "capacity must be nonnegative")
        else:
            link["capacity"] = (
                _scalar(rate, line) if isinstance(rate, Fraction) else rate
            )
        links[name] = link
    if not links:
        raise LinkImportError(1, "no links in the input")
    for name, node in nodes.items():
        if "attrs" in node:
            continue
        if places is not None and name in places:
            lat, lon = places[name]
            lat, lon = _coordinates(str(lat), str(lon), first[name])
            node["attrs"] = {"lat": float(lat), "lon": float(lon)}
        else:
            missing.append(
                MissingMeasurement("nodes", name, "coordinates", first[name])
            )
    coordinates = {
        name: (node["attrs"]["lat"], node["attrs"]["lon"])
        for name, node in nodes.items()
        if "attrs" in node
    }
    return LinkList(
        {"network": {"nodes": nodes, "links": links}, "units": {"rate": "Gb/s"}},
        tuple(missing),
        format,
        group_places(coordinates, near_km),
    )
