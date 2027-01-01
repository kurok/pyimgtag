"""CLI-04 ``status`` and CLI-32 ``tags list`` against seeded databases.

Every command is the real CLI in a child process with its own home directory.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import run_cli

#: (processing status, tags) per photo. "pending" is neither ok nor error.
PHOTOS = [
    ("ok", ["castle", "Óbidos"]),
    ("ok", ["castle"]),
    ("ok", ["castle", "beach"]),
    ("error", []),
    ("error", []),
    ("pending", []),
]


def seed(tmp_path: Path) -> Path:
    db = tmp_path / "seeded.db"
    with ProgressDB(db) as progress:
        for index, (status, tags) in enumerate(PHOTOS):
            photo = tmp_path / f"{index}.jpg"
            photo.write_bytes(b"\x00")
            progress.mark_done(
                photo,
                ImageResult(
                    file_path=str(photo),
                    file_name=photo.name,
                    tags=tags,
                    processing_status=status,
                ),
            )
    return db


@pytest.mark.workflow("CLI-04", case="success", kind="real")
def test_status_totals_match_the_rows_in_text_and_json(tmp_path: Path) -> None:
    db = str(seed(tmp_path))

    text = run_cli("status", "--db", db, home=tmp_path)
    document = run_cli("status", "--db", db, "--format", "json", home=tmp_path)

    assert (text.returncode, document.returncode) == (0, 0), text.stderr + document.stderr
    assert json.loads(document.stdout) == {"total": 6, "ok": 3, "error": 2, "pending": 1}
    assert text.stdout.splitlines() == [
        "Progress: 3 / 6 (50%)",
        "  ok:      3",
        "  error:   2",
        "  pending: 1",
    ]


@pytest.mark.workflow("CLI-32", case="success", kind="real")
def test_tags_list_counts_match_the_assignments(tmp_path: Path) -> None:
    db = str(seed(tmp_path))

    text = run_cli("tags", "list", "--db", db, home=tmp_path)
    document = run_cli("tags", "list", "--db", db, "--format", "json", home=tmp_path)

    assert (text.returncode, document.returncode) == (0, 0), text.stderr + document.stderr
    expected = {"castle": 3, "beach": 1, "Óbidos": 1}
    rows = json.loads(document.stdout)
    assert {row["tag"]: row["count"] for row in rows} == expected
    assert [row["count"] for row in rows] == [3, 1, 1]
    listed = [line.split() for line in text.stdout.splitlines()]
    assert {row[0]: int(row[1]) for row in listed if row and row[0] in expected} == expected
    assert "3 unique tag(s)." in text.stdout


COMMANDS = [
    pytest.param(
        ("status",),
        {"total": 0, "ok": 0, "error": 0, "pending": 0},
        "Progress: 0 / 0 (0%)",
        marks=pytest.mark.workflow("CLI-04", case="safety", kind="real"),
        id="status",
    ),
    pytest.param(
        ("tags", "list"),
        [],
        "No tags found.",
        marks=pytest.mark.workflow("CLI-32", case="safety", kind="real"),
        id="tags-list",
    ),
]


@pytest.mark.parametrize(("command", "empty", "message"), COMMANDS)
def test_an_empty_database_reads_as_zero(tmp_path: Path, command, empty, message) -> None:
    db = tmp_path / "empty.db"
    with ProgressDB(db):
        pass
    # A named empty database and the default one on first use look the same.
    for chosen in (["--db", str(db)], []):
        text = run_cli(*command, *chosen, home=tmp_path)
        document = run_cli(*command, *chosen, "--format", "json", home=tmp_path)
        assert (text.returncode, document.returncode) == (0, 0), text.stderr + document.stderr
        assert message in text.stdout + text.stderr
        assert json.loads(document.stdout) == empty


@pytest.mark.parametrize(("command", "empty", "message"), COMMANDS)
def test_a_missing_database_is_refused(tmp_path: Path, command, empty, message) -> None:
    missing = tmp_path / "typo" / "progress.db"
    named = {"PYIMGTAG_DB": str(missing)}
    for extra, env in (
        (["--db", str(missing)], None),
        (["--db", str(missing), "--format", "json"], None),
        ([], named),
    ):
        result = run_cli(*command, *extra, home=tmp_path, env=env)
        assert result.returncode == 1
        assert f"Error: no database at {missing}." in result.stderr
        assert "Traceback" not in result.stderr
        assert result.stdout == ""
    assert not missing.parent.exists()
