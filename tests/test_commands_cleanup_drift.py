"""Tests for the ``cleanup-drift`` CLI subcommand.

These tests stay platform-agnostic: the AppleScript probe is mocked
through the ``fetch_membership`` seam exposed by
:func:`pyimgtag.cleanup_drift.scan_drift`, so the suite never shells
out to ``osascript`` and runs identically on Linux CI runners.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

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
