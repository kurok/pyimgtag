"""``export``: every value compared with the raw SQLite rows, and the tag tree.

The tag XML is a file of its own, not XMP. These tests check its text and its
paths. They say nothing about whether a photo manager can import it.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from tests.workflows.metadata_support import (
    DIGIKAM,
    LIGHTROOM,
    Library,
    Photo,
    metadata,
    names,
    picture,
    requires_exiftool,
)

#: Exported name -> where the database keeps it. Typed by hand, in the file's order.
COLUMNS = {
    "file_path": "p.file_path",
    "media_type": "p.media_type",
    "duration_sec": "p.duration_sec",
    "status": "p.status",
    "error_message": "p.error_message",
    "processed_at": "p.processed_at",
    "image_date": "p.image_date",
    "tags": "p.tags",
    "scene_summary": "p.scene_summary",
    "scene_category": "p.scene_category",
    "emotional_tone": "p.emotional_tone",
    "cleanup_class": "p.cleanup_class",
    "significance": "p.significance",
    "event_hint": "p.event_hint",
    "has_text": "p.has_text",
    "text_summary": "p.text_summary",
    "nearest_city": "p.nearest_city",
    "nearest_region": "p.nearest_region",
    "nearest_country": "p.nearest_country",
    "gps_lat": "p.gps_lat",
    "gps_lon": "p.gps_lon",
    "width": "p.width",
    "height": "p.height",
    "phash": "p.phash",
    "judge_score": "j.weighted_score",
    "judge_verdict": "j.verdict",
    "judge_reason": "j.reason",
    "event_id": "m.event_id",
    "event_name": "e.name",
}

NASTY = 'He said "hi",\nthen left; <b>&amp;</b> = ünï 札幌'


def stored(db: Path) -> dict[str, dict[str, Any]]:
    """File path -> the exported names with the values that SQLite holds."""
    query = f"""
        SELECT {", ".join(COLUMNS.values())} FROM processed_images p
        LEFT JOIN judge_scores j ON j.file_path = p.file_path
        LEFT JOIN event_members m ON m.file_path = p.file_path
        LEFT JOIN events e ON e.id = m.event_id
    """  # noqa: S608 - fixed names
    with closing(sqlite3.connect(db)) as connection:
        rows = [dict(zip(COLUMNS, row, strict=True)) for row in connection.execute(query)]
    for row in rows:
        row["tags"] = json.loads(row["tags"])
        row["file_name"] = Path(row["file_path"]).name
    return {row["file_path"]: row for row in rows}


@pytest.fixture
def exported(library: Library) -> Library:
    """Rows added out of order, with text that needs escaping in each format."""
    for name in ("z.jpg", "a b,c.jpg", "ünï.jpg", "m.jpg"):
        picture(library / name)
    library.seed(
        Photo("z.jpg", ["sea", "AT&T <5G>"], NASTY, score=7, date="2026-06-14T10:11:12"),
        Photo(
            "a b,c.jpg",
            ['"quoted"', "=1+1"],
            "=HYPERLINK(1)",
            people=["Łukasz & Żak"],
            extra={
                "nearest_country": "Portugal",
                "nearest_region": "Leiria",
                "nearest_city": "Óbidos",
                "gps_lat": -9.5,
                "gps_lon": 39.25,
                "has_text": True,
                "text_summary": "@home\x0bnow",
                "phash": "ffee",
            },
        ),
        Photo("ünï.jpg", [], None),
        Photo("m.jpg", ["sea"], "-5 degrees", extra={"media_type": "video", "duration_sec": 1.5}),
    )
    library.event("Rock & Roll <live>", "z.jpg", "m.jpg")
    return library


def export(library: Library, fmt: str, name: str) -> Path:
    output = library.root / name
    assert "Exported 4 row(s)" in library.cli("export", "--format", fmt, "--output", str(output))
    return output


@pytest.mark.workflow("CLI-29", case="success", kind="real")
def test_json_and_csv_carry_every_stored_value(exported: Library) -> None:
    expected = stored(exported.db)

    rows = json.loads(export(exported, "json", "out.json").read_text("utf-8"))

    assert {row["file_path"]: row for row in rows} == expected
    with export(exported, "csv", "out.csv").open(encoding="utf-8", newline="") as stream:
        cells = list(csv.DictReader(stream))
    assert [cell["file_path"] for cell in cells] == [row["file_path"] for row in rows]
    for cell, row in zip(cells, rows, strict=True):
        assert cell.keys() == row.keys()
        for column, value in row.items():
            text = ";".join(value) if column == "tags" else "" if value is None else str(value)
            # A spreadsheet would run such a text as a formula. Numbers stay numbers.
            if isinstance(value, (str, list)) and text.startswith(("=", "+", "-", "@")):
                text = "'" + text
            assert cell[column] == text, (row["file_name"], column)


@pytest.mark.workflow("CLI-29", case="safety", kind="real")
@pytest.mark.parametrize("fmt", ["csv", "json", "digikam"])
def test_an_export_is_ordered_and_repeats_byte_for_byte(exported: Library, fmt: str) -> None:
    first = export(exported, fmt, "first").read_bytes()
    assert export(exported, fmt, "second").read_bytes() == first
    if fmt == "json":
        order = [row["file_path"] for row in json.loads(first)]
        assert order == sorted(order)


def xml_paths(element: ElementTree.Element, above: str = "") -> list[str]:
    """Every node that has no child, as a pipe path."""
    found = []
    for child in element:
        path = f"{above}|{child.attrib['name']}" if above else child.attrib["name"]
        found += xml_paths(child, path) or [path]
    return found


@pytest.mark.workflow("CLI-29", case="success", kind="real")
@pytest.mark.workflow("CLI-29", case="safety", kind="real")
def test_the_tag_xml_escapes_names_and_keeps_every_branch(exported: Library) -> None:
    text = export(exported, "digikam", "tags.xml").read_text("utf-8")

    assert "AT&amp;T &lt;5G&gt;" in text and "Rock &amp; Roll &lt;live&gt;" in text
    root = ElementTree.fromstring(text)  # noqa: S314 - written by this test
    assert root.tag == "digikam-tags"
    assert sorted(xml_paths(root)) == sorted(
        ["Tags|sea", "Tags|AT&T <5G>", 'Tags|"quoted"', "Tags|=1+1", "People|Łukasz & Żak"]
        + ["Places|Portugal|Leiria|Óbidos", "Events|Rock & Roll <live>"]
    )


@pytest.mark.workflow("CLI-29", case="success", kind="real")
@pytest.mark.workflow("CLI-29", case="safety", kind="real")
@requires_exiftool
def test_the_tag_xml_has_the_branches_that_the_writers_put_in_the_file(library: Library) -> None:
    picture(library / "a.jpg")
    library.locate("a.jpg", "Portugal", "Leiria", "Óbidos")
    place = {"nearest_country": "Portugal", "nearest_region": "Leiria", "nearest_city": "Óbidos"}
    library.seed(Photo("a.jpg", ["beach", "AC/DC"], people=["Alice"], extra=place))
    library.event("Trip", "a.jpg")
    output = library.root / "tags.xml"
    library.cli("export", "--format", "digikam", "--output", str(output))

    library.run("--write-exif", "--hierarchical-keywords")
    library.faces("--write-exif", "--hierarchical-keywords")
    library.events("--write-keywords", "--hierarchical-keywords")

    tree = ElementTree.parse(output).getroot()  # noqa: S314 - written by this test
    paths, fields = xml_paths(tree), metadata(library / "a.jpg")
    assert len(paths) == 5
    assert sorted(paths) == names(fields, LIGHTROOM)
    # The field that digiKam reads has a slash between the names, so one in a name is full-width.
    digikam = [path.replace("/", "\uff0f").replace("|", "/") for path in paths]
    assert sorted(digikam) == names(fields, DIGIKAM)
