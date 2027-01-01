"""``faces apply`` and ``events apply`` on photos that are missing from disk (#535).

Nothing is patched in the writers: a photo that is not there fails with or
without exiftool.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from pyimgtag.cleanup_drift import scan_drift
from pyimgtag.commands.events import _apply_export, _apply_keywords
from pyimgtag.commands.faces import _handle_faces_apply
from pyimgtag.models import FaceDetection, ImageResult
from pyimgtag.progress_db import ProgressDB

NOTE = "the file is missing from disk"
COUNT = "2 photo(s) are missing from disk."


def _gone(tmp_path: Path) -> list[str]:
    """One photo that takes its keywords itself and one that takes a sidecar."""
    return [str(tmp_path / "drive" / name) for name in ("a.jpg", "b.nef")]


def _faces(tmp_path: Path, paths: list[str]) -> str:
    db_path = tmp_path / "faces.db"
    with ProgressDB(db_path) as db:
        person = db.create_person(label="Alice")
        for path in paths:
            face = db.insert_face(path, FaceDetection(image_path=path))
            db.set_person_id(face, person)
    return str(db_path)


def _faces_args(db: str, **flags: bool) -> argparse.Namespace:
    return argparse.Namespace(
        db=db, **{"write_exif": False, "sidecar_only": False, "dry_run": False, **flags}
    )


@pytest.mark.parametrize("flag", ["write_exif", "sidecar_only"])
def test_faces_apply_counts_the_missing_photos_and_fails(tmp_path, capsys, flag) -> None:
    db = _faces(tmp_path, _gone(tmp_path))

    assert _handle_faces_apply(_faces_args(db, **{flag: True})) == 1

    lines = capsys.readouterr().err.splitlines()
    for name in ("a.jpg", "b.nef"):
        assert any(line.startswith(f"  {name}: FAILED - ") and NOTE in line for line in lines), name
    assert lines[-2:] == [COUNT, "Wrote person keywords to 0/2 image(s); 2 failed."]


def test_a_faces_dry_run_says_which_photos_are_missing(tmp_path, capsys) -> None:
    db = _faces(tmp_path, _gone(tmp_path))

    assert _handle_faces_apply(_faces_args(db, write_exif=True, dry_run=True)) == 0

    err = capsys.readouterr().err
    assert f"[dry-run] a.jpg: person:Alice ({NOTE})" in err
    assert err.splitlines()[-2:] == [COUNT, "[dry-run] Would write to 0 image(s); 2 failed."]


def _event(tmp_path: Path, command, args: dict, paths: list[str]) -> int:
    with ProgressDB(tmp_path / "events.db") as db:
        with patch.object(db, "event_paths", return_value=paths):
            return command(argparse.Namespace(**args), db, [{"id": 1, "name": "Trip"}])


@pytest.mark.parametrize("dry_run", [False, True])
def test_events_keywords_counts_the_missing_photos(tmp_path, capsys, dry_run) -> None:
    code = _event(
        tmp_path,
        _apply_keywords,
        {"dry_run": dry_run, "hierarchical_keywords": False},
        _gone(tmp_path),
    )

    assert code == (0 if dry_run else 1)
    err = capsys.readouterr().err
    assert err.count(NOTE) == 2
    verb = "would write" if dry_run else "wrote"
    assert err.splitlines()[-2:] == [COUNT, f"{verb} 0 keyword(s); 2 failed."]


@pytest.mark.parametrize("copy", [False, True], ids=["link", "copy"])
def test_events_export_makes_nothing_for_missing_photos_and_fails(tmp_path, capsys, copy) -> None:
    out = tmp_path / "albums"
    args = {"export_dir": str(out), "copy": copy, "dry_run": False}

    assert _event(tmp_path, _apply_export, args, _gone(tmp_path)) == 1

    assert list((out / "Trip").iterdir()) == []
    err = capsys.readouterr().err
    assert err.count(NOTE) == 2
    verb = "copied" if copy else "linked"
    assert err.splitlines()[-2] == COUNT
    assert err.endswith(f"; 0 photo(s) {verb}, 0 skipped, 2 failed.\n")


def test_an_export_dry_run_says_which_photos_are_missing(tmp_path, capsys) -> None:
    args = {"export_dir": str(tmp_path / "albums"), "copy": False, "dry_run": True}

    assert _event(tmp_path, _apply_export, args, _gone(tmp_path)) == 0

    err = capsys.readouterr().err
    assert err.count(NOTE) == 2
    assert err.splitlines()[-2] == COUNT
    assert err.endswith("; 0 photo(s) linked, 0 skipped, 2 failed.\n")
    assert not (tmp_path / "albums").exists()


@pytest.mark.parametrize("copy", [False, True], ids=["link", "copy"])
def test_a_repeated_export_fails_for_a_photo_that_has_gone(
    tmp_path, capsys, monkeypatch, copy
) -> None:
    """What the earlier run made stays. A dry run says the same and exits 0."""
    photos = [tmp_path / name for name in ("v.jpg", "w.jpg")]
    for photo in photos:
        photo.write_bytes(photo.name.encode())
    # A copy stands in for a link: Windows may not allow links.
    monkeypatch.setattr("os.symlink", lambda source, dest: shutil.copy2(source, dest))
    out = tmp_path / "albums"
    args = {"export_dir": str(out), "copy": copy, "dry_run": False}
    paths = [str(photo) for photo in photos]
    verb = "copied" if copy else "linked"

    assert _event(tmp_path, _apply_export, args, paths) == 0
    photos[0].unlink()
    capsys.readouterr()

    for dry_run, code in ((True, 0), (False, 1)):
        assert _event(tmp_path, _apply_export, {**args, "dry_run": dry_run}, paths) == code
        err = capsys.readouterr().err
        assert err.endswith(f"; 0 photo(s) {verb}, 1 skipped, 1 failed.\n"), dry_run
    assert sorted(entry.name for entry in (out / "Trip").iterdir()) == ["v.jpg", "w.jpg"]


def test_a_path_below_a_file_is_missing(tmp_path, capsys) -> None:
    (tmp_path / "afile").write_bytes(b"x")
    out = tmp_path / "albums"
    args = {"export_dir": str(out), "copy": False, "dry_run": False}

    assert _event(tmp_path, _apply_export, args, [str(tmp_path / "afile" / "n.jpg")]) == 1

    assert list((out / "Trip").iterdir()) == []
    assert NOTE in capsys.readouterr().err


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows reports a path below a file as not found, so it is gone",
)
def test_cleanup_drift_still_counts_a_path_below_a_file_as_unreachable(tmp_path) -> None:
    """Only the apply commands call such a photo missing: prune must not delete more.

    An original that Photos does not know, and that may be on the disk, keeps the
    whole library unconfirmed.
    """
    originals = tmp_path / "L.photoslibrary" / "originals"
    (originals / "A").mkdir(parents=True)
    (originals / "B").write_bytes(b"x")  # a file where a folder was
    known, gone, below_a_file = (
        originals / folder / f"{number}{number}{number}{number}{number}{number}{number}{number}"
        "-0000-0000-0000-000000000000.jpeg"
        for folder, number in (("A", 1), ("A", 2), ("B", 3))
    )
    known.write_bytes(b"x")
    with ProgressDB(tmp_path / "drift.db") as db:
        for path in (known, gone, below_a_file):
            db.mark_done(path, ImageResult(file_path=str(path), file_name=path.name))
        report = scan_drift(db, fetch_membership=lambda: ({known.stem}, None))

    assert report.dead_paths == []
    assert sorted(report.unreachable_paths) == sorted([str(gone), str(below_a_file)])


def test_photos_that_are_only_in_icloud_are_not_called_missing(
    tmp_path, capsys, monkeypatch
) -> None:
    """They are skipped by a write and still linked, and nothing fails."""
    (tmp_path / ".c.jpg.icloud").write_bytes(b"x")
    paths = [str(tmp_path / "c.jpg")]
    linked: list[str] = []
    # A link is recorded, not made: Windows may not allow links.
    monkeypatch.setattr("os.symlink", lambda source, dest: linked.append(str(source)))
    export = {"export_dir": str(tmp_path / "albums"), "copy": False, "dry_run": False}

    assert _event(tmp_path, _apply_export, export, paths) == 0
    assert linked == paths
    keywords = {"dry_run": False, "hierarchical_keywords": False}
    assert _event(tmp_path, _apply_keywords, keywords, paths) == 0
    assert _handle_faces_apply(_faces_args(_faces(tmp_path, paths), write_exif=True)) == 0

    assert "missing from disk" not in capsys.readouterr().err


def test_a_sidecar_without_its_photo_is_not_called_missing(tmp_path, capsys) -> None:
    (tmp_path / "a.xmp").write_text("x")
    db = _faces(tmp_path, [str(tmp_path / "a.nef")])
    with patch("pyimgtag.commands.faces._write_person_keywords", return_value="read-only"):
        assert _handle_faces_apply(_faces_args(db, write_exif=True)) == 1

    assert "missing from disk" not in capsys.readouterr().err
