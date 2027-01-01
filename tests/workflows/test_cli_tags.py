"""CLI-33 to 35: ``tags rename``, ``delete`` and ``merge``.

Every command is the real CLI in a child process with its own home directory,
against a seeded database. Each check after a change is a new process, so it
reads what was stored.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from tests.workflows.library import build_library, cli, copy_of, snapshot


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    return build_library(tmp_path_factory.mktemp("tags"))


def counts(home: Path, db: Path) -> dict[str, int]:
    result = cli(home, db, "tags", "list", "--format", "json")
    assert result.returncode == 0, result.stderr
    return {entry["tag"]: entry["count"] for entry in json.loads(result.stdout)}


def tagged(home: Path, db: Path, tag: str) -> dict[str, list[str]]:
    """File name -> tags of the photos that a tag query finds."""
    result = cli(home, db, "query", "--tag", tag, "--format", "json")
    assert result.returncode == 0, result.stderr
    return {row["file_name"]: row["tags_list"] for row in json.loads(result.stdout or "[]")}


def photos_without_tags(db: Path) -> list[tuple]:
    """Everything stored about the photos except their tags."""
    rows = snapshot(db)["processed_images"]
    return [tuple(value for value in row if not str(value).startswith("[")) for row in rows]


def photo_files(paths: dict[str, str]) -> dict[str, bytes]:
    return {name: Path(path).read_bytes() for name, path in paths.items()}


def assert_refused_without_changes(home: Path, db: Path, cases: list[tuple]) -> None:
    before = snapshot(db)
    for args, code in cases:
        result = cli(home, db, "tags", *args)
        assert result.returncode == code, (args, result.stderr)
        assert "Traceback" not in result.stderr
        assert snapshot(db) == before, args


# --- CLI-33 tags rename ------------------------------------------------------


@pytest.mark.workflow("CLI-33", case="success", kind="real")
def test_rename_is_what_later_queries_see(library, tmp_path: Path) -> None:
    db = copy_of(library[0], tmp_path)
    castles = tagged(tmp_path, db, "castle")

    result = cli(tmp_path, db, "tags", "rename", "castle", "Fortress")

    assert result.returncode == 0, result.stderr
    assert "in 3 image(s)." in result.stderr
    assert tagged(tmp_path, db, "castle") == {}
    assert tagged(tmp_path, db, "fortress") == {
        name: ["fortress" if tag == "castle" else tag for tag in tags]
        for name, tags in castles.items()
    }


@pytest.mark.workflow("CLI-33", case="success", kind="real")
def test_rename_knows_accented_capitals_and_keeps_the_other_tags(tmp_path: Path) -> None:
    """The list, the dry run, the change and the query mean the same photos."""
    db = tmp_path / "progress.db"
    stored = {"a.jpg": ["Porto", "Óbidos"], "b.jpg": ["óbidos", "Sea"], "c.jpg": ["Porto"]}
    with ProgressDB(db) as progress:
        for name, tags in stored.items():
            progress.mark_done(tmp_path / name, ImageResult(str(tmp_path / name), name, tags=tags))

    assert counts(tmp_path, db) == {"óbidos": 2, "porto": 2, "sea": 1}
    assert tagged(tmp_path, db, "ÓBIDOS") == {name: stored[name] for name in ("a.jpg", "b.jpg")}
    preview = cli(tmp_path, db, "tags", "rename", "óbidos", "town", "--dry-run")
    assert "in 2 image(s)." in preview.stderr
    renamed = cli(tmp_path, db, "tags", "rename", "óbidos", "town")
    assert "in 2 image(s)." in renamed.stderr
    assert tagged(tmp_path, db, "town") == {"a.jpg": ["Porto", "town"], "b.jpg": ["town", "Sea"]}
    assert counts(tmp_path, db) == {"porto": 2, "town": 2, "sea": 1}


@pytest.mark.workflow("CLI-33", case="safety", kind="real")
def test_rename_dry_run_and_mistakes_leave_the_database_alone(library, tmp_path: Path) -> None:
    db = copy_of(library[0], tmp_path)
    before, stored = snapshot(db), db.read_bytes()

    preview = cli(tmp_path, db, "tags", "rename", "castle", "fortress", "--dry-run")

    assert preview.returncode == 0, preview.stderr
    assert "[dry-run] Would rename 'castle' → 'fortress' in 3 image(s)." in preview.stderr
    assert snapshot(db) == before
    assert db.read_bytes() == stored
    assert_refused_without_changes(
        tmp_path,
        db,
        [
            (("rename", "no-such-tag", "x"), 1),
            (("rename", "castle", " "), 2),
            (("rename", "castle", "CASTLE"), 2),
        ],
    )
    typo = cli(tmp_path, tmp_path / "typo.db", "tags", "rename", "a", "b", "--dry-run")
    assert typo.returncode == 1
    assert not (tmp_path / "typo.db").exists()


# --- CLI-34 tags delete ------------------------------------------------------


@pytest.mark.workflow("CLI-34", case="success", kind="real")
def test_delete_removes_only_the_named_tag(library, tmp_path: Path) -> None:
    db = copy_of(library[0], tmp_path)
    before = counts(tmp_path, db)

    result = cli(tmp_path, db, "tags", "delete", "beach")

    assert result.returncode == 0, result.stderr
    assert "Deleted 'beach' from 2 image(s)." in result.stderr
    assert counts(tmp_path, db) == {tag: n for tag, n in before.items() if tag != "beach"}
    assert tagged(tmp_path, db, "castle")["obidos-2.jpg"] == ["castle"]


@pytest.mark.workflow("CLI-34", case="safety", kind="real")
def test_delete_keeps_photos_and_other_data(library, tmp_path: Path) -> None:
    source, paths = library
    db = copy_of(source, tmp_path)
    photos, files, before = photos_without_tags(db), photo_files(paths), snapshot(db)

    preview = cli(tmp_path, db, "tags", "delete", "castle", "--dry-run")
    unchanged = snapshot(db)
    assert_refused_without_changes(
        tmp_path, db, [(("delete", "no-such-tag"), 1), (("delete", ""), 2)]
    )
    result = cli(tmp_path, db, "tags", "delete", "castle")

    assert (preview.returncode, result.returncode) == (0, 0), result.stderr
    assert "[dry-run] Would delete 'castle' from 3 image(s)." in preview.stderr
    assert unchanged == before
    assert photos_without_tags(db) == photos
    assert photo_files(paths) == files
    after = snapshot(db)
    assert {t: r for t, r in after.items() if t != "processed_images"} == {
        t: r for t, r in before.items() if t != "processed_images"
    }


# --- CLI-35 tags merge -------------------------------------------------------


@pytest.mark.workflow("CLI-35", case="success", kind="real")
def test_merge_consolidates_and_does_not_repeat_a_tag(library, tmp_path: Path) -> None:
    db = copy_of(library[0], tmp_path)

    result = cli(tmp_path, db, "tags", "merge", "sea", "beach")

    assert result.returncode == 0, result.stderr
    assert "in 2 image(s)." in result.stderr
    found = tagged(tmp_path, db, "beach")
    # lisbon-1 had both tags, and has one of them now.
    assert found == {
        "lisbon-1.jpg": ["beach"],
        "obidos-2.jpg": ["castle", "beach"],
        "unknown-place.jpg": ["beach"],
    }
    after = counts(tmp_path, db)
    assert after["beach"] == 3
    assert "sea" not in after


@pytest.mark.workflow("CLI-35", case="safety", kind="real")
def test_merge_with_a_bad_target_or_dry_run_changes_nothing(library, tmp_path: Path) -> None:
    db = copy_of(library[0], tmp_path)
    before = snapshot(db)

    preview = cli(tmp_path, db, "tags", "merge", "sea", "beach", "--dry-run")

    assert preview.returncode == 0, preview.stderr
    assert "[dry-run] Would merge 'sea' → 'beach' in 2 image(s)." in preview.stderr
    assert snapshot(db) == before
    assert_refused_without_changes(
        tmp_path,
        db,
        [
            (("merge", "sea", ""), 2),
            (("merge", "sea", "Sea"), 2),
            (("merge", "no-such-tag", "beach"), 1),
        ],
    )
