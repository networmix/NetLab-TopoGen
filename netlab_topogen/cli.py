"""Generate reusable NetLab model geography from local Census archives."""

import argparse
from pathlib import Path
from typing import cast

from netlab_model import Document, Index, read_document

__all__ = ["main"]


def _check_settings_keys(
    document: Document, value: object, path: tuple[str | Index, ...] = ()
) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError(
                    f"{document.place(*path, key)}: expected a string key, got {key!r}"
                )
            _check_settings_keys(document, child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _check_settings_keys(document, child, (*path, Index(index)))


def _read_settings(path: Path) -> dict[str, object]:
    document = read_document(path.read_bytes(), name=str(path))
    settings = document.data()
    _check_settings_keys(document, settings)
    return cast(dict[str, object], settings)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="netlab-topogen",
        description="Generate NetLab model geography from local Census archives.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser(
        "generate", help="Write model geography from three Census ZIP archives"
    )
    generate.add_argument(
        "--uac-polygons",
        required=True,
        type=Path,
        help="Census ZIP archive of urban areas, for the cities",
    )
    generate.add_argument(
        "--tiger-roads",
        required=True,
        type=Path,
        help="Census ZIP archive of primary roads, for the corridors",
    )
    generate.add_argument(
        "--conus-boundary",
        required=True,
        type=Path,
        help="Census ZIP archive of state boundaries, to leave out cities beyond the contiguous states",
    )
    generate.add_argument(
        "--settings", type=Path, help="YAML file with Census geography settings"
    )
    generate.add_argument(
        "-o",
        "--output",
        required=True,
        type=Path,
        help="Geography file to write; an existing file is replaced",
    )
    args = parser.parse_args()

    from netlab_model import write_model

    from netlab_topogen import geography_from_census, run

    try:
        settings = _read_settings(args.settings) if args.settings is not None else None
        model, _ = run(
            [
                {
                    "census": {
                        "uac_polygons": args.uac_polygons,
                        "tiger_roads": args.tiger_roads,
                        "conus_boundary": args.conus_boundary,
                        "settings": settings,
                    }
                }
            ],
            steps={"census": geography_from_census},
        )
        args.output.write_text(write_model(model, compact=True), encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
