"""Tests for the ``cleanup-drift`` CLI subcommand.

These tests stay platform-agnostic: the AppleScript probe is mocked
through the ``fetch_membership`` seam exposed by
:func:`pyimgtag.cleanup_drift.scan_drift`, so the suite never shells
out to ``osascript`` and runs identically on Linux CI runners.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

from pyimgtag.applescript_writer import _parse_membership_output
from pyimgtag.cleanup_drift import (
    CAT_DISK_MISSING,
    CAT_PHOTOS_MISSING,
    CAT_PRESENT,
    CAT_UNREACHABLE,
    DriftReport,
    _classify,
    prune_drift,
    scan_drift,
)
from pyimgtag.commands.cleanup_drift import cmd_cleanup_drift
from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB


def _seed(db_path: Path, tmp_path: Path) -> tuple[str, str, str]:
    """Insert three rows: present, disk_missing, photos_missing.

    Returns (present_path, disk_missing_path, photos_missing_path) so
    individual tests can assert which row got pruned.
    """
    present = tmp_path / "present.jpg"
    present.write_bytes(b"\x00")  # exists on disk
    photos_missing = tmp_path / "photos_missing.jpg"
    photos_missing.write_bytes(b"\x00")  # also on disk, just absent from Photos
    disk_missing = tmp_path / "disk_missing.jpg"
    disk_missing.write_bytes(b"\x00")  # we delete this below

    with ProgressDB(db_path=db_path) as db:
        for p in (present, photos_missing, disk_missing):
            db.mark_done(
                p,
                ImageResult(file_path=str(p), file_name=p.name, processing_status="ok"),
            )

    # Now nuke the disk_missing file so the scanner sees the dead row.
    disk_missing.unlink()

    return str(present), str(disk_missing), str(photos_missing)


def _membership_factory(present_paths: list[str]) -> callable:
    """Return a fake ``fetch_membership`` that exposes only *present_paths*."""
    membership = {Path(p).name for p in present_paths}

    def _fake() -> tuple[set[str], str | None]:
        return membership, None

    return _fake


class TestClassify:
    @pytest.mark.parametrize("error", [PermissionError("denied"), OSError(5, "I/O error")])
    def test_a_file_that_cannot_be_checked_is_not_called_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
    ) -> None:
        def _boom(_path: str) -> None:
            raise error

        monkeypatch.setattr("pyimgtag.cleanup_drift.os.stat", _boom)
        assert _classify(str(tmp_path / "weird.jpg"), {"weird.jpg"}) == CAT_UNREACHABLE

    def test_disk_missing_overrides_photos(self, tmp_path: Path) -> None:
        # File doesn't exist on disk — disk_missing always wins, even
        # if the (mock) Photos.app would report it as present.
        gone = tmp_path / "gone.jpg"
        (tmp_path / "other.jpg").write_bytes(b"x")
        assert _classify(str(gone), {"gone.jpg"}) == CAT_DISK_MISSING

    def test_a_hidden_file_does_not_make_an_empty_folder_a_mounted_one(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / ".DS_Store").write_bytes(b"x")
        assert _classify(str(tmp_path / "gone.jpg"), None) == CAT_UNREACHABLE

    def test_photos_missing_when_membership_lacks_filename(self, tmp_path: Path) -> None:
        on_disk = tmp_path / "still.jpg"
        on_disk.write_bytes(b"x")
        assert _classify(str(on_disk), set()) == CAT_PHOTOS_MISSING

    def test_present_when_filename_in_membership(self, tmp_path: Path) -> None:
        on_disk = tmp_path / "still.jpg"
        on_disk.write_bytes(b"x")
        assert _classify(str(on_disk), {"still.jpg"}) == CAT_PRESENT

    def test_present_when_membership_unavailable(self, tmp_path: Path) -> None:
        # ``None`` membership = degraded probe; on-disk rows collapse
        # into ``present`` so the prune step is conservative.
        on_disk = tmp_path / "still.jpg"
        on_disk.write_bytes(b"x")
        assert _classify(str(on_disk), None) == CAT_PRESENT

    def test_uuid_stem_resolves_via_membership(self, tmp_path: Path) -> None:
        uuid_name = "0110B5A5-C112-4F30-A21D-CBB99BBA3985.jpg"
        on_disk = tmp_path / uuid_name
        on_disk.write_bytes(b"x")
        # Photos can expose either the UUID stem or the filename. The
        # classifier accepts both spellings.
        stem = uuid_name.split(".")[0]
        assert _classify(str(on_disk), {stem}) == CAT_PRESENT


class TestScanDrift:
    def test_classifies_three_categories(self, tmp_path: Path) -> None:
        db_path = tmp_path / "drift.db"
        present, disk_missing, photos_missing = _seed(db_path, tmp_path)
        with ProgressDB(db_path=db_path) as db:
            report = scan_drift(db, fetch_membership=_membership_factory([present]))

        assert report.total == 3
        assert report.present == 1
        assert report.disk_missing == 1
        assert report.photos_missing == 1
        assert sorted(report.dead_paths) == sorted([disk_missing, photos_missing])

    def test_progress_heartbeat_emitted_on_interval(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Shrink the heartbeat cadence so a couple of rows trip it; the
        # progress callback should then receive a "[drift] scanned" pulse.
        monkeypatch.setattr("pyimgtag.cleanup_drift._PROGRESS_EVERY", 2)

        db_path = tmp_path / "drift.db"
        with ProgressDB(db_path=db_path) as db:
            for i in range(3):
                p = tmp_path / f"img{i}.jpg"
                p.write_bytes(b"\x00")
                db.mark_done(
                    p,
                    ImageResult(file_path=str(p), file_name=p.name, processing_status="ok"),
                )

        messages: list[str] = []

        def _fake() -> tuple[set[str], str | None]:
            return set(), None

        with ProgressDB(db_path=db_path) as db:
            scan_drift(db, fetch_membership=_fake, progress=messages.append)

        # At least one mid-scan heartbeat must have fired at the 2-row mark.
        assert any("scanned 2 rows" in m for m in messages)

    def test_probe_error_collapses_photos_missing(self, tmp_path: Path) -> None:
        db_path = tmp_path / "drift.db"
        _, disk_missing, _ = _seed(db_path, tmp_path)

        def _broken() -> tuple[set[str], str | None]:
            return set(), "parse_error"

        with ProgressDB(db_path=db_path) as db:
            report = scan_drift(db, fetch_membership=_broken)

        assert report.photos_probe_error == "parse_error"
        # Without a usable membership map, only ``disk_missing`` rows
        # are detectable; the other two collapse into ``present``.
        assert report.disk_missing == 1
        assert report.photos_missing == 0
        assert report.present == 2
        assert report.dead_paths == [disk_missing]


class TestPruneDrift:
    def test_prune_flushes_full_batches(self, tmp_path: Path) -> None:
        # batch_size=2 with three dead paths forces the mid-loop flush
        # (the ``len(batch) >= batch_size`` branch) plus the trailing
        # flush of the remainder.
        db_path = tmp_path / "drift.db"
        paths = []
        with ProgressDB(db_path=db_path) as db:
            for i in range(3):
                p = tmp_path / f"dead{i}.jpg"
                p.write_bytes(b"\x00")
                db.mark_done(
                    p,
                    ImageResult(file_path=str(p), file_name=p.name, processing_status="ok"),
                )
                paths.append(str(p))

        with ProgressDB(db_path=db_path) as db:
            removed = prune_drift(db, paths, batch_size=2)
            assert removed == 3
            assert db.count_images() == 0

    def test_prune_removes_only_dead_paths(self, tmp_path: Path) -> None:
        db_path = tmp_path / "drift.db"
        present, disk_missing, photos_missing = _seed(db_path, tmp_path)
        with ProgressDB(db_path=db_path) as db:
            removed = prune_drift(db, [disk_missing, photos_missing])
            assert removed == 2
            remaining = sorted(db.iter_image_paths())
            assert remaining == [present]


class TestCmdCleanupDrift:
    def _ns(
        self, db_path: Path, *, prune: bool = False, prune_photos_missing: bool = False
    ) -> argparse.Namespace:
        return argparse.Namespace(
            db=str(db_path),
            dry_run=not (prune or prune_photos_missing),
            prune=prune,
            prune_photos_missing=prune_photos_missing,
        )

    def test_dry_run_does_not_delete(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "drift.db"
        present, disk_missing, photos_missing = _seed(db_path, tmp_path)

        # Patch the bulk Photos probe so the test stays platform-agnostic.
        monkeypatch.setattr(
            "pyimgtag.cleanup_drift.fetch_photos_membership",
            _membership_factory([present]),
        )

        rc = cmd_cleanup_drift(self._ns(db_path, prune=False))
        assert rc == 0
        captured = capsys.readouterr()
        assert "would delete" in captured.out
        assert "3 rows in DB" in captured.out
        assert "2 with missing file" in captured.out

        # DB still has all three rows.
        with ProgressDB(db_path=db_path) as db:
            assert db.count_images() == 3

    def test_prune_deletes_only_disk_missing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--prune removes the gone-from-disk row but LEAVES photos_missing,
        which is only deletable via the explicit opt-in flag."""
        db_path = tmp_path / "drift.db"
        present, disk_missing, photos_missing = _seed(db_path, tmp_path)
        monkeypatch.setattr(
            "pyimgtag.cleanup_drift.fetch_photos_membership",
            _membership_factory([present]),
        )

        rc = cmd_cleanup_drift(self._ns(db_path, prune=True))
        assert rc == 0
        captured = capsys.readouterr()
        assert "1 deleted" in captured.out

        with ProgressDB(db_path=db_path) as db:
            remaining = sorted(db.iter_image_paths())
            # photos_missing survives — its file is still on disk.
            assert remaining == sorted([present, photos_missing])

    def test_prune_photos_missing_flag_deletes_both(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "drift.db"
        present, disk_missing, photos_missing = _seed(db_path, tmp_path)
        monkeypatch.setattr(
            "pyimgtag.cleanup_drift.fetch_photos_membership",
            _membership_factory([present]),
        )

        rc = cmd_cleanup_drift(self._ns(db_path, prune_photos_missing=True))
        assert rc == 0
        captured = capsys.readouterr()
        assert "2 deleted" in captured.out

        with ProgressDB(db_path=db_path) as db:
            assert sorted(db.iter_image_paths()) == [present]

    def test_probe_error_degrades_gracefully(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A ``-2741`` parse failure must still let the disk-only check run."""
        db_path = tmp_path / "drift.db"
        _, disk_missing, _ = _seed(db_path, tmp_path)

        def _broken() -> tuple[set[str], str | None]:
            return set(), "parse_error"

        monkeypatch.setattr("pyimgtag.cleanup_drift.fetch_photos_membership", _broken)

        rc = cmd_cleanup_drift(self._ns(db_path, prune=True))
        assert rc == 0
        captured = capsys.readouterr()
        # Only the disk_missing row should have been pruned — the
        # photos_missing classification cannot be inferred here.
        with ProgressDB(db_path=db_path) as db:
            remaining = sorted(db.iter_image_paths())
            assert disk_missing not in remaining
            assert len(remaining) == 2
        assert "Photos.app probe degraded" in captured.err


class TestDryRunPrunePhotosMissingRejected:
    """Regression: --dry-run combined with --prune-photos-missing must never prune."""

    def test_main_rejects_combination_and_leaves_rows_intact(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pyimgtag.main import main

        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        db_path = tmp_path / "drift.db"
        present, _, _ = _seed(db_path, tmp_path)
        # If the post-parse rejection ever regressed, the handler must not
        # shell out to osascript — keep the probe mocked either way.
        monkeypatch.setattr(
            "pyimgtag.cleanup_drift.fetch_photos_membership",
            _membership_factory([present]),
        )

        with pytest.raises(SystemExit) as exc:
            main(["cleanup-drift", "--db", str(db_path), "--dry-run", "--prune-photos-missing"])
        assert exc.value.code == 2

        # No row was pruned — the explicit dry run stayed a dry run.
        with ProgressDB(db_path=db_path) as db:
            assert db.count_images() == 3


class TestDriftReport:
    def test_sample_clipped_to_n(self) -> None:
        report = DriftReport(dead_paths=[f"/p/{i}.jpg" for i in range(50)])
        assert len(report.sample(20)) == 20
        assert report.sample(20)[0] == "/p/0.jpg"

    def test_dead_count_sums_disk_and_photos(self) -> None:
        report = DriftReport(disk_missing=3, photos_missing=4)
        assert report.dead_count == 7


class TestTerminalPolish:
    """#441: no Photos probe off macOS, and one summary."""

    def test_no_photos_probe_noise_off_macos(self, tmp_path: Path, monkeypatch) -> None:
        from pyimgtag import cleanup_drift

        db_path = tmp_path / "drift.db"
        _seed(db_path, tmp_path)
        monkeypatch.setattr(cleanup_drift.sys, "platform", "linux")
        # What the real probe answers off macOS.
        monkeypatch.setattr(
            cleanup_drift, "fetch_photos_membership", lambda: (set(), "platform_unsupported")
        )
        messages: list[str] = []
        with ProgressDB(db_path=db_path) as db:
            report = cleanup_drift.scan_drift(db, progress=messages.append)
        assert messages == []
        assert report.photos_probe_error == "platform_unsupported"
        assert report.photos_missing == 0

    def test_one_summary_and_no_degraded_note_off_macos(self, tmp_path: Path, capsys, monkeypatch):
        from pyimgtag import cleanup_drift

        db_path = tmp_path / "drift.db"
        _seed(db_path, tmp_path)
        monkeypatch.setattr(cleanup_drift.sys, "platform", "linux")
        monkeypatch.setattr(
            cleanup_drift, "fetch_photos_membership", lambda: (set(), "platform_unsupported")
        )
        assert cmd_cleanup_drift(self._ns(db_path)) == 0
        captured = capsys.readouterr()
        output = captured.out + captured.err
        assert "[drift] scanned" not in output  # small DB: no heartbeat, no repeat
        assert output.count("rows in DB") == 1
        assert "probe degraded" not in output
        assert "Probing Apple Photos" not in output

    @staticmethod
    def _ns(db_path: Path) -> argparse.Namespace:
        return argparse.Namespace(
            db=str(db_path), dry_run=True, prune=False, prune_photos_missing=False
        )


def _photo_id(number: int) -> str:
    return f"{number:08d}-AAAA-4BBB-8CCC-DDDDDDDDDDDD"


class _Library:
    """A Photos library package with two originals on the disk and some that are not."""

    def __init__(self, root: Path, name: str = "Photos Library") -> None:
        self.package = root / f"{name}.photoslibrary"
        self.folder = self.package / "originals" / "A"
        self.folder.mkdir(parents=True)

    def original(self, number: int, *, on_disk: bool = False) -> str:
        path = self.folder / f"{_photo_id(number)}.heic"
        if on_disk:
            path.write_bytes(b"x")
        return str(path)


def _answer(*numbers: int) -> tuple[set[str], str | None]:
    """What the probe returns for an open library with these photos."""
    lines = "".join(f"{_photo_id(n)}/L0/001\tIMG_{n}.HEIC\n" for n in numbers)
    return _parse_membership_output(lines), None


def _store(db_path: Path, paths: list[str]) -> None:
    with ProgressDB(db_path=db_path) as db:
        for path in paths:
            db.mark_done(
                Path(path),
                ImageResult(file_path=path, file_name=Path(path).name, processing_status="ok"),
            )


def _after_prune(
    db_path: Path, answer: tuple[set[str], str | None]
) -> tuple[DriftReport, set[str]]:
    """Scan and prune as ``cleanup-drift --prune`` does; the report and what is left."""
    with ProgressDB(db_path=db_path) as db:
        report = scan_drift(db, fetch_membership=lambda: answer)
        prune_drift(db, report.disk_missing_paths, still=CAT_DISK_MISSING, photos=report.photos)
        return report, set(db.iter_image_paths())


class TestPhotosThatAreOnlyInICloud:
    """A file that macOS took off the disk is not a file that is gone."""

    def test_an_original_that_photos_knows_is_kept(self, tmp_path: Path) -> None:
        library = _Library(tmp_path)
        here, cloud, gone = (
            library.original(1, on_disk=True),
            library.original(2),
            library.original(3),
        )
        _store(tmp_path / "t.db", [here, cloud, gone])
        report, left = _after_prune(tmp_path / "t.db", _answer(1, 2))
        assert left == {here, cloud}
        assert (report.in_icloud, report.disk_missing, report.present) == (1, 1, 1)

    @pytest.mark.parametrize("error", ["timeout", "applescript_failed", "platform_unsupported"])
    def test_without_an_answer_of_photos_nothing_of_a_library_is_gone(
        self, tmp_path: Path, error: str
    ) -> None:
        library = _Library(tmp_path)
        here, lost = library.original(1, on_disk=True), library.original(2)
        _store(tmp_path / "t.db", [here, lost])
        report, left = _after_prune(tmp_path / "t.db", (set(), error))
        assert left == {here, lost}
        assert report.disk_missing == 0
        assert report.unreachable_paths == report.not_confirmed_paths == [lost]

    def test_the_answer_says_nothing_about_a_second_library(self, tmp_path: Path) -> None:
        opened, other = _Library(tmp_path), _Library(tmp_path, "Old")
        known, elsewhere, lost = (
            opened.original(1, on_disk=True),
            other.original(5, on_disk=True),
            other.original(6),
        )
        _store(tmp_path / "t.db", [known, elsewhere, lost])
        report, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {known, elsewhere, lost}
        assert report.not_confirmed_paths == [lost]

    def test_a_copy_of_the_open_library_makes_the_answer_unclear(self, tmp_path: Path) -> None:
        """Both have the same ids, so nobody can say which one Photos has open."""
        opened, copy = _Library(tmp_path), _Library(tmp_path, "Copy")
        paths = [opened.original(1, on_disk=True), copy.original(1, on_disk=True)]
        lost = [opened.original(2), copy.original(2)]
        _store(tmp_path / "t.db", paths + lost)
        report, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {*paths, *lost}
        assert set(report.not_confirmed_paths) == set(lost)

    def test_a_library_that_moved_does_not_make_the_answer_unclear(self, tmp_path: Path) -> None:
        opened = _Library(tmp_path)
        here, gone = opened.original(1, on_disk=True), opened.original(2)
        moved = tmp_path / "Moved.photoslibrary" / "originals" / "A" / f"{_photo_id(1)}.heic"
        _store(tmp_path / "t.db", [here, gone, str(moved)])
        report, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {here, str(moved)}
        # The package is away, as on a drive that is not connected: --prune-unreachable
        # can still delete the rows of the old place, although Photos knows the photo.
        assert report.unreachable_paths == [str(moved)]
        assert report.not_confirmed_paths == []

    def test_one_unknown_photo_on_the_disk_makes_the_answer_incomplete(
        self, tmp_path: Path
    ) -> None:
        """An older copy is open, or AppleScript left photos out: the answer proves nothing."""
        library = _Library(tmp_path)
        here = [library.original(n, on_disk=True) for n in range(1, 6)]
        lost = [library.original(n) for n in range(6, 9)]
        _store(tmp_path / "t.db", here + lost)
        report, left = _after_prune(tmp_path / "t.db", _answer(1, 2, 3, 4))
        assert left == {*here, *lost}
        assert report.not_confirmed_paths == lost
        assert report.photos is not None
        assert report.photos.incomplete == {str(library.package)}

        # 30 days later it has left Recently Deleted, and the disk.
        Path(here[4]).unlink()
        _, left = _after_prune(tmp_path / "t.db", _answer(1, 2, 3, 4))
        assert left == set(here[:4])

    def test_an_original_that_cannot_be_checked_makes_the_answer_incomplete(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        library = _Library(tmp_path)
        here, locked, lost = (
            library.original(1, on_disk=True),
            library.original(2),
            library.original(3),
        )
        _store(tmp_path / "t.db", [here, locked, lost])
        real = os.stat

        def stat(path, *args, **kwargs):
            if str(path) == locked:
                raise PermissionError("denied")
            return real(path, *args, **kwargs)

        monkeypatch.setattr("pyimgtag.cleanup_drift.os.stat", stat)
        _, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {here, locked, lost}

    def test_two_spellings_of_one_library_are_one_library(self, tmp_path: Path) -> None:
        """As on a disk that takes capitals and small letters as the same."""
        library = _Library(tmp_path)
        here, gone = library.original(1, on_disk=True), library.original(2)
        also = tmp_path / "PHOTOS LIBRARY.PHOTOSLIBRARY"
        if not also.exists():
            pytest.skip("this disk tells capitals and small letters apart")
        spelled = [str(also / Path(path).relative_to(library.package)) for path in (here, gone)]
        _store(tmp_path / "t.db", [here, gone, *spelled])
        _, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {here, spelled[0]}

    def test_an_unknown_photo_under_another_path_of_the_library_counts(
        self, tmp_path: Path
    ) -> None:
        library = _Library(tmp_path)
        link = tmp_path / "Link.photoslibrary"
        try:
            link.symlink_to(library.package, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"this system cannot create symbolic links here: {exc}")
        here, unknown, lost = (
            library.original(1, on_disk=True),
            library.original(2, on_disk=True),
            library.original(3),
        )
        through_link = str(link / Path(unknown).relative_to(library.package))
        _store(tmp_path / "t.db", [here, through_link, lost])
        _, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {here, through_link, lost}

    def test_two_paths_of_one_library_are_one_library(self, tmp_path: Path) -> None:
        library = _Library(tmp_path)
        link = tmp_path / "Link.photoslibrary"
        try:
            link.symlink_to(library.package, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"this system cannot create symbolic links here: {exc}")
        here, gone = library.original(1, on_disk=True), library.original(2)
        also = [str(link / Path(path).relative_to(library.package)) for path in (here, gone)]
        _store(tmp_path / "t.db", [here, gone, *also])
        _, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {here, also[0]}

    def test_a_file_without_an_id_as_name_cannot_be_confirmed(self, tmp_path: Path) -> None:
        """Older libraries keep originals under their own names, which are not unique."""
        library = _Library(tmp_path)
        here = library.original(1, on_disk=True)
        masters = library.package / "Masters" / "2015"
        masters.mkdir(parents=True)
        (masters / "IMG_8.JPG").write_bytes(b"x")
        lost = str(masters / "IMG_9.JPG")
        _store(tmp_path / "t.db", [here, lost])
        report, left = _after_prune(tmp_path / "t.db", _answer(1))
        assert left == {here, lost}
        assert report.not_confirmed_paths == [lost]

    def test_an_emptied_folder_of_the_open_library(self, tmp_path: Path) -> None:
        """Every original of the folder is in iCloud: known ones are not unreachable."""
        library = _Library(tmp_path)
        elsewhere = library.package / "originals" / "B" / f"{_photo_id(1)}.heic"
        elsewhere.parent.mkdir()
        elsewhere.write_bytes(b"x")
        cloud, unknown = library.original(2), library.original(3)
        _store(tmp_path / "t.db", [str(elsewhere), cloud, unknown])
        report, left = _after_prune(tmp_path / "t.db", _answer(1, 2))
        assert left == {str(elsewhere), cloud, unknown}
        assert report.in_icloud == 1
        # As before: an empty folder proves nothing.
        assert report.unreachable_paths == [unknown]

    @pytest.mark.parametrize("neighbour", [True, False])
    def test_a_file_with_an_icloud_placeholder_is_kept(
        self, tmp_path: Path, neighbour: bool
    ) -> None:
        folder = tmp_path / "photos"
        folder.mkdir()
        if neighbour:
            (folder / "other.jpg").write_bytes(b"x")
        (folder / ".cloud.jpg.icloud").write_bytes(b"x")
        cloud = str(folder / "cloud.jpg")
        _store(tmp_path / "t.db", [cloud])
        report, left = _after_prune(tmp_path / "t.db", (set(), "platform_unsupported"))
        assert left == {cloud}
        assert (report.in_icloud, report.unreachable) == (1, 0)

    def test_the_last_look_before_the_delete_sees_a_new_placeholder(self, tmp_path: Path) -> None:
        folder = tmp_path / "photos"
        folder.mkdir()
        (folder / "other.jpg").write_bytes(b"x")
        cloud = str(folder / "cloud.jpg")
        _store(tmp_path / "t.db", [cloud])
        with ProgressDB(db_path=tmp_path / "t.db") as db:
            report = scan_drift(db, fetch_membership=lambda: (set(), "platform_unsupported"))
            assert report.disk_missing_paths == [cloud]
            (folder / ".cloud.jpg.icloud").write_bytes(b"x")
            kept: list[str] = []
            deleted = prune_drift(db, report.disk_missing_paths, still=CAT_DISK_MISSING, kept=kept)
            assert (deleted, kept) == (0, [cloud])

    def test_a_prune_without_the_answer_of_photos_keeps_a_library(self, tmp_path: Path) -> None:
        library = _Library(tmp_path)
        here, gone = library.original(1, on_disk=True), library.original(2)
        _store(tmp_path / "t.db", [here, gone])
        with ProgressDB(db_path=tmp_path / "t.db") as db:
            kept: list[str] = []
            assert prune_drift(db, [gone], still=CAT_DISK_MISSING, kept=kept) == 0
            assert kept == [gone]


class TestICloudInTheCommand:
    def _run(
        self, db_path: Path, monkeypatch: pytest.MonkeyPatch, answer: object, *flags: str
    ) -> int:
        from pyimgtag.main import main

        monkeypatch.setattr("pyimgtag.cleanup_drift.fetch_photos_membership", lambda: answer)
        return main(["cleanup-drift", "--db", str(db_path), *flags])

    def test_what_is_kept_is_counted_and_explained(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened, other = _Library(tmp_path), _Library(tmp_path, "Old")
        paths = [
            opened.original(1, on_disk=True),
            opened.original(2),
            opened.original(3),
            other.original(5, on_disk=True),
            other.original(6),
        ]
        _store(tmp_path / "t.db", paths)
        answer = _answer(1, 2)

        assert self._run(tmp_path / "t.db", monkeypatch, answer) == 0
        shown = capsys.readouterr()
        assert "1 would delete" in shown.out
        assert paths[2] in shown.out and paths[1] not in shown.out
        assert "1 row(s) kept: the file is not on this Mac" in shown.err
        assert "1 row(s) kept: the file is missing from a Photos library" in shown.err
        assert f"  {other.package}\n" in shown.err
        assert "cannot be read" not in shown.err

        assert self._run(tmp_path / "t.db", monkeypatch, answer, "--prune") == 0
        assert "1 deleted" in capsys.readouterr().out
        with ProgressDB(db_path=tmp_path / "t.db") as db:
            assert set(db.iter_image_paths()) == {*paths} - {paths[2]}

    def test_an_incomplete_answer_is_explained(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        library = _Library(tmp_path)
        paths = [library.original(1, on_disk=True), library.original(2, on_disk=True)]
        _store(tmp_path / "t.db", [*paths, library.original(3)])
        assert self._run(tmp_path / "t.db", monkeypatch, _answer(1), "--prune") == 0
        shown = capsys.readouterr()
        assert "0 deleted" in shown.out
        assert "note: 1 row(s) kept: the file is missing from a Photos library" in shown.err
        assert "every photo of that library that is in the database and on the disk" in shown.err
        assert "If this stays, Photos may never list some photos" in shown.err
        assert (
            "Recently Deleted stay on the disk for up to 30 days, so try again later" in shown.err
        )
        assert f"  {library.package}\n" in shown.err
        assert "Open that library in Photos" not in shown.err

    def test_prune_unreachable_never_deletes_what_photos_has(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened, other = _Library(tmp_path), _Library(tmp_path, "Old")
        here, cloud, lost = (
            opened.original(1, on_disk=True),
            opened.original(2),
            other.original(6),
        )
        _store(tmp_path / "t.db", [here, cloud, lost])
        (other.folder / "something").write_bytes(b"x")
        assert self._run(tmp_path / "t.db", monkeypatch, _answer(1, 2), "--prune-unreachable") == 0
        assert "1 deleted" in capsys.readouterr().out
        with ProgressDB(db_path=tmp_path / "t.db") as db:
            assert set(db.iter_image_paths()) == {here, cloud}

    @pytest.mark.parametrize(
        "window", ["file back", "library away", "subfolder away", "subfolder empty", "folder back"]
    )
    def test_prune_unreachable_looks_again_before_the_delete(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        window: str,
    ) -> None:
        """A long scan, and then the person connects or disconnects a drive."""
        library = _Library(tmp_path)
        here, cloud = library.original(1, on_disk=True), library.original(2)
        # The rest of the library stays when only one of its folders goes away.
        (library.package / "database").mkdir()
        away = tmp_path / "drive" / "x.jpg"
        _store(tmp_path / "t.db", [here, cloud, str(away)])

        def scan_then_change(db, **_options):
            report = scan_drift(db, fetch_membership=lambda: (set(), "timeout"))
            assert report.unreachable_paths == [cloud, str(away)]
            if window == "file back":
                Path(cloud).write_bytes(b"x")
            elif window == "library away":
                library.package.rename(tmp_path / "gone")
            elif window == "subfolder away":
                Path(cloud).parent.rename(tmp_path / "gone")
            elif window == "subfolder empty":
                Path(here).unlink()
            else:
                away.parent.mkdir()
                away.write_bytes(b"x")
            return report

        monkeypatch.setattr("pyimgtag.commands.cleanup_drift.scan_drift", scan_then_change)
        assert self._run(tmp_path / "t.db", monkeypatch, None, "--prune-unreachable") == 0

        shown = capsys.readouterr()
        kept = str(away) if window == "folder back" else cloud
        with ProgressDB(db_path=tmp_path / "t.db") as db:
            assert set(db.iter_image_paths()) == {here, kept}
        assert "1 deleted" in shown.out
        assert "note: 1 row(s) kept: something changed after the scan" in shown.err
