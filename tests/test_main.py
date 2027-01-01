"""Tests for pyimgtag CLI argument parsing and subcommands."""

from __future__ import annotations

import argparse
import contextlib
from unittest.mock import MagicMock, patch

import pytest

from pyimgtag.commands.run import _process_one
from pyimgtag.main import build_parser, main
from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB


class TestBuildParser:
    def test_parser_creates_successfully(self):
        assert build_parser() is not None

    def test_version_flag(self):
        with pytest.raises(SystemExit) as exc:
            build_parser().parse_args(["--version"])
        assert exc.value.code == 0

    def test_no_subcommand_returns_1(self):
        result = main([])
        assert result == 1

    def test_run_input_dir(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp/photos"])
        assert args.input_dir == "/tmp/photos"
        assert args.photos_library is None

    def test_run_photos_library(self):
        args = build_parser().parse_args(["run", "--photos-library", "/tmp/lib.photoslibrary"])
        assert args.photos_library == "/tmp/lib.photoslibrary"
        assert args.input_dir is None

    def test_run_mutual_exclusion(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["run", "--input-dir", "/a", "--photos-library", "/b"])

    def test_run_requires_source(self):
        with pytest.raises(SystemExit):
            main(["run"])

    def test_run_default_model(self):
        # The argparse default is now ``None`` so the per-backend default can
        # apply at runtime (gemma4:e4b for ollama, claude-sonnet-4-6 for
        # anthropic, etc.). The handler resolves ``None`` to the right model.
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.model is None
        assert args.backend == "ollama"

    def test_run_custom_model(self):
        args = build_parser().parse_args(["run", "--model", "gemma4:e12b", "--input-dir", "/tmp"])
        assert args.model == "gemma4:e12b"

    def test_run_default_max_dim(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.max_dim == 1280

    def test_run_limit(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--limit", "20"])
        assert args.limit == 20

    def test_run_date_filters(self):
        args = build_parser().parse_args(
            ["run", "--input-dir", "/tmp", "--date-from", "2026-01-01", "--date-to", "2026-12-31"]
        )
        assert args.date_from == "2026-01-01"
        assert args.date_to == "2026-12-31"

    def test_run_single_date(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--date", "2026-04-01"])
        assert args.date == "2026-04-01"

    def test_run_dry_run_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--dry-run"])
        assert args.dry_run is True

    def test_run_skip_no_gps(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--skip-no-gps"])
        assert args.skip_no_gps is True

    def test_run_extensions_default(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.extensions == "jpg,jpeg,heic,png,tif,tiff,webp"

    def test_run_extensions_custom(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--extensions", "jpg,png"])
        assert args.extensions == "jpg,png"

    def test_run_extensions_raw_example_in_help(self):
        """RAW extensions should appear somewhere reachable in the help output."""
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with contextlib.suppress(SystemExit):
            with redirect_stdout(buf):
                build_parser().parse_args(["run", "--help"])
        assert "cr2" in buf.getvalue().lower()

    def test_run_dedup_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--dedup"])
        assert args.dedup is True

    def test_run_dedup_threshold(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--dedup-threshold", "3"])
        assert args.dedup_threshold == 3

    def test_run_db_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--db", "/tmp/my.db"])
        assert args.db == "/tmp/my.db"

    def test_run_no_cache_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--no-cache"])
        assert args.no_cache is True

    def test_run_no_recursive_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--no-recursive"])
        assert args.no_recursive is True

    def test_run_recursive_by_default(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.no_recursive is False

    def test_run_newest_first_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--newest-first"])
        assert args.newest_first is True

    def test_run_newest_first_default_false(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.newest_first is False

    def test_run_output_flags(self):
        args = build_parser().parse_args(
            [
                "run",
                "--input-dir",
                "/tmp",
                "--output-json",
                "out.json",
                "--output-csv",
                "out.csv",
                "--jsonl-stdout",
            ]
        )
        assert args.output_json == "out.json"
        assert args.output_csv == "out.csv"
        assert args.jsonl_stdout is True

    def test_run_verbose_short(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "-v"])
        assert args.verbose is True

    def test_run_help_exits_zero(self):
        with pytest.raises(SystemExit) as exc:
            build_parser().parse_args(["run", "--help"])
        assert exc.value.code == 0

    def test_status_subcommand_parses(self):
        args = build_parser().parse_args(["status"])
        assert args.subcommand == "status"
        assert args.db is None

    def test_status_subcommand_with_db(self):
        args = build_parser().parse_args(["status", "--db", "/tmp/my.db"])
        assert args.subcommand == "status"
        assert args.db == "/tmp/my.db"

    def test_reprocess_subcommand_parses(self):
        args = build_parser().parse_args(["reprocess"])
        assert args.subcommand == "reprocess"
        assert args.db is None
        assert args.status is None

    def test_reprocess_subcommand_with_status(self):
        args = build_parser().parse_args(["reprocess", "--status", "error"])
        assert args.subcommand == "reprocess"
        assert args.status == "error"

    def test_preflight_subcommand_parses(self):
        args = build_parser().parse_args(["preflight"])
        assert args.subcommand == "preflight"

    def test_preflight_default_model(self):
        args = build_parser().parse_args(["preflight"])
        assert args.model == "gemma4:e4b"

    def test_preflight_custom_model(self):
        args = build_parser().parse_args(["preflight", "--model", "llava:latest"])
        assert args.model == "llava:latest"

    def test_run_sidecar_only_flag(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--sidecar-only"])
        assert args.sidecar_only is True

    def test_run_sidecar_only_default_false(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.sidecar_only is False

    def test_run_metadata_format_default(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.metadata_format == "auto"

    def test_run_metadata_format_xmp(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--metadata-format", "xmp"])
        assert args.metadata_format == "xmp"

    def test_run_metadata_format_iptc(self):
        args = build_parser().parse_args(
            ["run", "--input-dir", "/tmp", "--metadata-format", "iptc"]
        )
        assert args.metadata_format == "iptc"

    def test_run_metadata_format_exif(self):
        args = build_parser().parse_args(
            ["run", "--input-dir", "/tmp", "--metadata-format", "exif"]
        )
        assert args.metadata_format == "exif"

    def test_run_metadata_format_invalid_rejected(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["run", "--input-dir", "/tmp", "--metadata-format", "badvalue"]
            )


class TestPostParseValidation:
    """Post-parse flag-combination checks performed by main()."""

    def test_run_date_with_date_from_rejected(self, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        with pytest.raises(SystemExit) as exc:
            main(
                ["run", "--input-dir", "/tmp", "--date", "2026-04-01", "--date-from", "2026-01-01"]
            )
        assert exc.value.code == 2

    def test_run_date_with_date_to_rejected(self, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        with pytest.raises(SystemExit) as exc:
            main(["run", "--input-dir", "/tmp", "--date", "2026-04-01", "--date-to", "2026-12-31"])
        assert exc.value.code == 2

    def test_cleanup_drift_dry_run_with_prune_photos_missing_rejected(self, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        with pytest.raises(SystemExit) as exc:
            main(["cleanup-drift", "--dry-run", "--prune-photos-missing"])
        assert exc.value.code == 2


class TestCheckForUpdate:
    def test_skips_when_env_var_set(self, monkeypatch, capsys):
        from pyimgtag.main import _check_for_update

        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        _check_for_update()  # must return early, no output
        assert capsys.readouterr().err == ""

    def test_import_error_is_silent_no_op(self, monkeypatch, capsys):
        from pyimgtag import main as main_mod

        monkeypatch.delenv("PYIMGTAG_NO_UPDATE_CHECK", raising=False)
        # Force the lazy import of update_check to fail.
        with patch.dict("sys.modules", {"pyimgtag.update_check": None}):
            main_mod._check_for_update()
        assert capsys.readouterr().err == ""

    def test_latest_version_exception_is_swallowed(self, monkeypatch, capsys):
        from pyimgtag import main as main_mod

        monkeypatch.delenv("PYIMGTAG_NO_UPDATE_CHECK", raising=False)
        with (
            patch("pyimgtag.update_check.latest_pypi_version", side_effect=RuntimeError("net")),
            patch("pyimgtag.update_check.is_newer", return_value=True),
        ):
            main_mod._check_for_update()
        assert capsys.readouterr().err == ""

    def test_prints_banner_when_newer_available(self, monkeypatch, capsys):
        from pyimgtag import main as main_mod

        monkeypatch.delenv("PYIMGTAG_NO_UPDATE_CHECK", raising=False)
        with (
            patch("pyimgtag.update_check.latest_pypi_version", return_value="99.0.0"),
            patch("pyimgtag.update_check.is_newer", return_value=True),
        ):
            main_mod._check_for_update()
        err = capsys.readouterr().err
        assert "99.0.0 is available" in err
        assert "pip install --upgrade pyimgtag" in err

    def test_no_banner_when_not_newer(self, monkeypatch, capsys):
        from pyimgtag import main as main_mod

        monkeypatch.delenv("PYIMGTAG_NO_UPDATE_CHECK", raising=False)
        with (
            patch("pyimgtag.update_check.latest_pypi_version", return_value="0.0.1"),
            patch("pyimgtag.update_check.is_newer", return_value=False),
        ):
            main_mod._check_for_update()
        assert capsys.readouterr().err == ""


class TestMainUnknownSubcommand:
    def test_unknown_subcommand_prints_help_returns_1(self, monkeypatch, capsys):
        # Force args.subcommand to a value with no dispatch entry so the
        # ``handler is None`` guard prints help and returns 1.
        from pyimgtag import main as main_mod

        ns = argparse.Namespace(subcommand="bogus")
        fake_parser = MagicMock()
        fake_parser.parse_args.return_value = ns
        monkeypatch.setattr(main_mod, "build_parser", lambda: fake_parser)
        monkeypatch.setattr(main_mod, "_check_for_update", lambda: None)

        result = main_mod.main(["bogus"])
        assert result == 1
        fake_parser.print_help.assert_called()


class TestMainNoSource:
    def test_missing_dir_returns_error(self):
        result = main(["run", "--input-dir", "/nonexistent/path/12345"])
        assert result == 1

    def test_compute_dedup_map_empty(self, tmp_path):
        from pyimgtag.commands.run import _compute_dedup_map

        phash_map, skipped_dedup = _compute_dedup_map([], threshold=10)
        assert phash_map == {}
        assert skipped_dedup == set()


class TestStatusSubcommand:
    def test_status_empty_db(self, tmp_path):
        db_path = str(tmp_path / "test.db")
        ProgressDB(db_path).close()  # read-only commands need an existing --db
        result = main(["status", "--db", db_path])
        assert result == 0

    def test_status_output_format(self, tmp_path, capsys):
        db_path = str(tmp_path / "test.db")
        ProgressDB(db_path).close()  # read-only commands need an existing --db
        result = main(["status", "--db", db_path])
        assert result == 0
        out = capsys.readouterr().out
        assert "Progress:" in out
        assert "ok:" in out
        assert "error:" in out
        assert "pending:" in out

    def test_status_shows_counts(self, tmp_path, capsys):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img1 = tmp_path / "ok.jpg"
        img1.write_bytes(b"\x00" * 50)
        img2 = tmp_path / "err.jpg"
        img2.write_bytes(b"\x00" * 50)

        db = ProgressDB(db_path=db_path)
        ok_result = ImageResult(file_path=str(img1), file_name="ok.jpg", tags=["a"])
        db.mark_done(img1, ok_result)
        err_result = ImageResult(
            file_path=str(img2),
            file_name="err.jpg",
            processing_status="error",
            error_message="fail",
        )
        db.mark_done(img2, err_result)
        db.close()

        result = main(["status", "--db", str(db_path)])
        assert result == 0
        out = capsys.readouterr().out
        assert "1 / 2" in out


class TestReprocessSubcommand:
    def test_reprocess_empty_db(self, tmp_path, capsys):
        db_path = str(tmp_path / "test.db")
        result = main(["reprocess", "--db", db_path, "--yes"])
        assert result == 0
        assert "Reset 0 entries" in capsys.readouterr().err

    def test_reprocess_all(self, tmp_path, capsys):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\x00" * 50)

        db = ProgressDB(db_path=db_path)
        r = ImageResult(file_path=str(img), file_name="photo.jpg", tags=["tree"])
        db.mark_done(img, r)
        db.close()

        result = main(["reprocess", "--db", str(db_path), "--yes"])
        assert result == 0
        assert "Reset 1 entries" in capsys.readouterr().err

    def test_reprocess_all_without_yes_refuses(self, tmp_path, capsys):
        """The whole-table reset must not run without explicit --yes."""
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\x00" * 50)
        db = ProgressDB(db_path=db_path)
        db.mark_done(img, ImageResult(file_path=str(img), file_name="photo.jpg", tags=["t"]))
        db.close()

        result = main(["reprocess", "--db", str(db_path)])
        assert result == 1
        assert "Refusing to reset" in capsys.readouterr().err
        # Nothing was deleted.
        db2 = ProgressDB(db_path=db_path)
        assert db2.get_stats()["total"] == 1
        db2.close()

    def test_reprocess_by_status(self, tmp_path, capsys):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img_ok = tmp_path / "ok.jpg"
        img_ok.write_bytes(b"\x00" * 50)
        img_err = tmp_path / "err.jpg"
        img_err.write_bytes(b"\x00" * 50)

        db = ProgressDB(db_path=db_path)
        ok_result = ImageResult(file_path=str(img_ok), file_name="ok.jpg", tags=["a"])
        db.mark_done(img_ok, ok_result)
        err_result = ImageResult(
            file_path=str(img_err),
            file_name="err.jpg",
            processing_status="error",
            error_message="fail",
        )
        db.mark_done(img_err, err_result)
        db.close()

        result = main(["reprocess", "--db", str(db_path), "--status", "error"])
        assert result == 0
        assert "Reset 1 entries" in capsys.readouterr().err

        # ok entry should still be in DB
        db2 = ProgressDB(db_path=db_path)
        stats = db2.get_stats()
        db2.close()
        assert stats["ok"] == 1
        assert stats["error"] == 0


class TestCleanupSubcommand:
    def test_cleanup_empty_db_prints_no_candidates(self, tmp_path, capsys):
        db_path = str(tmp_path / "test.db")
        ProgressDB(db_path).close()  # read-only commands need an existing --db
        result = main(["cleanup", "--db", db_path])
        assert result == 0
        assert "No cleanup candidates found." in capsys.readouterr().err

    def test_cleanup_subcommand_parses(self):
        args = build_parser().parse_args(["cleanup"])
        assert args.subcommand == "cleanup"
        assert args.include_review is False

    def test_cleanup_include_review_flag(self):
        args = build_parser().parse_args(["cleanup", "--include-review"])
        assert args.include_review is True

    def test_cleanup_db_flag(self):
        args = build_parser().parse_args(["cleanup", "--db", "/tmp/my.db"])
        assert args.db == "/tmp/my.db"

    def test_cleanup_shows_delete_candidates(self, tmp_path, capsys):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\x00" * 10)

        db = ProgressDB(db_path=db_path)
        db.mark_done(
            img,
            ImageResult(
                file_path=str(img),
                file_name="photo.jpg",
                cleanup_class="delete",
                tags=["blur", "duplicate"],
            ),
        )
        db.close()

        result = main(["cleanup", "--db", str(db_path)])
        assert result == 0
        out = capsys.readouterr().out
        assert "Cleanup candidates" in out
        assert "[delete]" in out
        assert "photo.jpg" in out

    def test_cleanup_shows_location_when_city_and_country_set(self, tmp_path, capsys):
        # The city/country/date columns are formatted in cmd_cleanup. Drive
        # it with a stub ProgressDB whose get_cleanup_candidates returns a
        # row carrying both a city and a country so the "<city>, <country>"
        # join and the date-column branches both render.
        import json

        from pyimgtag.commands import db as db_cmd

        candidate = {
            "file_path": "/photos/x.jpg",
            "file_name": "x.jpg",
            "tags": json.dumps(["blur", "duplicate"]),
            "scene_summary": "blurry",
            "image_date": "2026-04-01T12:00:00",
            "cleanup_class": "delete",
            "nearest_city": "Kyiv",
            "nearest_country": "UA",
        }
        stub_db = MagicMock()
        stub_db.__enter__.return_value = stub_db
        stub_db.__exit__.return_value = False
        stub_db.get_cleanup_candidates.return_value = [candidate]

        ns = argparse.Namespace(db=str(tmp_path / "x.db"), include_review=False)
        with patch.object(db_cmd, "ProgressDB", return_value=stub_db):
            result = db_cmd.cmd_cleanup(ns)
        assert result == 0
        out = capsys.readouterr().out
        # "<city>, <country>" line plus the date column must render.
        assert "Kyiv, UA" in out
        assert "2026-04-01" in out
        assert "tags: blur, duplicate" in out

    def test_cleanup_without_include_review_omits_review(self, tmp_path, capsys):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img_rev = tmp_path / "review.jpg"
        img_rev.write_bytes(b"\x00" * 10)
        img_del = tmp_path / "delete.jpg"
        img_del.write_bytes(b"\x00" * 10)

        db = ProgressDB(db_path=db_path)
        db.mark_done(
            img_rev,
            ImageResult(
                file_path=str(img_rev),
                file_name="review.jpg",
                cleanup_class="review",
                tags=[],
            ),
        )
        db.mark_done(
            img_del,
            ImageResult(
                file_path=str(img_del),
                file_name="delete.jpg",
                cleanup_class="delete",
                tags=[],
            ),
        )
        db.close()

        result = main(["cleanup", "--db", str(db_path)])
        assert result == 0
        out = capsys.readouterr().out
        assert "[delete]" in out
        assert "[review]" not in out

    def test_cleanup_with_include_review_shows_both(self, tmp_path, capsys):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db_path = tmp_path / "test.db"
        img_rev = tmp_path / "review.jpg"
        img_rev.write_bytes(b"\x00" * 10)
        img_del = tmp_path / "delete.jpg"
        img_del.write_bytes(b"\x00" * 10)

        db = ProgressDB(db_path=db_path)
        db.mark_done(
            img_rev,
            ImageResult(
                file_path=str(img_rev),
                file_name="review.jpg",
                cleanup_class="review",
                tags=[],
            ),
        )
        db.mark_done(
            img_del,
            ImageResult(
                file_path=str(img_del),
                file_name="delete.jpg",
                cleanup_class="delete",
                tags=[],
            ),
        )
        db.close()

        result = main(["cleanup", "--db", str(db_path), "--include-review"])
        assert result == 0
        out = capsys.readouterr().out
        assert "[delete]" in out
        assert "[review]" in out
        assert "delete + review" in out


class TestFacesBuildParser:
    def test_faces_subcommand_parses(self):
        args = build_parser().parse_args(["faces", "scan", "--input-dir", "/tmp/photos"])
        assert args.subcommand == "faces"
        assert args.faces_action == "scan"
        assert args.input_dir == "/tmp/photos"

    def test_faces_scan_defaults(self):
        args = build_parser().parse_args(["faces", "scan", "--input-dir", "/tmp"])
        # The quality preset (default 'balanced') supplies model/max-dim/etc.;
        # the granular flags default to None so they only override when given.
        assert args.quality == "balanced"
        assert args.max_dim is None
        assert args.detection_model is None
        assert args.upsample is None
        assert args.num_jitters is None
        assert args.min_face_size == 0
        assert args.extensions == "jpg,jpeg,heic,png"
        assert args.limit is None
        assert args.db is None

    def test_faces_scan_custom_model(self):
        args = build_parser().parse_args(
            ["faces", "scan", "--input-dir", "/tmp", "--detection-model", "cnn"]
        )
        assert args.detection_model == "cnn"

    def test_faces_scan_photos_library(self):
        args = build_parser().parse_args(
            ["faces", "scan", "--photos-library", "/tmp/lib.photoslibrary"]
        )
        assert args.photos_library == "/tmp/lib.photoslibrary"

    def test_faces_scan_mutual_exclusion(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["faces", "scan", "--input-dir", "/a", "--photos-library", "/b"]
            )

    def test_faces_scan_requires_source(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["faces", "scan"])

    def test_faces_scan_limit(self):
        args = build_parser().parse_args(["faces", "scan", "--input-dir", "/tmp", "--limit", "10"])
        assert args.limit == 10

    def test_faces_cluster_defaults(self):
        args = build_parser().parse_args(["faces", "cluster"])
        assert args.faces_action == "cluster"
        assert args.eps == 0.5
        assert args.min_samples == 2

    def test_faces_cluster_custom_params(self):
        args = build_parser().parse_args(["faces", "cluster", "--eps", "0.3", "--min-samples", "5"])
        assert args.eps == 0.3
        assert args.min_samples == 5

    def test_faces_review_parses(self):
        args = build_parser().parse_args(["faces", "review"])
        assert args.faces_action == "review"

    def test_faces_apply_defaults(self):
        args = build_parser().parse_args(["faces", "apply"])
        assert args.faces_action == "apply"
        assert args.write_exif is False
        assert args.sidecar_only is False
        assert args.dry_run is False

    def test_faces_apply_write_exif(self):
        args = build_parser().parse_args(["faces", "apply", "--write-exif"])
        assert args.write_exif is True

    def test_faces_apply_sidecar_only(self):
        args = build_parser().parse_args(["faces", "apply", "--sidecar-only"])
        assert args.sidecar_only is True

    def test_faces_apply_dry_run(self):
        args = build_parser().parse_args(["faces", "apply", "--dry-run"])
        assert args.dry_run is True

    def test_faces_no_action_returns_1(self):
        result = main(["faces"])
        assert result == 1


class TestFacesReviewSubcommand:
    def test_review_empty_db(self, tmp_path, capsys):
        db_path = str(tmp_path / "test.db")
        ProgressDB(db_path).close()  # read-only commands need an existing --db
        result = main(["faces", "review", "--db", db_path])
        assert result == 0
        assert "No faces detected yet" in capsys.readouterr().err

    def test_review_with_persons(self, tmp_path, capsys):
        from pyimgtag.models import FaceDetection
        from pyimgtag.progress_db import ProgressDB

        db = ProgressDB(db_path=tmp_path / "test.db")
        det = FaceDetection(image_path="/img/a.jpg")
        f1 = db.insert_face("/img/a.jpg", det)
        f2 = db.insert_face("/img/b.jpg", det)
        pid = db.create_person(label="Alice", confirmed=True)
        db.set_person_id(f1, pid)
        db.set_person_id(f2, pid)
        # One unassigned face
        db.insert_face("/img/c.jpg", det)
        db.close()

        result = main(["faces", "review", "--db", str(tmp_path / "test.db")])
        assert result == 0
        err = capsys.readouterr().err
        assert "3 total" in err
        assert "2 assigned" in err
        assert "1 unassigned" in err
        assert "Alice" in err
        assert "[confirmed]" in err


class TestFacesClusterSubcommand:
    def test_cluster_empty_db(self, tmp_path, capsys):
        pytest.importorskip("sklearn", reason="scikit-learn not installed")
        db_path = str(tmp_path / "test.db")
        ProgressDB(db_path=db_path).close()
        result = main(["faces", "cluster", "--db", db_path])
        assert result == 0
        assert "No clusters formed" in capsys.readouterr().err


class TestFacesApplySubcommand:
    def test_apply_no_persons(self, tmp_path, capsys):
        from pyimgtag.progress_db import ProgressDB

        db_path = str(tmp_path / "test.db")
        ProgressDB(db_path=db_path).close()
        result = main(["faces", "apply", "--db", db_path])
        assert result == 0
        assert "No persons found" in capsys.readouterr().err

    def test_apply_dry_run_shows_keywords(self, tmp_path, capsys):
        import numpy as np

        from pyimgtag.models import FaceDetection
        from pyimgtag.progress_db import ProgressDB

        db = ProgressDB(db_path=tmp_path / "test.db")
        det = FaceDetection(image_path="/img/a.jpg")
        f1 = db.insert_face("/img/a.jpg", det, embedding=np.ones(128))
        pid = db.create_person(label="Bob")
        db.set_person_id(f1, pid)
        db.close()

        result = main(["faces", "apply", "--db", str(tmp_path / "test.db"), "--dry-run"])
        assert result == 0
        err = capsys.readouterr().err
        assert "[dry-run]" in err
        assert "person:Bob" in err

    def test_apply_without_write_flag_lists_only(self, tmp_path, capsys):
        import numpy as np

        from pyimgtag.models import FaceDetection
        from pyimgtag.progress_db import ProgressDB

        db = ProgressDB(db_path=tmp_path / "test.db")
        det = FaceDetection(image_path="/img/a.jpg")
        f1 = db.insert_face("/img/a.jpg", det, embedding=np.ones(128))
        pid = db.create_person(label="Charlie")
        db.set_person_id(f1, pid)
        db.close()

        result = main(["faces", "apply", "--db", str(tmp_path / "test.db")])
        assert result == 0
        err = capsys.readouterr().err
        assert "person:Charlie" in err
        assert "Use --write-exif or --sidecar-only" in err


class TestQueryParserArgs:
    def test_query_parses(self):
        args = build_parser().parse_args(["query"])
        assert args.subcommand == "query"

    def test_query_tag_flag(self):
        args = build_parser().parse_args(["query", "--tag", "cat"])
        assert args.tag == "cat"

    def test_query_has_text_flag(self):
        args = build_parser().parse_args(["query", "--has-text"])
        assert args.has_text is True

    def test_query_no_text_flag(self):
        args = build_parser().parse_args(["query", "--no-text"])
        assert args.no_text is True

    def test_query_has_text_and_no_text_mutually_exclusive(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["query", "--has-text", "--no-text"])

    def test_query_cleanup_flag(self):
        args = build_parser().parse_args(["query", "--cleanup", "delete"])
        assert args.cleanup == "delete"

    def test_query_city_flag(self):
        args = build_parser().parse_args(["query", "--city", "Berlin"])
        assert args.city == "Berlin"

    def test_query_country_flag(self):
        args = build_parser().parse_args(["query", "--country", "DE"])
        assert args.country == "DE"

    def test_query_format_default(self):
        args = build_parser().parse_args(["query"])
        assert args.format == "table"

    def test_query_format_json(self):
        args = build_parser().parse_args(["query", "--format", "json"])
        assert args.format == "json"

    def test_query_format_paths(self):
        args = build_parser().parse_args(["query", "--format", "paths"])
        assert args.format == "paths"

    def test_query_limit_flag(self):
        args = build_parser().parse_args(["query", "--limit", "20"])
        assert args.limit == 20

    def test_query_db_flag(self):
        args = build_parser().parse_args(["query", "--db", "/tmp/x.db"])
        assert args.db == "/tmp/x.db"

    def test_query_status_flag(self):
        args = build_parser().parse_args(["query", "--status", "error"])
        assert args.status == "error"


class TestJudgeParser:
    def test_judge_subcommand_exists(self):
        from pyimgtag.main import build_parser

        p = build_parser()
        args = p.parse_args(["judge", "--input-dir", "/tmp"])
        assert args.subcommand == "judge"

    def test_judge_default_sort_by_score(self):
        from pyimgtag.main import build_parser

        p = build_parser()
        args = p.parse_args(["judge", "--input-dir", "/tmp"])
        assert args.sort_by == "score"

    def test_judge_min_score_flag(self):
        from pyimgtag.main import build_parser

        p = build_parser()
        args = p.parse_args(["judge", "--input-dir", "/tmp", "--min-score", "3.5"])
        assert args.min_score == 3.5

    def test_judge_output_json_flag(self):
        from pyimgtag.main import build_parser

        p = build_parser()
        args = p.parse_args(["judge", "--input-dir", "/tmp", "--output-json", "out.json"])
        assert args.output_json == "out.json"

    def test_judge_limit_flag(self):
        from pyimgtag.main import build_parser

        p = build_parser()
        args = p.parse_args(["judge", "--input-dir", "/tmp", "--limit", "50"])
        assert args.limit == 50


class TestTagsParserArgs:
    def test_tags_list_parses(self):
        args = build_parser().parse_args(["tags", "list"])
        assert args.subcommand == "tags"
        assert args.tags_action == "list"

    def test_tags_rename_parses(self):
        args = build_parser().parse_args(["tags", "rename", "cat", "feline"])
        assert args.tags_action == "rename"
        assert args.old_tag == "cat"
        assert args.new_tag == "feline"

    def test_tags_rename_dry_run(self):
        args = build_parser().parse_args(["tags", "rename", "cat", "feline", "--dry-run"])
        assert args.dry_run is True

    def test_tags_delete_parses(self):
        args = build_parser().parse_args(["tags", "delete", "cat"])
        assert args.tags_action == "delete"
        assert args.tag == "cat"

    def test_tags_delete_dry_run(self):
        args = build_parser().parse_args(["tags", "delete", "cat", "--dry-run"])
        assert args.dry_run is True

    def test_tags_merge_parses(self):
        args = build_parser().parse_args(["tags", "merge", "cat", "animal"])
        assert args.tags_action == "merge"
        assert args.source_tag == "cat"
        assert args.target_tag == "animal"

    def test_tags_merge_dry_run(self):
        args = build_parser().parse_args(["tags", "merge", "cat", "animal", "--dry-run"])
        assert args.dry_run is True

    def test_tags_db_flag(self):
        args = build_parser().parse_args(["tags", "list", "--db", "/tmp/x.db"])
        assert args.db == "/tmp/x.db"


class TestQuerySubcommand:
    def _make_db(self, tmp_path):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db = ProgressDB(db_path=tmp_path / "test.db")
        for name, tags, city, country, cleanup in [
            ("a.jpg", ["cat", "indoor"], "Kyiv", "UA", None),
            ("b.jpg", ["dog", "outdoor"], "Berlin", "DE", "delete"),
        ]:
            img = tmp_path / name
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name=name,
                    tags=tags,
                    nearest_city=city,
                    nearest_country=country,
                    cleanup_class=cleanup,
                ),
            )
        db.close()
        return str(tmp_path / "test.db")

    def test_query_empty_db_exits_zero(self, tmp_path, capsys):
        db_path = str(tmp_path / "empty.db")
        ProgressDB(db_path).close()  # read-only commands need an existing --db
        result = main(["query", "--db", db_path])
        assert result == 0

    def test_query_table_format(self, tmp_path, capsys):
        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path])
        assert result == 0
        captured = capsys.readouterr()
        assert "PATH" in captured.out
        assert "2 image(s) found" in captured.err

    def test_query_paths_format(self, tmp_path, capsys):
        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path, "--format", "paths"])
        assert result == 0
        out = capsys.readouterr().out
        lines = [ln for ln in out.strip().splitlines() if ln]
        assert len(lines) == 2

    def test_query_json_format(self, tmp_path, capsys):
        import json

        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path, "--format", "json"])
        assert result == 0
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 2

    def test_query_filter_by_tag(self, tmp_path, capsys):
        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path, "--tag", "cat"])
        assert result == 0
        assert "1 image(s) found" in capsys.readouterr().err

    def test_query_filter_by_cleanup(self, tmp_path, capsys):
        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path, "--cleanup", "delete"])
        assert result == 0
        assert "1 image(s) found" in capsys.readouterr().err

    def test_query_has_text_flag_runs(self, tmp_path):
        # Exercises the ``has_text = True`` branch in cmd_query.
        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path, "--has-text"])
        assert result == 0

    def test_query_no_text_flag_runs(self, tmp_path, capsys):
        # Exercises the ``has_text = False`` branch in cmd_query; both
        # seeded rows have no text so they should all match.
        db_path = self._make_db(tmp_path)
        result = main(["query", "--db", db_path, "--no-text"])
        assert result == 0
        assert "2 image(s) found" in capsys.readouterr().err


class TestTagsSubcommand:
    def _make_db(self, tmp_path):
        from pyimgtag.models import ImageResult
        from pyimgtag.progress_db import ProgressDB

        db = ProgressDB(db_path=tmp_path / "test.db")
        for name, tags in [("a.jpg", ["cat", "indoor"]), ("b.jpg", ["cat", "outdoor"])]:
            img = tmp_path / name
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
            db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))
        db.close()
        return str(tmp_path / "test.db")

    def test_tags_list_exits_zero(self, tmp_path, capsys):
        db_path = self._make_db(tmp_path)
        result = main(["tags", "list", "--db", db_path])
        assert result == 0
        out = capsys.readouterr().out
        assert "cat" in out
        assert "2" in out

    def test_tags_list_empty_db(self, tmp_path, capsys):
        db_path = str(tmp_path / "empty.db")
        ProgressDB(db_path).close()  # read-only commands need an existing --db
        result = main(["tags", "list", "--db", db_path])
        assert result == 0
        assert "No tags" in capsys.readouterr().err

    def test_tags_rename_updates_db(self, tmp_path, capsys):
        db_path = self._make_db(tmp_path)
        result = main(["tags", "rename", "cat", "feline", "--db", db_path])
        assert result == 0
        assert "2 image(s)" in capsys.readouterr().err

    def test_tags_rename_dry_run_does_not_modify(self, tmp_path, capsys):
        from pyimgtag.progress_db import ProgressDB

        db_path = self._make_db(tmp_path)
        main(["tags", "rename", "cat", "feline", "--dry-run", "--db", db_path])
        assert "[dry-run]" in capsys.readouterr().err
        # DB should be unchanged
        db = ProgressDB(db_path=db_path)
        counts = dict(db.get_tag_counts())
        db.close()
        assert "cat" in counts

    def test_tags_delete_removes_tag(self, tmp_path, capsys):
        from pyimgtag.progress_db import ProgressDB

        db_path = self._make_db(tmp_path)
        result = main(["tags", "delete", "cat", "--db", db_path])
        assert result == 0
        db = ProgressDB(db_path=db_path)
        counts = dict(db.get_tag_counts())
        db.close()
        assert "cat" not in counts

    def test_tags_delete_dry_run_does_not_modify(self, tmp_path, capsys):
        from pyimgtag.progress_db import ProgressDB

        db_path = self._make_db(tmp_path)
        main(["tags", "delete", "cat", "--dry-run", "--db", db_path])
        assert "[dry-run]" in capsys.readouterr().err
        db = ProgressDB(db_path=db_path)
        counts = dict(db.get_tag_counts())
        db.close()
        assert "cat" in counts

    def test_tags_merge_updates_db(self, tmp_path, capsys):
        from pyimgtag.progress_db import ProgressDB

        db_path = self._make_db(tmp_path)
        result = main(["tags", "merge", "cat", "animal", "--db", db_path])
        assert result == 0
        db = ProgressDB(db_path=db_path)
        counts = dict(db.get_tag_counts())
        db.close()
        assert "cat" not in counts
        assert counts.get("animal", 0) == 2

    def test_tags_no_action_returns_error(self, tmp_path):
        result = main(["tags"])
        assert result == 1

    def test_tags_unknown_action_returns_error(self, tmp_path, capsys):
        # The parser never emits an unknown ``tags_action``, so drive
        # cmd_tags directly to cover the defensive fallthrough branch.
        from pyimgtag.commands.tags import cmd_tags

        ns = argparse.Namespace(tags_action="frobnicate", db=str(tmp_path / "x.db"))
        result = cmd_tags(ns)
        assert result == 1
        assert "Unknown tags action: frobnicate" in capsys.readouterr().err

    def test_tags_merge_dry_run_does_not_modify(self, tmp_path, capsys):
        from pyimgtag.progress_db import ProgressDB

        db_path = self._make_db(tmp_path)
        main(["tags", "merge", "cat", "animal", "--dry-run", "--db", db_path])
        assert "[dry-run]" in capsys.readouterr().err
        db = ProgressDB(db_path=db_path)
        counts = dict(db.get_tag_counts())
        db.close()
        assert "cat" in counts


class TestWriteBackMode:
    def test_run_write_back_mode_default_overwrite(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.write_back_mode == "overwrite"

    def test_run_write_back_mode_append(self):
        args = build_parser().parse_args(
            ["run", "--input-dir", "/tmp", "--write-back-mode", "append"]
        )
        assert args.write_back_mode == "append"

    def test_run_write_back_mode_overwrite_explicit(self):
        args = build_parser().parse_args(
            ["run", "--input-dir", "/tmp", "--write-back-mode", "overwrite"]
        )
        assert args.write_back_mode == "overwrite"

    def test_run_write_back_mode_invalid(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["run", "--input-dir", "/tmp", "--write-back-mode", "invalid"]
            )

    def test_judge_write_back_mode_default_overwrite(self):
        args = build_parser().parse_args(["judge", "--input-dir", "/tmp"])
        assert args.write_back_mode == "overwrite"

    def test_judge_write_back_mode_append(self):
        args = build_parser().parse_args(
            ["judge", "--input-dir", "/tmp", "--write-back-mode", "append"]
        )
        assert args.write_back_mode == "append"

    def test_judge_write_back_flag(self):
        args = build_parser().parse_args(["judge", "--input-dir", "/tmp", "--write-back"])
        assert args.write_back is True

    def test_judge_write_back_default_false(self):
        args = build_parser().parse_args(["judge", "--input-dir", "/tmp"])
        assert args.write_back is False

    def test_judge_db_arg_passed_to_progress_db(self, tmp_path):
        import importlib
        import pkgutil

        commands_pkg = importlib.import_module("pyimgtag.commands")

        # main() imports the command modules lazily, and each binds
        # ``ProgressDB`` at import time. Import them before patching, or a
        # worker whose first main() call is this test keeps the mock in every
        # command module for the rest of the session.
        for mod in pkgutil.iter_modules(commands_pkg.__path__):
            importlib.import_module(f"pyimgtag.commands.{mod.name}")
        db_path = str(tmp_path / "judge.db")
        with (
            patch("pyimgtag.progress_db.ProgressDB") as MockDB,
            patch("pyimgtag.commands.judge.cmd_judge", return_value=0) as mock_judge,
        ):
            result = main(["judge", "--db", db_path, "--input-dir", "/tmp"])
        assert result == 0
        MockDB.assert_called_once_with(db_path=db_path)
        passed_db = mock_judge.call_args[0][1]
        assert passed_db is MockDB.return_value


# ---------------------------------------------------------------------------
# Minimal JPEG bytes for creating real temp files in tests
# ---------------------------------------------------------------------------
_JPEG_HEADER = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"


def _make_args(**overrides) -> argparse.Namespace:
    """Return a minimal Namespace suitable for passing to _process_one."""
    defaults = dict(
        resume_from_db=False,
        no_cache=False,
        date=None,
        date_from=None,
        date_to=None,
        skip_no_gps=False,
        skip_if_tagged=False,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


class TestResumeFromDB:
    def test_resume_from_db_flag_in_parser(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--resume-from-db"])
        assert args.resume_from_db is True

    def test_resume_threaded_flag_in_parser(self):
        args = build_parser().parse_args(
            ["run", "--input-dir", "/tmp", "--resume-from-db", "--resume-threaded"]
        )
        assert args.resume_threaded is True

    def test_resume_flags_absent_by_default(self):
        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.resume_from_db is False
        assert args.resume_threaded is False

    def test_process_one_uses_db_when_resume_flag_set(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(_JPEG_HEADER)

        with ProgressDB(db_path=tmp_path / "progress.db") as db:
            stored = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["beach", "sunset"],
                scene_summary="Golden hour",
                processing_status="ok",
            )
            db.mark_done(img, stored)

            mock_ollama = MagicMock()
            mock_geocoder = MagicMock()
            mock_geocoder.resolve.return_value = MagicMock(error=True)
            stats = {
                "skipped_cached": 0,
                "skipped_no_local": 0,
                "skipped_date": 0,
                "skipped_no_gps": 0,
                "model_failures": 0,
                "geocode_failures": 0,
                "resumed_from_db": 0,
                "processed": 0,
            }

            args = _make_args(resume_from_db=True)
            result = _process_one(img, "directory", args, mock_ollama, mock_geocoder, stats, db)

            assert result is not None
            assert result.tags == ["beach", "sunset"]
            assert stats["resumed_from_db"] == 1
            mock_ollama.tag_image.assert_not_called()

    def test_process_one_calls_ollama_when_resume_flag_not_set(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(_JPEG_HEADER)

        with ProgressDB(db_path=tmp_path / "progress.db") as db:
            stored = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["beach"],
                processing_status="ok",
            )
            db.mark_done(img, stored)

            mock_ollama = MagicMock()
            mock_ollama.tag_image.return_value = MagicMock(
                tags=["mountain"],
                summary="New result",
                error=None,
                scene_category=None,
                emotional_tone=None,
                cleanup_class=None,
                has_text=False,
                text_summary=None,
                event_hint=None,
                significance=None,
            )
            mock_geocoder = MagicMock()
            mock_geocoder.resolve.return_value = MagicMock(error=True)
            stats = {
                "skipped_cached": 0,
                "skipped_no_local": 0,
                "skipped_date": 0,
                "skipped_no_gps": 0,
                "model_failures": 0,
                "geocode_failures": 0,
                "resumed_from_db": 0,
                "processed": 0,
            }

            # Without resume flag — file is already in DB so is_processed=True → skip
            args = _make_args(resume_from_db=False)
            result = _process_one(img, "directory", args, mock_ollama, mock_geocoder, stats, db)

            assert result is None
            assert stats["skipped_cached"] == 1
            mock_ollama.tag_image.assert_not_called()

    def test_process_one_skips_file_with_no_db_entry(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(_JPEG_HEADER)

        with ProgressDB(db_path=tmp_path / "progress.db") as db:
            mock_ollama = MagicMock()
            mock_ollama.tag_image.return_value = MagicMock(
                tags=["sky"],
                summary="Blue sky",
                error=None,
                scene_category=None,
                emotional_tone=None,
                cleanup_class=None,
                has_text=False,
                text_summary=None,
                event_hint=None,
                significance=None,
            )
            mock_geocoder = MagicMock()
            mock_geocoder.resolve.return_value = MagicMock(error=True)
            stats = {
                "skipped_cached": 0,
                "skipped_no_local": 0,
                "skipped_date": 0,
                "skipped_no_gps": 0,
                "model_failures": 0,
                "geocode_failures": 0,
                "resumed_from_db": 0,
                "processed": 0,
            }

            args = _make_args(resume_from_db=True)
            result = _process_one(img, "directory", args, mock_ollama, mock_geocoder, stats, db)

            # File not in DB → goes through Ollama
            assert result is not None
            mock_ollama.tag_image.assert_called_once()
            assert stats["resumed_from_db"] == 0

    def test_process_one_skips_stale_file_even_with_resume(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(_JPEG_HEADER)

        with ProgressDB(db_path=tmp_path / "progress.db") as db:
            stored = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["forest"],
                processing_status="ok",
            )
            db.mark_done(img, stored)

            # Modify the file so it's no longer fresh
            img.write_bytes(_JPEG_HEADER + b"extra")

            mock_ollama = MagicMock()
            mock_ollama.tag_image.return_value = MagicMock(
                tags=["forest"],
                summary="Updated",
                error=None,
                scene_category=None,
                emotional_tone=None,
                cleanup_class=None,
                has_text=False,
                text_summary=None,
                event_hint=None,
                significance=None,
            )
            mock_geocoder = MagicMock()
            mock_geocoder.resolve.return_value = MagicMock(error=True)
            stats = {
                "skipped_cached": 0,
                "skipped_no_local": 0,
                "skipped_date": 0,
                "skipped_no_gps": 0,
                "model_failures": 0,
                "geocode_failures": 0,
                "resumed_from_db": 0,
                "processed": 0,
            }

            args = _make_args(resume_from_db=True)
            result = _process_one(img, "directory", args, mock_ollama, mock_geocoder, stats, db)

            # Stale file → Ollama called, not resumed from DB
            assert result is not None
            mock_ollama.tag_image.assert_called_once()
            assert stats["resumed_from_db"] == 0


class TestRunWebFlags:
    def test_defaults_allow_web(self, monkeypatch):
        monkeypatch.delenv("PYIMGTAG_NO_WEB", raising=False)
        from pyimgtag.main import build_parser
        from pyimgtag.webapp.config import web_enabled

        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert args.no_web is False
        assert args.web is False
        assert args.web_host == "127.0.0.1"
        assert args.web_port == 8770
        assert args.no_browser is False
        assert web_enabled(args) is True

    def test_no_web_flag_disables(self, monkeypatch):
        monkeypatch.delenv("PYIMGTAG_NO_WEB", raising=False)
        from pyimgtag.main import build_parser
        from pyimgtag.webapp.config import web_enabled

        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--no-web"])
        assert web_enabled(args) is False

    def test_env_var_disables(self, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_WEB", "1")
        from pyimgtag.main import build_parser
        from pyimgtag.webapp.config import web_enabled

        args = build_parser().parse_args(["run", "--input-dir", "/tmp"])
        assert web_enabled(args) is False

    def test_web_flag_overrides_env_var(self, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_WEB", "1")
        from pyimgtag.main import build_parser
        from pyimgtag.webapp.config import web_enabled

        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--web"])
        assert web_enabled(args) is True

    def test_no_web_beats_web(self, monkeypatch):
        monkeypatch.delenv("PYIMGTAG_NO_WEB", raising=False)
        from pyimgtag.main import build_parser
        from pyimgtag.webapp.config import web_enabled

        args = build_parser().parse_args(["run", "--input-dir", "/tmp", "--web", "--no-web"])
        assert web_enabled(args) is False


class TestJudgeWebFlags:
    def test_judge_has_web_flags(self):
        from pyimgtag.main import build_parser

        args = build_parser().parse_args(["judge", "--input-dir", "/tmp"])
        assert args.no_web is False
        assert args.web is False
        assert args.web_host == "127.0.0.1"
        assert args.web_port == 8770
        assert args.no_browser is False

    def test_judge_no_web_flag(self):
        from pyimgtag.main import build_parser

        args = build_parser().parse_args(["judge", "--input-dir", "/tmp", "--no-web"])
        assert args.no_web is True


class TestFacesScanWebFlags:
    def test_faces_scan_has_web_flags(self):
        from pyimgtag.main import build_parser

        args = build_parser().parse_args(["faces", "scan", "--input-dir", "/tmp"])
        assert args.no_web is False
        assert args.web is False
        assert args.web_host == "127.0.0.1"
        assert args.web_port == 8770
        assert args.no_browser is False

    def test_faces_scan_no_web_flag(self):
        from pyimgtag.main import build_parser

        args = build_parser().parse_args(["faces", "scan", "--input-dir", "/tmp", "--no-web"])
        assert args.no_web is True


class TestSubcommandHelp:
    """Every top-level subcommand exposes a documented ``-h`` page: an overview
    description plus a worked-example block, not just the bare flag list."""

    _SUBCOMMANDS = [
        "run",
        "status",
        "reprocess",
        "preflight",
        "cleanup",
        "cleanup-drift",
        "review",
        "faces",
        "query",
        "judge",
        "tags",
    ]

    @pytest.mark.parametrize("sub", _SUBCOMMANDS)
    def test_subcommand_help_has_examples(self, sub, capsys):
        parser = build_parser()
        with pytest.raises(SystemExit) as exc:
            parser.parse_args([sub, "-h"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        # Each subcommand's -h must show a runnable example block...
        assert "Examples:" in out, f"`{sub} -h` is missing an Examples block"
        # ...with at least one concrete invocation of that subcommand.
        assert f"pyimgtag {sub}" in out, f"`{sub} -h` has no `pyimgtag {sub} ...` example"

    @pytest.mark.parametrize("sub", _SUBCOMMANDS)
    def test_subcommand_help_has_description(self, sub):
        # The description (distinct from the one-line summary) is wired up via
        # _SUBCOMMAND_HELP and rendered at the top of `<sub> -h`.
        from pyimgtag.main import _SUBCOMMAND_HELP

        summary, description, epilog = _SUBCOMMAND_HELP[sub]
        assert description and description != summary
        assert epilog.strip().startswith("Examples:")

    def test_top_level_summaries_preserved(self, capsys):
        # Adding per-subcommand descriptions must not drop the one-line
        # summaries from the top-level `pyimgtag -h` listing.
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["-h"])
        out = capsys.readouterr().out
        assert "Tag images (default workhorse)" in out
        assert "Manage tags across the image database" in out


# --- a database from a newer pyimgtag is refused with a message (#394) -------


def _too_new_db(tmp_path):
    import sqlite3

    db_path = tmp_path / "progress.db"
    ProgressDB(db_path).close()
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    return db_path


@pytest.mark.parametrize(
    "argv",
    [
        ["status"],
        ["tags", "list"],
        ["judge", "--input-dir", "."],
    ],
)
def test_cli_reports_a_too_new_database(tmp_path, capsys, monkeypatch, argv):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    db_path = _too_new_db(tmp_path)

    rc = main([*argv, "--db", str(db_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert err.startswith("Error: database ")
    assert "schema v99" in err and "Upgrade pyimgtag" in err


def test_cli_reports_a_failed_migration_backup(tmp_path, capsys, monkeypatch):
    import sqlite3

    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    monkeypatch.delenv("PYIMGTAG_NO_MIGRATION_BACKUP", raising=False)
    db_path = tmp_path / "progress.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE processed_images (file_path TEXT PRIMARY KEY, status TEXT)")
    conn.execute("INSERT INTO processed_images (file_path) VALUES ('/p/a.jpg')")  # to back up
    conn.execute("PRAGMA user_version = 15")
    conn.commit()
    conn.close()

    with patch("pyimgtag.db.progress_db.tempfile.mkstemp", side_effect=OSError("disk full")):
        rc = main(["status", "--db", str(db_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert err.startswith("Error: could not back up ")
    assert "PYIMGTAG_NO_MIGRATION_BACKUP=1" in err


# --- read-only commands refuse a missing, explicitly named --db (#395) -------

_READ_ONLY_COMMANDS = [
    pytest.param(["status"], id="status"),
    pytest.param(["cleanup"], id="cleanup"),
    pytest.param(["query"], id="query"),
    pytest.param(["tags", "list"], id="tags-list"),
    pytest.param(["insights"], id="insights"),
    pytest.param(["export", "--format", "json", "-o", "{tmp}/out.json"], id="export"),
    pytest.param(["events", "list"], id="events-list"),
    pytest.param(["events", "show", "1"], id="events-show"),
    pytest.param(["dedup", "list"], id="dedup-list"),
    pytest.param(["faces", "review"], id="faces-review"),
    pytest.param(["search", "a red car"], id="search"),
]


@pytest.mark.parametrize("argv", _READ_ONLY_COMMANDS)
def test_read_only_commands_refuse_a_missing_database(tmp_path, capsys, monkeypatch, argv):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    missing = tmp_path / "nope" / "x.db"

    argv = [arg.replace("{tmp}", str(tmp_path)) for arg in argv]
    rc = main([*argv, "--db", str(missing)])

    err = capsys.readouterr().err
    assert rc == 1
    assert f"Error: no database at {missing}." in err
    assert not (tmp_path / "out.json").exists()
    assert "Run 'pyimgtag run' first, or check --db." in err
    assert not (tmp_path / "nope").exists()


def test_run_still_creates_a_missing_database(tmp_path, monkeypatch):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    db_path = tmp_path / "new" / "x.db"
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"\xff\xd8\xff\xd9")

    with (
        patch("pyimgtag.commands.run.check_ollama", return_value=(True, "")),
        patch("pyimgtag.commands.run._process_one", return_value=None),
    ):
        rc = main(["run", "--input-dir", str(photos), "--db", str(db_path), "--no-web"])

    assert rc == 0
    assert db_path.is_file()


@pytest.mark.parametrize("argv", [["tags", "rename", "a", "b"], ["dedup", "scan"]])
def test_writers_still_create_a_missing_database(tmp_path, monkeypatch, argv):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    db_path = tmp_path / "new" / "x.db"

    main([*argv, "--db", str(db_path)])

    assert db_path.is_file()


def test_the_default_path_keeps_its_empty_output(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    rc = main(["status"])

    assert rc == 0
    assert "no database at" not in capsys.readouterr().err
    assert (tmp_path / ".cache" / "pyimgtag" / "progress.db").is_file()


def test_events_writers_still_create_a_missing_database(tmp_path, monkeypatch):
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    db_path = tmp_path / "new" / "x.db"

    main(["events", "detect", "--db", str(db_path)])

    assert db_path.is_file()


# --- the CLI honours PYIMGTAG_DB (#405) ----------------------------------------


def _seed_two(db_path):
    from pyimgtag.models import ImageResult as _IR

    with ProgressDB(db_path) as db:
        for name in ("a.jpg", "b.jpg"):
            db.mark_done(
                db_path.parent / name, _IR(file_path=str(db_path.parent / name), file_name=name)
            )


@pytest.fixture
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    return tmp_path / "home" / ".cache" / "pyimgtag" / "progress.db"


def test_env_db_is_used_when_no_flag(tmp_path, monkeypatch, capsys, _home):
    env_db = tmp_path / "env.db"
    _seed_two(env_db)
    monkeypatch.setenv("PYIMGTAG_DB", str(env_db))

    assert main(["status"]) == 0

    assert "Progress: 2 / 2" in capsys.readouterr().out
    assert not _home.exists()


def test_flag_beats_env(tmp_path, monkeypatch, capsys, _home):
    env_db = tmp_path / "env.db"
    flag_db = tmp_path / "flag.db"
    _seed_two(env_db)
    ProgressDB(flag_db).close()
    monkeypatch.setenv("PYIMGTAG_DB", str(env_db))

    assert main(["status", "--db", str(flag_db)]) == 0

    assert "Progress: 0 / 0" in capsys.readouterr().out


def test_empty_env_is_ignored(tmp_path, monkeypatch, capsys, _home):
    monkeypatch.setenv("PYIMGTAG_DB", "")

    assert main(["status"]) == 0

    assert _home.exists()  # the default location, as with the variable unset


def test_a_missing_env_db_is_refused_like_a_missing_flag(tmp_path, monkeypatch, capsys, _home):
    missing = tmp_path / "typo" / "x.db"
    monkeypatch.setenv("PYIMGTAG_DB", str(missing))

    assert main(["status"]) == 1

    assert f"no database at {missing}" in capsys.readouterr().err
    assert not (tmp_path / "typo").exists()


def test_a_write_command_creates_the_env_db(tmp_path, monkeypatch, _home):
    new = tmp_path / "new.db"
    monkeypatch.setenv("PYIMGTAG_DB", str(new))

    assert main(["reprocess", "--status", "error"]) == 0

    assert new.exists()
    assert not _home.exists()


def test_resolve_db_path_precedence(monkeypatch):
    from pyimgtag.db_location import resolve_db_path

    monkeypatch.delenv("PYIMGTAG_DB", raising=False)
    assert resolve_db_path(None) is None
    assert resolve_db_path("/flag.db") == "/flag.db"
    monkeypatch.setenv("PYIMGTAG_DB", "/env.db")
    assert resolve_db_path(None) == "/env.db"
    assert resolve_db_path("/flag.db") == "/flag.db"
    monkeypatch.setenv("PYIMGTAG_DB", "")
    assert resolve_db_path(None) is None
