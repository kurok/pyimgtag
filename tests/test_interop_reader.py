"""``scripts/interop/qa/read-darktable.py`` against small synthetic catalogs.

The script runs as it does in the container: a child process that gets catalog
files and the expected manifest. The manifest is literal data, so the last test
here is what ties it to the fixture that the writer produces.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess  # nosec B404
import sys
from contextlib import closing
from pathlib import Path

import pytest

from pyimgtag.interop_fixture import (
    DESCRIPTION,
    EMBEDDED_NAME,
    SIDECAR_NAME,
    expected_paths,
    expected_rating,
    flat_keywords,
)

QA = Path(__file__).resolve().parent.parent / "scripts/interop/qa"
MANIFEST = QA / "expected.json"
EXPECTED = json.loads(MANIFEST.read_text("utf-8"))["files"]


def photo(name: str, **changes) -> dict:
    """Return a catalog row that matches the manifest, with *changes*."""
    want = EXPECTED.get(name, {"paths": [], "subjects": [], "rating": 1, "caption": None})
    row = {
        "name": name,
        "tags": [*want["paths"], *want["subjects"], "darktable|format|jpg"],
        "rating": want["rating"],
        "metadata": {3: want["caption"]} if want["caption"] else {},
    }
    return {**row, **changes}


def write_catalog(directory: Path, photos: list[dict]) -> None:
    """Write library.db and data.db with the tables that darktable uses.

    The unique index on tag names is left out so that a repeated name can be
    tested.
    """
    with closing(sqlite3.connect(directory / "data.db")) as data:
        with closing(sqlite3.connect(directory / "library.db")) as library:
            data.execute("CREATE TABLE tags (id INTEGER PRIMARY KEY, name VARCHAR)")
            library.execute("CREATE TABLE images (id INTEGER, filename VARCHAR, flags INTEGER)")
            library.execute("CREATE TABLE tagged_images (imgid INTEGER, tagid INTEGER)")
            library.execute("CREATE TABLE meta_data (id INTEGER, key INTEGER, value VARCHAR)")
            for image, row in enumerate(photos, 1):
                # Bit 8 is unrelated to the stars, which are the lowest three bits.
                flags = row["rating"] | 256
                library.execute("INSERT INTO images VALUES (?,?,?)", (image, row["name"], flags))
                for tag in row["tags"]:
                    tag_id = data.execute("INSERT INTO tags (name) VALUES (?)", (tag,)).lastrowid
                    library.execute("INSERT INTO tagged_images VALUES (?,?)", (image, tag_id))
                for key, value in row["metadata"].items():
                    library.execute("INSERT INTO meta_data VALUES (?,?,?)", (image, key, value))
            library.commit()
            data.commit()


def read(directory: Path, photos: list[dict] | None = None):
    """Run the reader and return (exit code, printed text, JSON report)."""
    if photos is not None:
        write_catalog(directory, photos)
    out = directory / "report.json"
    result = subprocess.run(  # nosec B603
        [
            sys.executable,
            str(QA / "read-darktable.py"),
            str(directory / "library.db"),
            str(directory / "data.db"),
            str(MANIFEST),
            str(out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
        timeout=60,
        check=False,
    )
    report = json.loads(out.read_text("utf-8")) if out.exists() else None
    return result.returncode, result.stdout + result.stderr, report


def test_a_matching_catalog_passes(tmp_path: Path) -> None:
    code, text, report = read(tmp_path, [photo(EMBEDDED_NAME), photo(SIDECAR_NAME)])
    assert code == 0, text
    assert report["match"] is True
    assert [row["differences"] for row in report["files"]] == [{}, {}]
    observed = report["files"][0]["observed"]
    assert observed["paths"] == EXPECTED[EMBEDDED_NAME]["paths"]
    assert observed["reader_tags"] == ["darktable|format|jpg"]


def test_a_mismatch_in_the_first_file_does_not_hide_the_second(tmp_path: Path) -> None:
    first = photo(EMBEDDED_NAME, rating=2, metadata={3: "another caption"})
    first["tags"].remove("Óbidos")
    first["tags"].remove("Tags|castle")
    first["tags"].append("Tags|castel")
    second = photo(SIDECAR_NAME)
    second["tags"].append("extra")

    code, text, report = read(tmp_path, [first, second])

    assert code == 1
    assert [row["file"] for row in report["files"]] == [EMBEDDED_NAME, SIDECAR_NAME]
    assert report["files"][0]["differences"] == {
        "subjects": {"missing": ["Óbidos"]},
        "paths": {"missing": ["Tags|castle"], "unexpected": ["Tags|castel"]},
        "rating": {"expected": 4, "observed": 2},
        "caption": {"expected": DESCRIPTION, "observed": "another caption"},
    }
    assert report["files"][1]["differences"] == {"subjects": {"unexpected": ["extra"]}}
    assert report["files"][1]["observed"]["caption"] == DESCRIPTION
    for shown in (EMBEDDED_NAME, SIDECAR_NAME, "Óbidos", "Tags|castel", "extra"):
        assert shown in text


@pytest.mark.parametrize("caption", [DESCRIPTION + " ", DESCRIPTION.lower(), "", None])
def test_the_caption_must_match_exactly(tmp_path: Path, caption: str | None) -> None:
    metadata = {} if caption is None else {3: caption}
    code, _, report = read(tmp_path, [photo(EMBEDDED_NAME, metadata=metadata), photo(SIDECAR_NAME)])
    assert code == 1
    assert report["files"][0]["differences"]["caption"]["observed"] == caption


def test_the_caption_in_another_field_is_not_the_caption(tmp_path: Path) -> None:
    title = photo(EMBEDDED_NAME, metadata={2: DESCRIPTION})
    code, _, report = read(tmp_path, [title, photo(SIDECAR_NAME)])
    assert code == 1
    differences = report["files"][0]["differences"]
    assert differences["caption"] == {"expected": DESCRIPTION, "observed": None}
    assert differences["other_metadata"] == {"2": [DESCRIPTION]}


def test_a_missing_and_an_unknown_file_are_reported(tmp_path: Path) -> None:
    code, text, report = read(tmp_path, [photo("holiday.jpg"), photo(SIDECAR_NAME)])
    assert code == 1
    rows = {row["file"]: row["differences"] for row in report["files"]}
    assert rows == {
        "holiday.jpg": {"file": "unexpected"},
        EMBEDDED_NAME: {"file": "missing"},
        SIDECAR_NAME: {},
    }
    assert "holiday.jpg" in text


def test_repeated_images_and_tags_are_reported(tmp_path: Path) -> None:
    twice = photo(SIDECAR_NAME)
    twice["tags"].append("castle")
    code, _, report = read(tmp_path, [photo(EMBEDDED_NAME), photo(EMBEDDED_NAME), twice])
    assert code == 1
    assert [row["differences"] for row in report["files"]] == [
        {"file": "repeated 2 times"},
        {"file": "repeated 2 times"},
        {"subjects": {"repeated": ["castle"]}},
    ]


def test_an_empty_catalog_lists_every_expected_file(tmp_path: Path) -> None:
    code, _, report = read(tmp_path, [])
    assert code == 1
    assert [row["differences"] for row in report["files"]] == [{"file": "missing"}] * 2


def test_an_unreadable_catalog_is_not_a_reader_difference(tmp_path: Path) -> None:
    code, text, report = read(tmp_path)
    assert code == 2
    assert report is None
    assert "cannot read the catalog" in text
    assert not (tmp_path / "library.db").exists()


@pytest.mark.parametrize("name", [EMBEDDED_NAME, SIDECAR_NAME])
def test_the_manifest_agrees_with_the_fixture_writer(name: str) -> None:
    """The manifest is typed by hand. If this fails, decide which side is right."""
    assert EXPECTED[name] == {
        "paths": expected_paths(),
        "subjects": flat_keywords(),
        "rating": expected_rating(),
        "caption": DESCRIPTION,
    }
    assert set(EXPECTED) == {EMBEDDED_NAME, SIDECAR_NAME}
