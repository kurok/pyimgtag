"""Tests for faces command handlers."""

from __future__ import annotations

import argparse
import errno
import sys
import threading
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PIL import Image

from pyimgtag.commands.faces import (
    _handle_faces_apply,
    _handle_faces_capture_names,
    _handle_faces_cluster,
    _handle_faces_import_photos,
    _handle_faces_match_references,
    _handle_faces_recluster,
    _handle_faces_reset,
    _handle_faces_reset_untrusted,
    _handle_faces_review,
    _handle_faces_scan,
    _resolve_face_quality,
    _start_cluster_thread,
    _write_person_keywords,
    cmd_faces,
)
from pyimgtag.db.progress_db import DatabaseNotFoundError
from pyimgtag.models import FaceDetection
from pyimgtag.progress_db import ProgressDB
from pyimgtag.webapp.routes_review import _make_thumbnail


def _make_args(**kwargs) -> argparse.Namespace:
    defaults = dict(
        db=None,
        input_dir=None,
        photos_library=None,
        extensions="jpg,jpeg",
        limit=None,
        max_dim=800,
        detection_model="hog",
        quality="fast",
        upsample=None,
        num_jitters=None,
        min_face_size=0,
        eps=0.5,
        min_samples=2,
        dry_run=False,
        write_exif=False,
        sidecar_only=False,
        faces_action=None,
        yes=False,
        web=False,
        no_web=True,
        web_host="127.0.0.1",
        web_port=8770,
        no_browser=True,
    )
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


class TestCmdFaces:
    def test_no_action_returns_1(self, tmp_path):
        args = _make_args(faces_action=None)
        assert cmd_faces(args) == 1

    def test_no_action_usage_lists_capture_names(self, tmp_path, capsys):
        """The bare-`faces` usage line must list every dispatched action."""
        args = _make_args(faces_action=None)
        assert cmd_faces(args) == 1
        assert "capture-names" in capsys.readouterr().err

    def test_unknown_action_returns_1(self, tmp_path):
        args = _make_args(faces_action="unknown")
        assert cmd_faces(args) == 1


class TestHandleFacesScan:
    def test_import_error_returns_1(self, tmp_path):
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "test.db"))
        with patch("pyimgtag.commands.faces.scan_and_store", None):
            rc = _handle_faces_scan(args)
        assert rc == 1

    def test_missing_face_recognition_extra_returns_1(self, tmp_path, capsys):
        """Regression test for issue #89: friendly error when face_recognition is missing."""
        # Create a test image file so scan_directory finds something
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff")

        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "test.db"))
        with patch("pyimgtag.face.detection._check_face_recognition") as mock_check:
            mock_check.side_effect = ImportError(
                "face_recognition is not installed. "
                "Install the [face] extra: pip install pyimgtag[face]"
            )
            rc = _handle_faces_scan(args)
        assert rc == 1
        captured = capsys.readouterr()
        assert "face_recognition is not installed" in captured.err
        assert "pip install pyimgtag[face]" in captured.err
        # Database should not have been created
        assert not (tmp_path / "test.db").exists()

    def test_extensions_leading_dots_stripped(self, tmp_path):
        """`--extensions .jpg,.PNG` must scan for jpg/png, matching run and judge."""
        captured: dict[str, set[str]] = {}

        def fake_scan(path, extensions):
            captured["extensions"] = extensions
            return []

        args = _make_args(
            input_dir=str(tmp_path), db=str(tmp_path / "test.db"), extensions=".jpg,.PNG"
        )
        with (
            patch("pyimgtag.commands.faces.scan_and_store", MagicMock()),
            patch("pyimgtag.face.detection._check_face_recognition"),
            patch("pyimgtag.commands.faces.scan_directory", side_effect=fake_scan),
        ):
            rc = _handle_faces_scan(args)

        assert rc == 0  # empty scan exits cleanly
        assert captured["extensions"] == {"jpg", "png"}

    @patch("pyimgtag.commands.faces.scan_directory")
    def test_file_not_found_returns_1(self, mock_scan, tmp_path):
        mock_scan.side_effect = FileNotFoundError("not found")
        args = _make_args(input_dir="/no/such/dir", db=str(tmp_path / "test.db"))
        rc = _handle_faces_scan(args)
        assert rc == 1

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_no_files_returns_0(self, mock_scan, mock_check, mock_dash, tmp_path):
        mock_scan.return_value = []
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "test.db"))
        rc = _handle_faces_scan(args)
        assert rc == 0

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_scan_processes_files_with_db(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path
    ):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        mock_store.return_value = 2
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "progress.db"))
        rc = _handle_faces_scan(args)
        assert rc == 0
        mock_check.assert_called_once()
        mock_store.assert_called_once()

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_already_scanned_images_skipped_and_reported(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        """Regression: an image scanned in a prior run is reported as skipped,
        not folded into a misleading 'detected 0 faces' (which read like a
        detection failure)."""
        from pyimgtag.progress_db import ProgressDB

        img = tmp_path / "seen.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        db_path = tmp_path / "progress.db"
        with ProgressDB(db_path=db_path) as db:
            db.mark_face_scanned(str(img))  # a previous run already scanned it

        mock_scan_dir.return_value = [img]
        args = _make_args(input_dir=str(tmp_path), db=str(db_path))
        rc = _handle_faces_scan(args)

        assert rc == 0
        mock_store.assert_not_called()  # not re-detected
        err = capsys.readouterr().err
        assert "already scanned" in err
        assert "reset-untrusted" in err
        assert "Scanned 0 new image(s)" in err

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_not_downloaded_images_skipped_and_reported(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        """An iCloud-only original that isn't present on disk is skipped quietly
        (not detected, not marked scanned, not counted as an error)."""
        missing = tmp_path / "icloud_only.jpg"  # listed but never downloaded
        mock_scan_dir.return_value = [missing]
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "progress.db"))

        rc = _handle_faces_scan(args)

        assert rc == 0
        mock_store.assert_not_called()
        err = capsys.readouterr().err
        assert "not downloaded locally" in err
        assert "error(s) skipped" not in err  # not counted as an error

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_scan_with_limit(self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path):
        imgs = [tmp_path / f"p{i}.jpg" for i in range(3)]
        for f in imgs:
            f.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = imgs
        mock_store.return_value = 0
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "progress.db"), limit=1)
        rc = _handle_faces_scan(args)
        assert rc == 0
        assert mock_store.call_count == 1

    # --- Parallel scan (--jobs > 1): ProcessPoolExecutor is swapped for an
    #     in-process ThreadPoolExecutor so the mocked worker + DB writes run
    #     here; the orchestration (submit/collect/write/skip) is identical. ---
    @staticmethod
    def _one_face(path, **_kw):
        import numpy as np

        from pyimgtag.models import FaceDetection

        det = FaceDetection(image_path=path, bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10)
        return [(det, np.zeros(128, dtype=np.float64))]

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_parallel_scan_detects_and_writes(
        self, mock_scan_dir, mock_check, mock_dash, tmp_path, capsys
    ):
        from concurrent.futures import ThreadPoolExecutor

        from pyimgtag.progress_db import ProgressDB

        imgs = [tmp_path / f"p{i}.jpg" for i in range(5)]
        for f in imgs:
            f.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = imgs
        db_path = tmp_path / "progress.db"
        args = _make_args(input_dir=str(tmp_path), db=str(db_path), jobs=3)

        with (
            patch("pyimgtag.commands.faces.ProcessPoolExecutor", ThreadPoolExecutor),
            patch("pyimgtag.face.embedding.detect_and_encode", side_effect=self._one_face),
        ):
            rc = _handle_faces_scan(args)

        assert rc == 0
        with ProgressDB(db_path=db_path) as db:
            assert db._conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0] == 5
            assert all(db.is_face_scanned(str(f)) for f in imgs)
        assert "[parallel: 3 workers]" in capsys.readouterr().err

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_parallel_scan_skips_existing_and_missing(
        self, mock_scan_dir, mock_check, mock_dash, tmp_path, capsys
    ):
        from concurrent.futures import ThreadPoolExecutor

        from pyimgtag.progress_db import ProgressDB

        present = tmp_path / "present.jpg"
        present.write_bytes(b"\xff\xd8\xff")
        already = tmp_path / "already.jpg"
        already.write_bytes(b"\xff\xd8\xff")
        missing = tmp_path / "icloud.jpg"  # never created on disk
        db_path = tmp_path / "progress.db"
        with ProgressDB(db_path=db_path) as db:
            db.mark_face_scanned(str(already))  # detected in a prior run

        mock_scan_dir.return_value = [present, already, missing]
        args = _make_args(input_dir=str(tmp_path), db=str(db_path), jobs=2)
        with (
            patch("pyimgtag.commands.faces.ProcessPoolExecutor", ThreadPoolExecutor),
            patch(
                "pyimgtag.face.embedding.detect_and_encode", side_effect=self._one_face
            ) as worker,
        ):
            rc = _handle_faces_scan(args)

        assert rc == 0
        # Only the genuinely-new, on-disk image is sent to a worker.
        assert worker.call_count == 1
        err = capsys.readouterr().err
        assert "1 not downloaded locally" in err
        assert "1 image(s) already scanned" in err

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_parallel_scan_worker_error_is_counted_not_fatal(
        self, mock_scan_dir, mock_check, mock_dash, tmp_path, capsys
    ):
        from concurrent.futures import ThreadPoolExecutor

        imgs = [tmp_path / f"p{i}.jpg" for i in range(3)]
        for f in imgs:
            f.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = imgs

        def flaky(path, **_kw):
            if path.endswith("p1.jpg"):
                raise ValueError("bad image")
            return self._one_face(path)

        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "progress.db"), jobs=2)
        with (
            patch("pyimgtag.commands.faces.ProcessPoolExecutor", ThreadPoolExecutor),
            patch("pyimgtag.face.embedding.detect_and_encode", side_effect=flaky),
        ):
            rc = _handle_faces_scan(args)

        assert rc == 0
        err = capsys.readouterr().err
        assert "p1.jpg: skipped" in err
        assert "1 error(s) skipped" in err


class TestHandleFacesCluster:
    def test_import_error_returns_1(self, tmp_path):
        args = _make_args(db=str(tmp_path / "test.db"))
        with patch.dict(sys.modules, {"pyimgtag.face.clustering": None}):
            rc = _handle_faces_cluster(args)
        assert rc == 1

    @patch("pyimgtag.face.clustering.cluster_faces")
    def test_no_clusters_prints_message(self, mock_cluster, tmp_path):
        mock_cluster.return_value = {}
        ProgressDB(db_path=tmp_path / "test.db").close()
        args = _make_args(db=str(tmp_path / "test.db"))
        rc = _handle_faces_cluster(args)
        assert rc == 0
        mock_cluster.assert_called_once()

    @patch("pyimgtag.face.clustering.cluster_faces")
    def test_with_clusters_reports_counts(self, mock_cluster, tmp_path):
        mock_cluster.return_value = {1: [10, 11], 2: [12]}
        ProgressDB(db_path=tmp_path / "test.db").close()
        args = _make_args(db=str(tmp_path / "test.db"))
        rc = _handle_faces_cluster(args)
        assert rc == 0


class TestHandleFacesApply:
    def test_no_persons_returns_0(self, tmp_path):
        db_path = tmp_path / "test.db"
        with ProgressDB(db_path=db_path):
            pass
        args = _make_args(db=str(db_path))
        rc = _handle_faces_apply(args)
        assert rc == 0

    def test_persons_but_no_face_assignments_returns_0(self, tmp_path):
        db_path = tmp_path / "test.db"
        with ProgressDB(db_path=db_path) as db:
            db.create_person(label="Alice")
        args = _make_args(db=str(db_path))
        rc = _handle_faces_apply(args)
        assert rc == 0

    def _setup_person_with_face(self, tmp_path):
        db_path = tmp_path / "test.db"
        with ProgressDB(db_path=db_path) as db:
            det = FaceDetection(image_path="/img/a.jpg")
            face_id = db.insert_face("/img/a.jpg", det)
            person_id = db.create_person(label="Alice")
            db.set_person_id(face_id, person_id)
        return db_path

    def test_write_exif_failure_counted(self, tmp_path):
        db_path = self._setup_person_with_face(tmp_path)
        args = _make_args(db=str(db_path), write_exif=True)
        with patch("pyimgtag.commands.faces._write_person_keywords", return_value="write error"):
            rc = _handle_faces_apply(args)
        assert rc == 1

    def test_dry_run_prints_without_writing(self, tmp_path):
        db_path = self._setup_person_with_face(tmp_path)
        args = _make_args(db=str(db_path), dry_run=True)
        with patch("pyimgtag.commands.faces._write_person_keywords") as mock_write:
            rc = _handle_faces_apply(args)
        assert rc == 0
        mock_write.assert_not_called()


class TestWritePersonKeywords:
    def test_sidecar_only_calls_write_xmp_sidecar(self, tmp_path):
        args = _make_args(sidecar_only=True)
        with patch("pyimgtag.exif_writer.write_xmp_sidecar", return_value=None) as mock_xmp:
            err = _write_person_keywords("/img/photo.jpg", ["person:Alice"], args)
        assert err is None
        # hierarchical=None: the writers take it unconditionally now, and
        # without --hierarchical-keywords there is no tree to write.
        mock_xmp.assert_called_once_with(
            "/img/photo.jpg", keywords=["person:Alice"], merge=True, hierarchical=None
        )

    def test_unsupported_extension_falls_back_to_sidecar(self, tmp_path):
        args = _make_args(write_exif=True, sidecar_only=False)
        with patch("pyimgtag.exif_writer.write_xmp_sidecar", return_value=None) as mock_xmp:
            with patch("pyimgtag.exif_writer.SUPPORTED_DIRECT_WRITE_EXTENSIONS", set()):
                err = _write_person_keywords("/img/photo.heic", ["person:Bob"], args)
        assert err is None
        mock_xmp.assert_called_once()

    def test_supported_extension_calls_write_exif(self, tmp_path):
        args = _make_args(write_exif=True, sidecar_only=False)
        with patch("pyimgtag.exif_writer.SUPPORTED_DIRECT_WRITE_EXTENSIONS", {".jpg"}):
            with patch(
                "pyimgtag.exif_writer.write_exif_description", return_value=None
            ) as mock_exif:
                err = _write_person_keywords("/img/photo.jpg", ["person:Alice"], args)
        assert err is None
        mock_exif.assert_called_once_with(
            "/img/photo.jpg", keywords=["person:Alice"], merge=True, hierarchical=None
        )


class TestMakeThumbnail:
    def test_returns_jpeg_bytes_for_valid_image(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pyimgtag.webapp.routes_review._THUMB_DIR", tmp_path / "thumbs")
        img_path = tmp_path / "test.jpg"
        img = Image.new("RGB", (50, 50), color="blue")
        img.save(str(img_path), "JPEG")

        result = _make_thumbnail(str(img_path), 32)
        assert result is not None
        assert isinstance(result, bytes)
        assert result[:2] == b"\xff\xd8"  # JPEG magic

    def test_returns_none_for_missing_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pyimgtag.webapp.routes_review._THUMB_DIR", tmp_path / "thumbs")
        result = _make_thumbnail(str(tmp_path / "nonexistent.jpg"), 100)
        assert result is None

    def test_returns_cached_bytes_on_second_call(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pyimgtag.webapp.routes_review._THUMB_DIR", tmp_path / "thumbs")
        img_path = tmp_path / "img.jpg"
        img = Image.new("RGB", (80, 80), color="green")
        img.save(str(img_path), "JPEG")

        first = _make_thumbnail(str(img_path), 40)
        second = _make_thumbnail(str(img_path), 40)
        assert first == second


class TestCmdFacesDispatch:
    """Exercise every dispatch branch in cmd_faces."""

    def test_dispatch_scan(self):
        args = _make_args(faces_action="scan")
        with patch("pyimgtag.commands.faces._handle_faces_scan", return_value=0) as h:
            assert cmd_faces(args) == 0
        h.assert_called_once_with(args)

    def test_dispatch_cluster(self):
        args = _make_args(faces_action="cluster")
        with patch("pyimgtag.commands.faces._handle_faces_cluster", return_value=0) as h:
            assert cmd_faces(args) == 0
        h.assert_called_once_with(args)

    def test_dispatch_review(self):
        args = _make_args(faces_action="review")
        with patch("pyimgtag.commands.faces._handle_faces_review", return_value=0) as h:
            assert cmd_faces(args) == 0
        h.assert_called_once_with(args)

    def test_dispatch_apply(self):
        args = _make_args(faces_action="apply")
        with patch("pyimgtag.commands.faces._handle_faces_apply", return_value=0) as h:
            assert cmd_faces(args) == 0
        h.assert_called_once_with(args)

    def test_dispatch_import_photos(self):
        args = _make_args(faces_action="import-photos")
        with patch("pyimgtag.commands.faces._handle_faces_import_photos", return_value=0) as h:
            assert cmd_faces(args) == 0
        h.assert_called_once_with(args)

    def test_dispatch_ui(self):
        args = _make_args(faces_action="ui")
        with patch("pyimgtag.commands.faces._handle_faces_ui", return_value=0) as h:
            assert cmd_faces(args) == 0
        h.assert_called_once_with(args)


class TestHandleFacesScanPhotosLibrary:
    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_photos_library")
    def test_scan_photos_library_branch(
        self, mock_scan_lib, mock_store, mock_check, mock_dash, tmp_path
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_lib.return_value = [img]
        mock_store.return_value = 1
        args = _make_args(
            input_dir=None, photos_library="/lib.photoslibrary", db=str(tmp_path / "p.db")
        )
        rc = _handle_faces_scan(args)
        assert rc == 0
        mock_scan_lib.assert_called_once()

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_photos_library")
    def test_scan_photos_library_not_found(
        self, mock_scan_lib, mock_check, mock_dash, tmp_path, capsys
    ):
        mock_scan_lib.side_effect = FileNotFoundError("no library")
        args = _make_args(input_dir=None, photos_library="/missing", db=str(tmp_path / "p.db"))
        rc = _handle_faces_scan(args)
        assert rc == 1
        assert "no library" in capsys.readouterr().err


class TestHandleFacesScanErrors:
    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_enospc_aborts_scan(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        exc = OSError("disk full")
        exc.errno = errno.ENOSPC
        mock_store.side_effect = exc
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "p.db"))
        rc = _handle_faces_scan(args)
        assert rc == 1  # interrupted -> non-zero
        assert "disk full" in capsys.readouterr().err

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_generic_oserror_skips_file(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        imgs = [tmp_path / f"p{i}.jpg" for i in range(2)]
        for f in imgs:
            f.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = imgs
        bad = OSError("permission denied")
        bad.errno = errno.EACCES
        mock_store.side_effect = [bad, 1]
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "p.db"))
        rc = _handle_faces_scan(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "skipped" in err
        assert "1 error(s) skipped" in err

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_generic_exception_skips_file(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        mock_store.side_effect = ValueError("corrupt image")
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "p.db"))
        rc = _handle_faces_scan(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "corrupt image" in err
        assert "1 error(s) skipped" in err

    @patch("pyimgtag.commands.faces.start_dashboard_for")
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_keyboard_interrupt_marks_session_and_stops_dashboard(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        mock_store.side_effect = KeyboardInterrupt()
        session = MagicMock()
        dashboard = MagicMock()
        mock_dash.return_value = (session, dashboard)
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "p.db"))
        rc = _handle_faces_scan(args)
        assert rc == 1
        session.mark_interrupted.assert_called_once()
        dashboard.stop.assert_called_once()
        assert "Interrupted." in capsys.readouterr().err

    @patch("pyimgtag.commands.faces.start_dashboard_for")
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_session_records_and_completes_with_dashboard(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        mock_store.return_value = 3
        session = MagicMock()
        dashboard = MagicMock()
        mock_dash.return_value = (session, dashboard)
        args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "p.db"))
        rc = _handle_faces_scan(args)
        assert rc == 0
        session.set_counter.assert_any_call("scanned_total", 1)
        session.mark_running.assert_called_once()
        session.record_item.assert_called_once()
        session.mark_completed.assert_called_once()
        dashboard.stop.assert_called_once()


class TestStartClusterThread:
    def test_import_error_returns_noop_thread(self, tmp_path):
        db = MagicMock()
        db.path = str(tmp_path / "p.db")
        args = _make_args()
        stop_event = threading.Event()
        with patch.dict(sys.modules, {"pyimgtag.face.clustering": None}):
            t = _start_cluster_thread(db, args, stop_event)
        assert isinstance(t, threading.Thread)
        t.join(timeout=2.0)
        assert not t.is_alive()

    def test_loop_calls_recluster_then_final_pass(self, tmp_path):
        """Drive the loop body: one timed pass plus the final pass."""
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        db = MagicMock()
        db.path = str(db_path)
        args = _make_args(eps=0.4, min_samples=3)
        stop_event = threading.Event()

        recluster = MagicMock()
        # First wait() returns False (run loop body once), then True (exit loop)
        with patch("pyimgtag.commands.faces._CLUSTER_INTERVAL_S", 0.01):
            with patch("pyimgtag.face.clustering.recluster_auto", recluster):
                t = _start_cluster_thread(db, args, stop_event)
                # let the loop run at least one iteration
                import time as _t

                _t.sleep(0.05)
                stop_event.set()
                t.join(timeout=2.0)
        assert not t.is_alive()
        assert recluster.call_count >= 1
        # eps/min_samples threaded through
        _, kwargs = recluster.call_args
        assert kwargs["eps"] == 0.4
        assert kwargs["min_samples"] == 3

    def test_loop_swallows_recluster_exceptions(self, tmp_path):
        """A failing recluster must not crash the thread (covers both except blocks)."""
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        db = MagicMock()
        db.path = str(db_path)
        args = _make_args()
        stop_event = threading.Event()

        recluster = MagicMock(side_effect=RuntimeError("boom"))
        with patch("pyimgtag.commands.faces._CLUSTER_INTERVAL_S", 0.01):
            with patch("pyimgtag.face.clustering.recluster_auto", recluster):
                t = _start_cluster_thread(db, args, stop_event)
                import time as _t

                _t.sleep(0.05)
                stop_event.set()
                t.join(timeout=2.0)
        assert not t.is_alive()
        assert recluster.call_count >= 1


class TestHandleFacesReview:
    def test_no_faces_returns_0(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        args = _make_args(db=str(db_path))
        rc = _handle_faces_review(args)
        assert rc == 0
        assert "No faces detected yet" in capsys.readouterr().err

    def test_reports_persons_and_unassigned(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path) as db:
            # one assigned face on a confirmed/labelled person
            det = FaceDetection(image_path="/img/a.jpg")
            fid = db.insert_face("/img/a.jpg", det)
            pid = db.create_person(label="Alice", confirmed=True)
            db.set_person_id(fid, pid)
            # one unassigned face
            det2 = FaceDetection(image_path="/img/b.jpg")
            db.insert_face("/img/b.jpg", det2)
        args = _make_args(db=str(db_path))
        rc = _handle_faces_review(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "Faces: 2 total" in err
        assert "Alice" in err
        assert "not assigned to any person" in err
        assert "faces cluster" in err

    def test_reports_unlabelled_auto_person_no_unassigned(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path) as db:
            det = FaceDetection(image_path="/img/a.jpg")
            fid = db.insert_face("/img/a.jpg", det)
            pid = db.create_person(label="", confirmed=False)
            db.set_person_id(fid, pid)
        args = _make_args(db=str(db_path))
        rc = _handle_faces_review(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "auto" in err
        assert "unlabelled" in err
        assert "not assigned" not in err


class TestHandleFacesApplyMore:
    def _setup_person_with_face(self, tmp_path, label="Alice", image="/img/a.jpg"):
        db_path = tmp_path / "test.db"
        with ProgressDB(db_path=db_path) as db:
            det = FaceDetection(image_path=image)
            face_id = db.insert_face(image, det)
            person_id = db.create_person(label=label)
            db.set_person_id(face_id, person_id)
        return db_path

    def test_no_write_flags_lists_only(self, tmp_path, capsys):
        db_path = self._setup_person_with_face(tmp_path)
        args = _make_args(db=str(db_path), write_exif=False, sidecar_only=False, dry_run=False)
        rc = _handle_faces_apply(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "have person keywords" in err
        assert "--write-exif or --sidecar-only" in err

    def test_write_exif_success_counts_written(self, tmp_path, capsys):
        db_path = self._setup_person_with_face(tmp_path)
        args = _make_args(db=str(db_path), write_exif=True)
        with patch("pyimgtag.commands.faces._write_person_keywords", return_value=None):
            rc = _handle_faces_apply(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "Wrote person keywords to 1/1" in err

    def _apply_to_two_photos(self, tmp_path, errors, **flags):
        """Run the command on two photos; *errors* are the results of their writes."""
        db_path = self._setup_person_with_face(tmp_path, image="/img/a.jpg")
        self._setup_person_with_face(tmp_path, label="Bob", image="/img/b.jpg")
        args = _make_args(db=str(db_path), **flags)
        with patch("pyimgtag.commands.faces._write_person_keywords", side_effect=errors):
            return _handle_faces_apply(args)

    def test_every_write_failed_returns_1(self, tmp_path, capsys):
        for flags in ({"write_exif": True}, {"sidecar_only": True}):
            (tmp_path / next(iter(flags))).mkdir()
            rc = self._apply_to_two_photos(
                tmp_path / next(iter(flags)), ["read-only", "read-only"], **flags
            )
            assert rc == 1, flags
            assert "Wrote person keywords to 0/2" in capsys.readouterr().err

    def test_one_failed_write_of_two_returns_1(self, tmp_path, capsys):
        rc = self._apply_to_two_photos(tmp_path, ["read-only", None], write_exif=True)
        assert rc == 1
        err = capsys.readouterr().err
        assert "FAILED - read-only" in err
        assert err.splitlines()[-1] == "Wrote person keywords to 1/2 image(s); 1 failed."

    def _photos_on_and_off_the_disk(self, tmp_path):
        """Two originals of a library and two ordinary files; one of each is missing."""
        originals = tmp_path / "L.photoslibrary" / "originals" / "A"
        originals.mkdir(parents=True)
        drive = tmp_path / "drive"
        drive.mkdir()
        here, cloud = originals / "here.heic", originals / "cloud.heic"
        plain, offloaded = drive / "plain.jpg", drive / "offloaded.jpg"
        for path in (here, plain, drive / ".offloaded.jpg.icloud"):
            path.write_bytes(b"x")
        for path in (here, cloud, plain, offloaded):
            self._setup_person_with_face(tmp_path, label=path.stem, image=str(path))
        return tmp_path / "test.db", {str(here), str(plain)}

    def test_photos_that_are_only_in_icloud_are_skipped(self, tmp_path, capsys):
        db_path, here = self._photos_on_and_off_the_disk(tmp_path)
        asked = []

        def write(path, *_args):
            asked.append(path)
            return None if path in here else f"File not found: {path}"

        args = _make_args(db=str(db_path), write_exif=True)
        with patch("pyimgtag.commands.faces._write_person_keywords", write):
            rc = _handle_faces_apply(args)
        err = capsys.readouterr().err
        assert rc == 0, err
        assert set(asked) == here
        assert "cloud.heic: skipped, it may be only in iCloud" in err
        assert "offloaded.jpg: skipped, it may be only in iCloud" in err
        assert err.splitlines()[-1] == "Wrote person keywords to 2/4 image(s); 2 skipped."

    def test_an_ordinary_missing_file_is_a_failure(self, tmp_path, capsys):
        db_path, here = self._photos_on_and_off_the_disk(tmp_path)
        self._setup_person_with_face(tmp_path, image=str(tmp_path / "drive" / "gone.jpg"))

        def write(path, *_args):
            return None if path in here else f"File not found: {path}"

        args = _make_args(db=str(db_path), sidecar_only=True)
        with patch("pyimgtag.commands.faces._write_person_keywords", write):
            assert _handle_faces_apply(args) == 1
        last = capsys.readouterr().err.splitlines()[-1]
        assert last == "Wrote person keywords to 2/5 image(s); 1 failed; 2 skipped."

    @pytest.mark.parametrize("state", ["away", "empty"])
    def test_a_library_that_is_away_is_a_failure(self, tmp_path, capsys, state):
        """Its drive is not connected: nothing was written, and nothing is in iCloud."""
        package = tmp_path / "L.photoslibrary"
        if state == "empty":
            package.mkdir()
        for name in ("a.heic", "b.heic"):
            self._setup_person_with_face(tmp_path, image=str(package / "originals" / "A" / name))
        args = _make_args(db=str(tmp_path / "test.db"), write_exif=True)
        with patch("pyimgtag.commands.faces._write_person_keywords", return_value="not found"):
            assert _handle_faces_apply(args) == 1
        last = capsys.readouterr().err.splitlines()[-1]
        assert last == "Wrote person keywords to 0/2 image(s); 2 failed."

    @pytest.mark.parametrize(
        ("name", "flag", "written"),
        [
            ("a.heic", "sidecar_only", True),
            ("a.nef", "write_exif", True),
            ("a.heic", "write_exif", False),
        ],
    )
    def test_a_sidecar_on_the_disk_is_written_without_its_photo(
        self, tmp_path, capsys, name, flag, written
    ):
        """The keywords go to the .xmp file, which needs no photo."""
        original = tmp_path / "L.photoslibrary" / "originals" / "A" / name
        original.parent.mkdir(parents=True)
        original.with_suffix(".xmp").write_text("x")
        self._setup_person_with_face(tmp_path, image=str(original))
        args = _make_args(db=str(tmp_path / "test.db"), **{flag: True})
        with patch("pyimgtag.commands.faces._write_person_keywords", return_value=None) as write:
            assert _handle_faces_apply(args) == 0
        assert write.called == written
        last = capsys.readouterr().err.splitlines()[-1]
        assert last.startswith(f"Wrote person keywords to {int(written)}/1 image(s)")

    def test_dry_run_does_not_count_what_it_would_skip(self, tmp_path, capsys):
        db_path, _ = self._photos_on_and_off_the_disk(tmp_path)
        args = _make_args(db=str(db_path), write_exif=True, dry_run=True)
        assert _handle_faces_apply(args) == 0
        last = capsys.readouterr().err.splitlines()[-1]
        assert last == "[dry-run] Would write to 2 image(s); 2 skipped."

    def test_dry_run_summary_message(self, tmp_path, capsys):
        photo = tmp_path / "a.jpg"
        photo.write_bytes(b"x")
        db_path = self._setup_person_with_face(tmp_path, image=str(photo))
        args = _make_args(db=str(db_path), dry_run=True)
        rc = _handle_faces_apply(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "[dry-run]" in err
        assert "Would write to 1 image(s)" in err

    def test_unlabelled_person_uses_person_id_fallback(self, tmp_path, capsys):
        db_path = self._setup_person_with_face(tmp_path, label="")
        args = _make_args(db=str(db_path), write_exif=False, sidecar_only=False)
        rc = _handle_faces_apply(args)
        assert rc == 0
        assert "person_" in capsys.readouterr().err


class TestHandleFacesImportPhotos:
    def test_import_error_returns_1(self, tmp_path, capsys):
        args = _make_args(db=str(tmp_path / "p.db"))
        with patch.dict(sys.modules, {"pyimgtag.face.photos_importer": None}):
            rc = _handle_faces_import_photos(args)
        assert rc == 1

    def test_success_reports_counts(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        args = _make_args(db=str(db_path))
        with patch(
            "pyimgtag.face.photos_importer.import_photos_persons", return_value=(5, 2)
        ) as mock_imp:
            rc = _handle_faces_import_photos(args)
        assert rc == 0
        mock_imp.assert_called_once()
        err = capsys.readouterr().err
        assert "Imported 5 person(s)" in err
        assert "2 multi-face photo(s)" in err

    def test_success_no_skipped(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        args = _make_args(db=str(db_path))
        with patch("pyimgtag.face.photos_importer.import_photos_persons", return_value=(3, 0)):
            rc = _handle_faces_import_photos(args)
        assert rc == 0
        err = capsys.readouterr().err
        assert "Imported 3 person(s)" in err
        assert "multi-face" not in err

    def test_runtime_error_returns_1(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        args = _make_args(db=str(db_path))
        with patch(
            "pyimgtag.face.photos_importer.import_photos_persons",
            side_effect=RuntimeError("photos not available"),
        ):
            rc = _handle_faces_import_photos(args)
        assert rc == 1
        assert "photos not available" in capsys.readouterr().err

    def test_keyboard_interrupt_returns_130(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        args = _make_args(db=str(db_path))
        with patch(
            "pyimgtag.face.photos_importer.import_photos_persons",
            side_effect=KeyboardInterrupt(),
        ):
            rc = _handle_faces_import_photos(args)
        assert rc == 130
        assert "Aborted by user" in capsys.readouterr().err


class TestModuleImportFallback:
    def test_scan_and_store_none_when_face_embedding_missing(self):
        """Reload commands.faces with face.embedding import forced to fail.

        Covers the module-level ``except ImportError: scan_and_store = None``
        fallback that fires in CI when the [face] extra is not installed.
        """
        import builtins
        import importlib

        # Use import_module (not ``import pyimgtag.commands.faces``) so this
        # file never mixes that form with the module-level
        # ``from pyimgtag.commands.faces import ...``.
        faces_mod = importlib.import_module("pyimgtag.commands.faces")

        real_import = builtins.__import__

        def fake_import(name, *a, **kw):
            if name == "pyimgtag.face.embedding" or name.startswith("pyimgtag.face.embedding"):
                raise ImportError("no face.embedding without [face] extra")
            return real_import(name, *a, **kw)

        try:
            with patch.object(builtins, "__import__", fake_import):
                importlib.reload(faces_mod)
            assert faces_mod.scan_and_store is None
        finally:
            # Restore the real module state for other tests/parallel workers.
            importlib.reload(faces_mod)
        assert faces_mod.scan_and_store is not None


def _seed_faces_db(db_path):
    """Seed a DB with a trusted person, an auto cluster, and an unassigned face.

    Layout:
      - trusted person 'Alice' (source='photos', trusted) with 1 face on /trusted.jpg
      - auto person with 2 faces on /auto1.jpg, /auto2.jpg
      - 1 unassigned face on /loose.jpg
      - all four images marked face-scanned
    Returns (trusted_pid, auto_pid).
    """
    import sqlite3

    con = sqlite3.connect(str(db_path))
    trusted = con.execute(
        "INSERT INTO persons (label, confirmed, source, trusted) VALUES ('Alice',1,'photos',1)"
    ).lastrowid
    auto = con.execute(
        "INSERT INTO persons (label, confirmed, source, trusted) VALUES ('',0,'auto',0)"
    ).lastrowid
    con.execute(
        "INSERT INTO faces (image_path, person_id, confidence) VALUES ('/trusted.jpg', ?, 1.0)",
        (trusted,),
    )
    con.execute(
        "INSERT INTO faces (image_path, person_id, confidence) VALUES ('/auto1.jpg', ?, 1.0)",
        (auto,),
    )
    con.execute(
        "INSERT INTO faces (image_path, person_id, confidence) VALUES ('/auto2.jpg', ?, 1.0)",
        (auto,),
    )
    con.execute("INSERT INTO faces (image_path, confidence) VALUES ('/loose.jpg', 1.0)")
    for p in ("/trusted.jpg", "/auto1.jpg", "/auto2.jpg", "/loose.jpg"):
        con.execute("INSERT INTO face_scanned_images (image_path) VALUES (?)", (p,))
    con.commit()
    con.close()
    return trusted, auto


class TestFacesReset:
    def test_reset_all_dry_run_deletes_nothing(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        _seed_faces_db(db_path)
        rc = _handle_faces_reset(_make_args(db=str(db_path), faces_action="reset", yes=False))
        assert rc == 0
        out = capsys.readouterr().err
        assert "Would remove" in out and "--yes" in out
        with ProgressDB(db_path=db_path) as db:
            assert db.get_face_count() == 4
            assert len(db.get_persons()) == 2

    def test_reset_all_yes_wipes_everything(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        _seed_faces_db(db_path)
        rc = _handle_faces_reset(_make_args(db=str(db_path), faces_action="reset", yes=True))
        assert rc == 0
        # Exact counts must reach the user, not just the word "Removed".
        err = capsys.readouterr().err
        assert "Removed: 4 face(s), 2 person(s), 4 scan-cache entries." in err
        with ProgressDB(db_path=db_path) as db:
            assert db.get_face_count() == 0
            assert db.get_persons() == []
            assert not db.is_face_scanned("/trusted.jpg")

    def test_reset_untrusted_keeps_trusted_person_and_faces(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        trusted, _auto = _seed_faces_db(db_path)
        rc = _handle_faces_reset_untrusted(
            _make_args(db=str(db_path), faces_action="reset-untrusted", yes=True)
        )
        assert rc == 0
        with ProgressDB(db_path=db_path) as db:
            persons = db.get_persons()
            assert [p.person_id for p in persons] == [trusted]
            # Only the trusted person's single face survives.
            assert db.get_face_count() == 1
            # The trusted image stays cached (avoids re-detecting the trusted
            # face); the others are pruned so a re-scan re-detects them.
            assert db.is_face_scanned("/trusted.jpg")
            assert not db.is_face_scanned("/loose.jpg")
            assert not db.is_face_scanned("/auto1.jpg")

    def test_reset_untrusted_dry_run_keeps_everything(self, tmp_path):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        _seed_faces_db(db_path)
        _handle_faces_reset_untrusted(
            _make_args(db=str(db_path), faces_action="reset-untrusted", yes=False)
        )
        with ProgressDB(db_path=db_path) as db:
            assert db.get_face_count() == 4
            assert len(db.get_persons()) == 2

    def test_recluster_dry_run_reports_and_keeps(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        _seed_faces_db(db_path)
        rc = _handle_faces_recluster(
            _make_args(db=str(db_path), faces_action="recluster", yes=False)
        )
        assert rc == 0
        out = capsys.readouterr().err
        assert "Would clear 1 auto-cluster" in out and "--yes" in out
        with ProgressDB(db_path=db_path) as db:
            assert len(db.get_persons()) == 2  # nothing cleared

    def test_recluster_yes_clears_auto_and_reclusters(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        _seed_faces_db(db_path)
        with patch("pyimgtag.face.clustering.recluster_auto", return_value={99: [1, 2]}) as rc_mock:
            rc = _handle_faces_recluster(
                _make_args(db=str(db_path), faces_action="recluster", yes=True)
            )
        assert rc == 0
        rc_mock.assert_called_once()
        assert "created 1 new cluster" in capsys.readouterr().err

    def test_recluster_missing_sklearn_returns_1(self, tmp_path, capsys):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        with patch.dict("sys.modules", {"pyimgtag.face.clustering": None}):
            rc = _handle_faces_recluster(
                _make_args(db=str(db_path), faces_action="recluster", yes=True)
            )
        assert rc == 1
        assert "Error" in capsys.readouterr().err

    def test_dispatch_routes_reset_actions(self, tmp_path):
        db_path = tmp_path / "p.db"
        with ProgressDB(db_path=db_path):
            pass
        for action in ("reset", "reset-untrusted", "recluster"):
            rc = cmd_faces(_make_args(db=str(db_path), faces_action=action, yes=False))
            assert rc == 0


def _q(**kw):
    base = dict(
        quality="balanced",
        detection_model=None,
        max_dim=None,
        upsample=None,
        num_jitters=None,
        min_face_size=0,
    )
    base.update(kw)
    return argparse.Namespace(**base)


class TestResolveFaceQuality:
    def test_balanced_is_default(self):
        assert _resolve_face_quality(_q()) == {
            "model": "hog",
            "upsample": 2,
            "num_jitters": 4,
            "max_dim": 1280,
            "min_face_size": 0,
        }

    def test_fast_preset_matches_old_behavior(self):
        assert _resolve_face_quality(_q(quality="fast")) == {
            "model": "hog",
            "upsample": 1,
            "num_jitters": 1,
            "max_dim": 1280,
            "min_face_size": 0,
        }

    def test_accurate_preset(self):
        assert _resolve_face_quality(_q(quality="accurate")) == {
            "model": "cnn",
            "upsample": 1,
            "num_jitters": 10,
            "max_dim": 1280,
            "min_face_size": 0,
        }

    def test_presets_hold_max_dim_constant(self):
        # max_dim must stay 1280 across presets so faces-UI crops stay aligned.
        for q in ("fast", "balanced", "accurate"):
            assert _resolve_face_quality(_q(quality=q))["max_dim"] == 1280

    def test_granular_flags_override_preset(self):
        assert _resolve_face_quality(
            _q(
                quality="fast",
                detection_model="cnn",
                max_dim=900,
                upsample=5,
                num_jitters=8,
                min_face_size=40,
            )
        ) == {"model": "cnn", "upsample": 5, "num_jitters": 8, "max_dim": 900, "min_face_size": 40}

    def test_none_quality_falls_back_to_balanced(self):
        q = _resolve_face_quality(_q(quality=None))
        assert q["model"] == "hog" and q["upsample"] == 2 and q["max_dim"] == 1280


class TestScanResolvesQuality:
    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_scan_passes_resolved_quality_to_store(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        mock_store.return_value = 0
        # quality=accurate with no granular overrides -> cnn / 1280 / up1 / jit10
        args = _make_args(
            input_dir=str(tmp_path),
            db=str(tmp_path / "d.db"),
            quality="accurate",
            detection_model=None,
            max_dim=None,
            min_face_size=25,
        )
        assert _handle_faces_scan(args) == 0
        kwargs = mock_store.call_args[1]
        assert kwargs["model"] == "cnn"
        assert kwargs["max_dim"] == 1280
        assert kwargs["upsample"] == 1
        assert kwargs["num_jitters"] == 10
        assert kwargs["min_face_size"] == 25

    @patch("pyimgtag.commands.faces.start_dashboard_for", return_value=(None, None))
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.commands.faces.scan_and_store")
    @patch("pyimgtag.commands.faces.scan_directory")
    def test_scan_rejects_invalid_quality_values(
        self, mock_scan_dir, mock_store, mock_check, mock_dash, tmp_path, capsys
    ):
        img = tmp_path / "p.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        mock_scan_dir.return_value = [img]
        for bad, msg in [
            (dict(max_dim=0), "--max-dim"),
            (dict(upsample=-1), "--upsample"),
            (dict(num_jitters=0), "--num-jitters"),
            (dict(min_face_size=-5), "--min-face-size"),
        ]:
            args = _make_args(input_dir=str(tmp_path), db=str(tmp_path / "d.db"), **bad)
            assert _handle_faces_scan(args) == 1
            assert msg in capsys.readouterr().err
        mock_store.assert_not_called()  # never reached the scan loop


class TestHandleFacesMatchReferences:
    """`faces match-references` — reference-folder cluster naming."""

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.naming.match_clusters_to_references", return_value=[])
    @patch("pyimgtag.face.naming.load_reference_embeddings", return_value={"Alice": [np.ones(128)]})
    def test_explicit_zero_threshold_is_honored(
        self, _mock_load, mock_match, _mock_check, tmp_path
    ):
        """`--threshold 0` (strictest) must not be silently replaced by 0.5."""
        ProgressDB(tmp_path / "faces.db").close()  # a named database has to exist
        args = _make_args(
            faces_action="match-references",
            reference_dir=str(tmp_path),
            threshold=0.0,
            apply=False,
            db=str(tmp_path / "faces.db"),
        )
        assert _handle_faces_match_references(args) == 0
        assert mock_match.call_args.kwargs["threshold"] == 0.0


class TestHandleFacesCaptureNames:
    """`faces capture-names` — screenshot OCR → cluster naming."""

    def _args(self, tmp_path, **kw):
        if "db" not in kw:
            with ProgressDB(tmp_path / "faces.db"):
                pass
        defaults = dict(
            faces_action="capture-names",
            screenshot=None,
            live=False,
            save_screenshot=None,
            languages=None,
            threshold=0.5,
            apply=False,
            db=str(tmp_path / "faces.db"),
        )
        defaults.update(kw)
        return _make_args(**defaults)

    @pytest.mark.parametrize("source", ["screenshot", "live"])
    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.ocr.capture_people_screenshot")
    @patch("pyimgtag.face.ocr.build_references_from_screenshot")
    def test_a_mistyped_database_is_refused_before_the_screen_is_read(
        self, mock_build, mock_capture, _mock_check, tmp_path, source
    ):
        shot = tmp_path / "shot.png"
        Image.new("RGB", (10, 10)).save(shot)
        mock_build.return_value = {"Alice": [np.ones(128)]}
        typo = tmp_path / "typo.db"
        where = {"live": True} if source == "live" else {"screenshot": str(shot)}

        with pytest.raises(DatabaseNotFoundError):
            _handle_faces_capture_names(self._args(tmp_path, db=str(typo), **where))

        mock_capture.assert_not_called()
        mock_build.assert_not_called()
        assert not typo.exists()

    def test_no_source_returns_1(self, tmp_path, capsys):
        # Neither --screenshot nor --live; bails before touching face deps.
        assert _handle_faces_capture_names(self._args(tmp_path)) == 1
        assert "--screenshot" in capsys.readouterr().err

    @patch("pyimgtag.face.detection._check_face_recognition")
    def test_missing_screenshot_file_returns_1(self, _mock_check, tmp_path, capsys):
        args = self._args(tmp_path, screenshot=str(tmp_path / "nope.png"))
        assert _handle_faces_capture_names(args) == 1
        assert "screenshot not found" in capsys.readouterr().err

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.ocr.build_references_from_screenshot", return_value={})
    def test_no_named_faces_returns_1(self, _mock_build, _mock_check, tmp_path, capsys):
        shot = tmp_path / "shot.png"
        Image.new("RGB", (10, 10)).save(shot)
        args = self._args(tmp_path, screenshot=str(shot))
        assert _handle_faces_capture_names(args) == 1
        assert "No named faces" in capsys.readouterr().err

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.naming.apply_matches")
    @patch("pyimgtag.face.naming.match_clusters_to_references")
    @patch("pyimgtag.face.ocr.build_references_from_screenshot")
    def test_dry_run_previews_without_writing(
        self, mock_build, mock_match, mock_apply, _mock_check, tmp_path, capsys
    ):
        from pyimgtag.face.naming import NameMatch

        shot = tmp_path / "shot.png"
        Image.new("RGB", (10, 10)).save(shot)
        mock_build.return_value = {"Alice": [np.ones(128)]}
        mock_match.return_value = [
            NameMatch(
                person_id=1, current_label="Person 1", name="Alice", distance=0.12, face_count=3
            )
        ]
        args = self._args(tmp_path, screenshot=str(shot), apply=False)
        assert _handle_faces_capture_names(args) == 0
        err = capsys.readouterr().err
        assert "→ Alice" in err
        assert "would be named" in err
        mock_apply.assert_not_called()  # dry-run never writes

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.naming.apply_matches", return_value={"renamed": 1, "merged": 0})
    @patch("pyimgtag.face.naming.match_clusters_to_references")
    @patch("pyimgtag.face.ocr.build_references_from_screenshot")
    def test_apply_writes_names(
        self, mock_build, mock_match, mock_apply, _mock_check, tmp_path, capsys
    ):
        from pyimgtag.face.naming import NameMatch

        shot = tmp_path / "shot.png"
        Image.new("RGB", (10, 10)).save(shot)
        mock_build.return_value = {"Alice": [np.ones(128)]}
        mock_match.return_value = [
            NameMatch(
                person_id=1, current_label="Person 1", name="Alice", distance=0.12, face_count=3
            )
        ]
        args = self._args(tmp_path, screenshot=str(shot), apply=True)
        assert _handle_faces_capture_names(args) == 0
        assert "Named 1 cluster" in capsys.readouterr().err
        mock_apply.assert_called_once()

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.naming.match_clusters_to_references", return_value=[])
    @patch(
        "pyimgtag.face.ocr.build_references_from_screenshot", return_value={"Alice": [np.ones(128)]}
    )
    def test_no_matches_returns_0(self, _mock_build, _mock_match, _mock_check, tmp_path, capsys):
        shot = tmp_path / "shot.png"
        Image.new("RGB", (10, 10)).save(shot)
        args = self._args(tmp_path, screenshot=str(shot))
        assert _handle_faces_capture_names(args) == 0
        assert "No clusters matched" in capsys.readouterr().err

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.naming.match_clusters_to_references", return_value=[])
    @patch(
        "pyimgtag.face.ocr.build_references_from_screenshot", return_value={"Alice": [np.ones(128)]}
    )
    def test_explicit_zero_threshold_is_honored(
        self, _mock_build, mock_match, _mock_check, tmp_path
    ):
        """`--threshold 0` (strictest) must not be silently replaced by 0.5."""
        shot = tmp_path / "shot.png"
        Image.new("RGB", (10, 10)).save(shot)
        args = self._args(tmp_path, screenshot=str(shot), threshold=0.0)
        assert _handle_faces_capture_names(args) == 0
        assert mock_match.call_args.kwargs["threshold"] == 0.0

    @patch("pyimgtag.face.detection._check_face_recognition")
    @patch("pyimgtag.face.ocr.capture_people_screenshot")
    def test_live_capture_failure_returns_1(self, mock_capture, _mock_check, tmp_path, capsys):
        from pyimgtag.face.ocr import OcrUnavailableError

        mock_capture.side_effect = OcrUnavailableError("Live capture needs macOS")
        args = self._args(tmp_path, live=True)
        assert _handle_faces_capture_names(args) == 1
        assert "macOS" in capsys.readouterr().err
