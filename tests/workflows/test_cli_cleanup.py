"""CLI-05 to CLI-07: ``reprocess``, ``cleanup`` and ``cleanup-drift``."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from pyimgtag.cleanup_drift import PLATFORM_UNSUPPORTED, scan_drift
from pyimgtag.main import main
from tests.workflows.library_seed import (
    Album,
    FakeModel,
    expect,
    hashes,
    images,
    rows,
    save_photo,
    serve,
)


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        yield served


def tagged(home: Path, model: FakeModel) -> Album:
    """Two folders with two tagged photos each, and a third with one."""
    album = Album(home)
    for number, name in enumerate(["a/1", "a/2", "b/3", "b/4", "c/5"], start=1):
        save_photo(album.photos / f"{name}.jpg", number, date=f"2026:05:0{number} 10:00:00")
    result = album.tag(model)
    assert result.returncode == 0, result.stderr
    return album


def everything(album: Album) -> dict[str, list[dict]]:
    """Every row of every table."""
    tables = rows(album.db, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    return {t["name"]: rows(album.db, f"SELECT * FROM {t['name']}") for t in tables}  # nosec B608


@pytest.fixture
def no_photos_app(tmp_path: Path) -> dict[str, str]:
    """An environment without osascript, so the Photos app of this Mac is not asked."""
    empty = tmp_path / "no-commands"
    empty.mkdir()
    return {"PATH": str(empty)}


# --- reprocess -------------------------------------------------------------


@pytest.mark.workflow("CLI-05", case="success", kind="simulated")
def test_reprocess_resets_and_retries_only_the_errors(tmp_path: Path, model: FakeModel) -> None:
    model.broken = {2, 4}
    album = tagged(tmp_path, model)
    good = {name: row for name, row in images(album.db).items() if row["status"] == "ok"}
    assert sorted(good) == ["1.jpg", "3.jpg", "5.jpg"]

    reset = album.cli("reprocess", "--status", "error")
    assert reset.returncode == 0
    assert "Reset 2 entries" in reset.stderr
    assert images(album.db) == good

    model.broken.clear()
    model.calls.clear()
    expect(album.tag(model))
    assert model.calls == {2: 1, 4: 1}
    after = images(album.db)
    assert {row["status"] for row in after.values()} == {"ok"}
    assert {name: after[name] for name in good} == good

    reset = album.cli("reprocess", "--yes")
    assert "Reset 5 entries" in reset.stderr
    assert images(album.db) == {}


@pytest.mark.workflow("CLI-05", case="safety", kind="real")
def test_reprocess_without_confirmation_keeps_everything(tmp_path: Path, model: FakeModel) -> None:
    album = tagged(tmp_path, model)
    files, stored = hashes(album.photos), everything(album)

    refused = album.cli("reprocess")
    assert refused.returncode == 1
    assert "Refusing to reset ALL 5" in refused.stderr
    unknown = album.cli("reprocess", "--status", "nonsense")
    assert "Reset 0 entries" in unknown.stderr
    assert (hashes(album.photos), everything(album)) == (files, stored)


# --- cleanup ---------------------------------------------------------------


@pytest.mark.workflow("CLI-06", case="success", kind="simulated")
def test_cleanup_lists_the_labelled_photos(tmp_path: Path, model: FakeModel) -> None:
    model.cleanup = {1: "delete", 3: "review", 4: "delete"}
    album = tagged(tmp_path, model)

    def listed(*args: str) -> dict[str, str]:
        result = album.cli("cleanup", "--format", "json", *args)
        assert result.returncode == 0, result.stderr
        found = json.loads(result.stdout)["candidates"]
        return {Path(item["file_path"]).name: item["cleanup_class"] for item in found}

    assert listed() == {"1.jpg": "delete", "4.jpg": "delete"}
    assert listed("--include-review") == {"1.jpg": "delete", "3.jpg": "review", "4.jpg": "delete"}
    table = album.cli("cleanup", "--include-review").stdout
    assert "Cleanup candidates (delete + review): 3" in table
    assert f"[review]  {album.photos / 'b' / '3.jpg'}" in table


@pytest.mark.workflow("CLI-06", case="safety", kind="real")
def test_cleanup_changes_nothing(tmp_path: Path, model: FakeModel) -> None:
    model.cleanup = {1: "delete"}
    album = tagged(tmp_path, model)
    files, stored = hashes(album.photos), everything(album)
    for args in ([], ["--include-review"], ["--format", "json"]):
        expect(album.cli("cleanup", *args))
    assert (hashes(album.photos), everything(album)) == (files, stored)
    missing = album.home / "typo.db"
    album.db = missing
    expect(album.cli("cleanup"), 1)
    assert not missing.exists()


# --- cleanup-drift ---------------------------------------------------------


@pytest.mark.workflow("CLI-07", case="success", kind="real")
def test_drift_previews_and_prunes_only_what_is_gone(
    tmp_path: Path, model: FakeModel, no_photos_app: dict[str, str]
) -> None:
    album = tagged(tmp_path, model)
    gone = album.photos / "a" / "1.jpg"
    gone.unlink()
    files, stored = hashes(album.photos), everything(album)

    preview = album.cli("cleanup-drift", env=no_photos_app)
    assert preview.returncode == 0, preview.stderr
    assert str(gone) in preview.stdout.splitlines()
    assert "1 would delete" in preview.stdout
    assert everything(album) == stored

    pruned = album.cli("cleanup-drift", "--prune", env=no_photos_app)
    assert "1 deleted" in pruned.stdout
    assert sorted(images(album.db)) == ["2.jpg", "3.jpg", "4.jpg", "5.jpg"]
    assert hashes(album.photos) == files


def _unplug(folder: Path) -> None:
    """The mount point is gone, as on macOS."""
    folder.rename(folder.parent.parent / "unplugged")


def _unmount(folder: Path) -> None:
    """The mount point stays behind, empty, as on Linux."""
    _unplug(folder)
    folder.mkdir()


def _lock(folder: Path) -> None:
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("needs a user that folder permissions apply to")
    folder.chmod(0)


def _dangle(folder: Path) -> None:
    """The photos are links into a drive that is not there."""
    _unplug(folder)
    folder.mkdir()
    try:
        for name in ("3.jpg", "4.jpg"):
            (folder / name).symlink_to(folder.parent.parent / "other-drive" / name)
    except OSError as exc:
        pytest.skip(f"this system cannot create symbolic links here: {exc}")


DISCONNECTS = [_unplug, _unmount, _lock, _dangle]


@pytest.mark.workflow("CLI-07", case="safety", kind="real")
@pytest.mark.parametrize("disconnect", DISCONNECTS)
def test_drift_keeps_the_rows_of_a_folder_it_cannot_see(
    tmp_path: Path, model: FakeModel, no_photos_app: dict[str, str], disconnect
) -> None:
    album = tagged(tmp_path, model)
    (album.photos / "a" / "1.jpg").unlink()
    folder = album.photos / "b"
    disconnect(folder)
    try:
        preview = album.cli("cleanup-drift", env=no_photos_app)
        pruned = album.cli("cleanup-drift", "--prune", env=no_photos_app)
        kept = sorted(images(album.db))
        forced = album.cli("cleanup-drift", "--prune-unreachable", env=no_photos_app)
    finally:
        if disconnect is _lock:
            folder.chmod(0o755)

    assert "1 would delete" in preview.stdout
    assert "1 deleted" in pruned.stdout
    assert kept == ["2.jpg", "3.jpg", "4.jpg", "5.jpg"]
    for result in (preview, pruned):
        assert "2 row(s) kept" in result.stderr
        assert str(folder) in result.stderr
    # The person knows better: the folder was really deleted.
    assert "2 deleted" in forced.stdout
    assert sorted(images(album.db)) == ["2.jpg", "5.jpg"]


@pytest.mark.workflow("CLI-07", case="safety", kind="simulated")
@pytest.mark.parametrize("answer", [(set(), "timeout"), (set(), None)])
def test_a_failed_photos_lookup_deletes_nothing(
    tmp_path: Path, model: FakeModel, monkeypatch: pytest.MonkeyPatch, answer
) -> None:
    """The answer of the Photos app is simulated in this process."""
    album = tagged(tmp_path, model)
    stored = everything(album)
    monkeypatch.setattr("pyimgtag.cleanup_drift.fetch_photos_membership", lambda: answer)
    code = main(["cleanup-drift", "--prune-photos-missing", "--db", str(album.db)])
    assert code == 0
    assert everything(album) == stored


@pytest.mark.workflow("CLI-07", case="safety", kind="simulated")
def test_photos_that_are_only_in_icloud_are_kept(
    tmp_path: Path, model: FakeModel, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Three originals leave the disk of a Mac; only one of the photos was deleted in Photos."""
    album = Album(tmp_path)
    album.photos = tmp_path / "Photos Library.photoslibrary"
    ids = [f"{number:08d}-AAAA-4BBB-8CCC-DDDDDDDDDDDD" for number in range(1, 5)]
    files = [album.photos / "originals" / "A" / f"{photo_id}.jpg" for photo_id in ids]
    for number, path in enumerate(files, start=1):
        save_photo(path, number)
    expect(album.tag(model))
    for path in files[1:]:
        path.unlink()
    (files[3].parent / f".{files[3].name}.icloud").write_bytes(b"x")

    def prune(answer) -> str:
        monkeypatch.setattr("pyimgtag.cleanup_drift.fetch_photos_membership", lambda: answer)
        assert main(["cleanup-drift", "--prune", "--db", str(album.db)]) == 0
        return capsys.readouterr().out

    assert "0 deleted" in prune((set(), "timeout"))
    assert len(images(album.db)) == 4
    assert "1 deleted" in prune((set(ids[:2]), None))
    assert sorted(images(album.db)) == [files[0].name, files[1].name, files[3].name]


@pytest.mark.workflow("CLI-07", case="safety", kind="real")
def test_an_emptied_library_is_not_forgotten(
    tmp_path: Path, model: FakeModel, no_photos_app: dict[str, str]
) -> None:
    """The whole drive is away, so nothing at all can be confirmed."""
    album = tagged(tmp_path, model)
    stored = everything(album)
    shutil.move(album.photos, tmp_path / "away")
    result = album.cli("cleanup-drift", "--prune", env=no_photos_app)
    assert "0 deleted" in result.stdout
    assert everything(album) == stored


@pytest.mark.workflow("CLI-07", case="safety", kind="simulated")
def test_a_drive_that_goes_away_during_the_prune_keeps_its_rows(
    tmp_path: Path, model: FakeModel, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """One photo is really gone; then the whole folder is, before the rows are deleted."""
    album = tagged(tmp_path, model)
    (album.photos / "a" / "1.jpg").unlink()

    def scan_then_unplug(db, **_options):
        report = scan_drift(db, fetch_membership=lambda: (set(), PLATFORM_UNSUPPORTED))
        assert report.disk_missing == 1
        _unplug(album.photos / "a")
        return report

    monkeypatch.setattr("pyimgtag.commands.cleanup_drift.scan_drift", scan_then_unplug)
    code = main(["cleanup-drift", "--prune", "--db", str(album.db)])

    shown = capsys.readouterr()
    assert code == 0
    assert len(images(album.db)) == 5
    assert "0 deleted" in shown.out
    assert "1 row(s) kept" in shown.err
