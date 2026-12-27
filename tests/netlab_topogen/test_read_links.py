"""Link import retains known facts and gives line numbers for bad rows."""

import pytest

import netlab_topogen as tg


@pytest.mark.parametrize(
    ("text", "format", "line"),
    [
        ("# note\n\nA B -1", "text", 3),
        ("# note\nA 40 -74", "text", 2),
        ("source,target,capacity\n\nA,B,-10", "csv", 3),
        ("graph [\n node [ id 1 ]\n edge [ source 1 target 2 ]\n]", "gml", 3),
        ('A,B,"12,800"', "csv", 1),
    ],
)
def test_invalid_import_is_located(text: str, format: str, line: int) -> None:
    with pytest.raises(tg.LinkImportError) as caught:
        tg.read_links(text, format=format)
    assert caught.value.line == line


def test_text_distinguishes_coordinates_from_links() -> None:
    imported = tg.read_links("node NYC 40 -74\nNYC B\nlink B C 10", format="text")
    assert isinstance(imported, tg.LinkList)
    assert all(isinstance(item, tg.MissingMeasurement) for item in imported.missing)
    network = imported.document["network"]
    assert network["nodes"]["NYC"] == {"attrs": {"lat": 40, "lon": -74}}
    assert "capacity" not in network["links"]["link-1"]
    assert network["links"]["link-2"]["capacity"] == 10
    assert {(item.field, item.address) for item in imported.missing} == {
        ("capacity", "link-1"),
        ("coordinates", "B"),
        ("coordinates", "C"),
    }


def test_one_line_gml_reads_link_speed_in_bits_per_second() -> None:
    text = 'graph [ node [ id 0 label "A" ] node [ id 1 label "B" Longitude 0 Latitude 2 ] edge [ source 0 target 1 LinkSpeedRaw 2.5e9 ] ]'
    imported = tg.read_links(text, format="gml")
    assert imported.document["units"] == {"rate": "Gb/s"}
    assert imported.document["network"]["links"]["link-1"] == {
        "ends": ["A", "B"],
        "capacity": 2.5,
    }


def test_csv_header_fixes_the_columns():
    from netlab_model import build_model

    imported = tg.read_links("source,target,capacity\nlink,A,0.07", format="csv")
    assert imported.document["network"]["links"]["link-1"] == {
        "ends": ["link", "A"],
        "capacity": 0.07,
    }
    build_model(imported.document)


@pytest.mark.parametrize(
    ("source", "format", "line"),
    [
        ("source,target,capacity\nlink,A,-2", "csv", 2),
        ("source,target,capacity\nnode,A,10,20", "csv", 2),
        ("node NYC 40\nA B", "text", 1),
        ("A,B,0.1234567890123456789", "csv", 1),
        (
            "graph [\n node [ id 0 ]\n node [ id 1 ]\n edge [ source 0 target 1\n LinkSpeedRaw -1 ]\n]",
            "gml",
            5,
        ),
    ],
)
def test_bad_columns_directives_and_speed_are_located(source, format, line):
    with pytest.raises(tg.LinkImportError) as error:
        tg.read_links(source, format=format)
    assert error.value.line == line
