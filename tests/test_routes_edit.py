"""Tests for routes_edit error-path branches."""

from __future__ import annotations

import threading
import time

import pytest

fastapi = pytest.importorskip("fastapi")

from unittest.mock import MagicMock, patch  # noqa: E402

from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from pyimgtag.models import ImageResult  # noqa: E402
from pyimgtag.progress_db import ProgressDB  # noqa: E402
from pyimgtag.webapp import routes_edit  # noqa: E402
from pyimgtag.webapp.routes_edit import (  # noqa: E402
    _categorise_applescript_error,
    _Job,
    _marked_rows,
    _reset_job_for_tests,
    _run_drift_prune_job,
    _run_job,
    _snapshot,
    build_edit_router,
    render_edit_html,
)

_IDS = [f"A1B2C3D4-E5F6-7890-ABCD-{number:012d}" for number in range(40)]


def _mark(db, photo):
    """Record *photo*, a file that is made here, as marked for deletion."""
    photo.parent.mkdir(parents=True, exist_ok=True)
    photo.write_bytes(b"\x00")
    db.mark_done(photo, ImageResult(str(photo), photo.name, cleanup_class="delete"))
    return photo


def _in_library(folder, number):
    return folder / "Test.photoslibrary/originals/A" / f"{_IDS[number]}.jpeg"


def _run(db, job):
    _run_job(db, job, *_marked_rows(db))


def _start(client):
    """Start the delete job the way the page does."""
    digest = client.get("/edit/api/marked").json()["digest"]
    return client.post("/edit/api/run", json={"confirm": True, "digest": digest})


class TestRunDriftPruneJob:
    """_run_drift_prune_job error paths (lines 222-252)."""

    def test_scan_failure_sets_scan_failed(self, tmp_path):
        from pyimgtag.progress_db import ProgressDB

        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            job = _Job(job_id="drift-id", state="running")

            with patch(
                "pyimgtag.cleanup_drift.scan_drift",
                side_effect=RuntimeError("scan blew up"),
            ):
                with pytest.raises(RuntimeError, match="drift scan failed"):
                    _run_drift_prune_job(db, job)

            assert job.state == "error"
            assert job.last_error == "scan_failed"

    def test_prune_failure_sets_prune_failed(self, tmp_path):
        from pyimgtag.cleanup_drift import DriftReport
        from pyimgtag.progress_db import ProgressDB

        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            job = _Job(job_id="drift-id2", state="running")

            fake_report = DriftReport(
                total=2,
                disk_missing=2,
                photos_missing=0,
                dead_paths=["/fake/a.jpg", "/fake/b.jpg"],
                disk_missing_paths=["/fake/a.jpg", "/fake/b.jpg"],
            )

            with (
                patch(
                    "pyimgtag.cleanup_drift.scan_drift",
                    return_value=fake_report,
                ),
                patch(
                    "pyimgtag.cleanup_drift.prune_drift",
                    side_effect=RuntimeError("prune blew up"),
                ),
            ):
                with pytest.raises(RuntimeError, match="drift prune failed"):
                    _run_drift_prune_job(db, job)

            assert job.state == "error"
            assert job.last_error == "prune_failed"

    def test_no_dead_paths_marks_done_early(self, tmp_path):
        """Empty dead_paths short-circuits to ``done`` without pruning (lines 238-242)."""
        from pyimgtag.cleanup_drift import DriftReport

        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            job = _Job(job_id="drift-empty", state="running")
            report = DriftReport(total=5, disk_missing=0, photos_missing=0, dead_paths=[])
            with patch("pyimgtag.cleanup_drift.scan_drift", return_value=report):
                _run_drift_prune_job(db, job)
            assert job.state == "done"
            assert job.total == 0
            assert job.finished_at is not None

    def test_success_path_records_probe_error_and_recent(self, tmp_path):
        """Probe error surfaces as last_error; prune deletes and records (lines 236, 254-262)."""
        from pyimgtag.cleanup_drift import DriftReport

        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            job = _Job(job_id="drift-ok", state="running")
            dead = [f"/gone/{i}.jpg" for i in range(3)]
            report = DriftReport(
                total=10,
                disk_missing=3,
                photos_missing=0,
                dead_paths=dead,
                disk_missing_paths=dead,
                photos_probe_error="photos_timeout",
            )
            with (
                patch("pyimgtag.cleanup_drift.scan_drift", return_value=report),
                patch("pyimgtag.cleanup_drift.prune_drift", return_value=3) as prune,
            ):
                _run_drift_prune_job(db, job)
            # Only disk_missing rows are auto-pruned by the web job.
            prune.assert_called_once_with(db, dead, still="disk_missing", kept=[], photos=None)
            assert job.state == "done"
            assert job.ok == 3
            assert job.done == report.dead_count
            assert job.last_error == "photos_timeout"
            assert len(job.recent) == 3

    def test_a_row_that_was_kept_is_not_listed_as_deleted(self, tmp_path):
        """One folder goes away between the scan and the prune."""
        from pyimgtag.cleanup_drift import scan_drift

        folders = tmp_path / "a", tmp_path / "b"
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            for folder in folders:
                folder.mkdir()
                for name in ("gone.jpg", "here.jpg"):
                    (folder / name).touch()
                    db.mark_done(folder / name, ImageResult(str(folder / name), name))
                (folder / "gone.jpg").unlink()

            def scan_then_unplug(*args, **kwargs):
                report = scan_drift(*args, fetch_membership=lambda: (set(), "platform_unsupported"))
                folders[1].rename(tmp_path / "unplugged")
                return report

            job = _Job(job_id="drift-kept", state="running")
            with patch("pyimgtag.cleanup_drift.scan_drift", scan_then_unplug):
                _run_drift_prune_job(db, job)

        assert (job.state, job.ok, job.total) == ("done", 1, 2)
        assert [event["file_name"] for event in job.recent] == [str(folders[0] / "gone.jpg")]

    def test_mixed_report_prunes_and_records_only_disk_missing(self, tmp_path):
        """photos_missing rows are neither pruned nor logged as deleted (regression)."""
        from pyimgtag.cleanup_drift import DriftReport

        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            job = _Job(job_id="drift-mixed", state="running")
            disk_missing = ["/gone/a.jpg"]
            photos_missing = ["/photos/b.jpg", "/photos/c.jpg"]
            report = DriftReport(
                total=10,
                disk_missing=1,
                photos_missing=2,
                dead_paths=disk_missing + photos_missing,
                disk_missing_paths=disk_missing,
            )
            with (
                patch("pyimgtag.cleanup_drift.scan_drift", return_value=report),
                patch("pyimgtag.cleanup_drift.prune_drift", return_value=1) as prune,
            ):
                _run_drift_prune_job(db, job)
            prune.assert_called_once_with(
                db, disk_missing, still="disk_missing", kept=[], photos=None
            )
            assert job.state == "done"
            assert job.total == 1
            assert job.done == 1
            # The recent-events sample must only contain actually-pruned rows.
            assert [e["file_name"] for e in job.recent] == disk_missing


class TestCategoriseApplescriptError:
    """Cover every branch of _categorise_applescript_error (lines 96-122)."""

    @pytest.mark.parametrize(
        ("err", "expected"),
        [
            ("This requires macOS to run", "platform_unsupported"),
            ("operation timed out waiting for Photos", "photos_timeout"),
            ("AppleScript error (-1719) System Events", "accessibility_denied"),
            ("System Events got an error: -25211 (-25211)", "accessibility_denied"),
            ("error (-25204) assistive access denied", "accessibility_denied"),
            ("needs accessibility permission", "accessibility_denied"),
            ('error "Photo not found: a.jpg" number -2700', "photo_not_in_library"),
            ("osascript failed to talk to Photos", "photos_unavailable"),
            ("some applescript glitch", "photos_unavailable"),
            ("Not in a Photos library: macos_timeout.jpg", "not_in_photos_library"),
            ("totally unexpected gremlin", "photos_error"),
        ],
    )
    def test_categories(self, err, expected):
        assert _categorise_applescript_error(err) == expected


class TestSnapshot:
    def test_snapshot_shape(self):
        job = _Job(job_id="x", state="running", total=4, done=2, ok=1, failed=1)
        job.recent.append({"file_name": "a.jpg", "status": "ok"})
        snap = _snapshot(job)
        assert snap["job_id"] == "x"
        assert snap["state"] == "running"
        assert snap["total"] == 4
        assert snap["recent"] == [{"file_name": "a.jpg", "status": "ok"}]


class TestRunJobSuccessAndPerRowErrors:
    """_run_job loop body: success, db-row delete failure, applescript failure."""

    def test_success_deletes_rows(self, tmp_path):
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            _mark(db, _in_library(tmp_path, 1))
            _mark(db, _in_library(tmp_path, 2))
            job = _Job(job_id="run-ok", state="running")
            with patch("pyimgtag.applescript_writer.delete_from_photos", return_value=None):
                _run(db, job)
            assert job.state == "done"
            assert job.ok == 2
            assert job.failed == 0
            assert job.done == 2
            # Rows removed from the DB after a confirmed Photos delete.
            assert db.count_images(cleanup_class="delete") == 0

    def test_db_delete_failure_records_db_error(self, tmp_path):
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            _mark(db, _in_library(tmp_path, 1))
            job = _Job(job_id="run-dbfail", state="running")
            with (
                patch("pyimgtag.applescript_writer.delete_from_photos", return_value=None),
                patch.object(db, "delete_image", side_effect=RuntimeError("locked")),
            ):
                _run(db, job)
            assert job.state == "done"
            assert job.failed == 1
            assert job.done == 1
            assert job.recent[-1]["error"] == "db_error"

    def test_applescript_failure_records_category(self, tmp_path):
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            _mark(db, _in_library(tmp_path, 1))
            job = _Job(job_id="run-asfail", state="running")
            with patch(
                "pyimgtag.applescript_writer.delete_from_photos",
                return_value="osascript could not reach Photos",
            ):
                _run(db, job)
            assert job.state == "done"
            assert job.failed == 1
            assert job.last_error == "photos_unavailable"
            # The failed AppleScript leaves the DB row in place for retry.
            assert db.count_images(cleanup_class="delete") == 1

    def test_a_photo_outside_a_library_is_left_out(self, tmp_path):
        """Photos can have another picture of that name: it was deleted instead."""
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            # More than the event list keeps: they must not push out the real result.
            exported = [_mark(db, tmp_path / f"z{n}.jpg") for n in range(30)]
            inside = _mark(db, _in_library(tmp_path, 1))
            job = _Job(job_id="run-mixed", state="running")
            with patch(
                "pyimgtag.applescript_writer.delete_from_photos", return_value=None
            ) as delete:
                _run(db, job)
            delete.assert_called_once_with(str(inside))
            assert all(photo.exists() for photo in exported)
            assert db.count_images(cleanup_class="delete") == 30
        counts = (job.state, job.total, job.done, job.ok, job.failed, job.skipped)
        assert counts == ("done", 31, 31, 1, 0, 30)
        assert job.last_error is None
        assert job.recent[-1] == {"file_name": inside.name, "status": "ok"}
        assert job.recent[0]["status"] == "skipped"
        assert job.recent[0]["error"] == "not_in_photos_library"
        assert _snapshot(job)["skipped"] == 30

    @pytest.mark.parametrize("mark", ["keep", None])
    def test_a_photo_that_is_not_marked_any_more_is_kept(self, tmp_path, mark):
        """The mark of a later photo changes while the first one is deleted."""
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            first, second, gone = (_mark(db, _in_library(tmp_path, n)) for n in (1, 2, 3))
            asked = []

            def delete(path):
                asked.append(path)
                result = ImageResult(str(second), second.name, cleanup_class=mark)
                db.mark_done(second, result)
                db.delete_image(str(gone))

            job = _Job(job_id="run-unmarked", state="running")
            with patch("pyimgtag.applescript_writer.delete_from_photos", side_effect=delete):
                _run(db, job)
            assert asked == [str(first)]
            assert db.get_image(str(second)) is not None
        assert (job.total, job.done, job.ok, job.failed, job.skipped) == (3, 3, 1, 0, 2)
        skipped = {"status": "skipped", "error": "no_longer_marked"}
        assert list(job.recent)[1:] == [
            {"file_name": second.name, **skipped},
            {"file_name": gone.name, **skipped},
        ]

    def test_a_row_that_cannot_be_read_again_is_kept(self, tmp_path):
        _reset_job_for_tests()
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            _mark(db, _in_library(tmp_path, 1))
            job = _Job(job_id="run-locked", state="running")
            with (
                patch("pyimgtag.applescript_writer.delete_from_photos") as delete,
                patch.object(db, "get_image", side_effect=RuntimeError("locked")),
            ):
                _run(db, job)
            delete.assert_not_called()
        assert (job.state, job.failed, job.recent[-1]["error"]) == ("done", 1, "db_error")


def _edit_client(tmp_path, seed_delete=0):
    db = ProgressDB(db_path=tmp_path / "progress.db")
    for number in range(seed_delete):
        _mark(db, _in_library(tmp_path, number))
    app = FastAPI()
    app.include_router(build_edit_router(db, api_base="/edit"), prefix="/edit")
    return db, TestClient(app)


class TestEditRouterEndpoints:
    def test_index_html_render(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        r = client.get("/edit/")
        assert r.status_code == 200
        assert "/edit/api/marked" in r.text

    def test_render_edit_html_helper(self):
        html = render_edit_html("/edit")
        assert "/edit/api/marked" in html
        assert 'href="/edit"' in html

    def test_html_prune_button_counts_disk_missing_only(self):
        """The destructive button label/gating must match what the backend deletes."""
        html = render_edit_html("/edit")
        assert "_pruneCount = d.disk_missing;" in html
        assert "_pruneCount > 0" in html
        # The danger-note names the CLI flag required for photos_missing rows.
        assert "--prune-photos-missing" in html

    def test_html_poll_status_resumes_polling_for_inflight_job(self):
        """Navigating back mid-run must restart the 1 s polling loop."""
        html = render_edit_html("/edit")
        assert "if (d.state === 'running' && !_pollHandle)" in html

    def test_marked_endpoint(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path, seed_delete=3)
        r = client.get("/edit/api/marked")
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 3
        assert len(body["sample"]) == 3
        assert (body["left_out"], body["left_out_sample"]) == (0, [])

    def test_marked_endpoint_tells_what_is_left_out(self, tmp_path):
        _reset_job_for_tests()
        db, client = _edit_client(tmp_path, seed_delete=25)
        for number in range(22):
            _mark(db, tmp_path / f"export{number:02d}.jpg")
        body = client.get("/edit/api/marked").json()
        assert (body["count"], body["left_out"]) == (25, 22)
        library = str(tmp_path / "Test.photoslibrary")
        assert body["sample"] == [
            {"file_name": f"{photo}.jpeg", "library": library} for photo in _IDS[:20]
        ]
        assert body["left_out_sample"] == [f"export{number:02d}.jpg" for number in range(20)]

    def test_status_endpoint(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        r = client.get("/edit/api/status")
        assert r.status_code == 200
        assert r.json()["state"] == "idle"

    def test_run_requires_confirmation(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        r = client.post("/edit/api/run", json={"confirm": False})
        assert r.status_code == 400
        assert r.json()["error"] == "confirmation_required"

    def test_run_spawns_job(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path, seed_delete=1)
        # Patch Thread so no real worker runs; the job state stays "running".
        with patch.object(routes_edit.threading, "Thread") as Thread:
            r = _start(client)
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert "job_id" in body
        Thread.assert_called_once()
        _reset_job_for_tests()

    @pytest.mark.parametrize("change", ["added", "removed", "no digest"])
    def test_run_refuses_other_photos_than_the_page_showed(self, tmp_path, change):
        """A photo that was marked after the page was loaded was deleted too."""
        _reset_job_for_tests()
        db, client = _edit_client(tmp_path, seed_delete=2)
        shown = client.get("/edit/api/marked").json()["digest"]
        if change == "added":
            _mark(db, _in_library(tmp_path, 2))
        elif change == "removed":
            db.delete_image(str(_in_library(tmp_path, 1)))
        body = {"confirm": True} if change == "no digest" else {"confirm": True, "digest": shown}
        with patch.object(routes_edit.threading, "Thread") as thread:
            answer = client.post("/edit/api/run", json=body)
        thread.assert_not_called()
        assert (answer.status_code, answer.json()["error"]) == (409, "marked_changed")
        assert client.get("/edit/api/status").json()["state"] == "idle"
        # A marked file that is left out anyway does not stop the others.
        shown = client.get("/edit/api/marked").json()["digest"]
        _mark(db, tmp_path / "export.jpg")
        assert client.get("/edit/api/marked").json()["digest"] == shown

    def test_run_reports_marks_that_cannot_be_read(self, tmp_path):
        _reset_job_for_tests()
        db, client = _edit_client(tmp_path, seed_delete=1)
        with patch.object(db, "get_images", side_effect=RuntimeError("db exploded")):
            answer = client.post("/edit/api/run", json={"confirm": True, "digest": "x"})
        assert (answer.status_code, answer.json()["error"]) == (500, "db_error")
        assert client.get("/edit/api/status").json()["state"] == "idle"

    def test_run_rejects_overlapping_job(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path, seed_delete=1)
        # First call leaves _JOB in state "running" (Thread mocked out).
        with patch.object(routes_edit.threading, "Thread"):
            first = _start(client)
            assert first.status_code == 200
            second = client.post("/edit/api/run", json={"confirm": True, "digest": "old"})
        assert second.status_code == 400
        assert second.json()["error"] == "job_already_running"
        _reset_job_for_tests()

    def test_run_runner_swallows_worker_exception(self, tmp_path):
        """Exercise the _runner closure body, including the handled-exception path."""
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path, seed_delete=1)
        captured = {}

        def _fake_thread(target=None, name=None, daemon=None):
            captured["target"] = target
            return MagicMock()

        with (
            patch.object(routes_edit.threading, "Thread", side_effect=_fake_thread),
            patch.object(routes_edit, "_run_job", side_effect=RuntimeError("worker boom")),
        ):
            r = _start(client)
            assert r.status_code == 200
            # Run the captured runner: it must swallow the worker exception.
            captured["target"]()
        # And end the job: the next one would be refused for ever.
        job = client.get("/edit/api/status").json()
        assert (job["state"], job["last_error"]) == ("error", "internal_error")
        _reset_job_for_tests()

    def test_drift_endpoint(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        from pyimgtag.cleanup_drift import DriftReport

        report = DriftReport(
            total=4,
            disk_missing=1,
            photos_missing=2,
            dead_paths=["/gone/x.jpg"],
            photos_probe_error="photos_timeout",
        )
        with patch("pyimgtag.cleanup_drift.scan_drift", return_value=report):
            r = client.get("/edit/api/drift")
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 4
        assert body["disk_missing"] == 1
        assert body["photos_missing"] == 2
        assert body["photos_probe_error"] == "photos_timeout"
        assert body["sample"] == ["/gone/x.jpg"]

    def test_prune_drift_requires_confirmation(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        r = client.post("/edit/api/prune-drift", json={"confirm": False})
        assert r.status_code == 400
        assert r.json()["error"] == "confirmation_required"

    def test_prune_drift_spawns_job(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        with patch.object(routes_edit.threading, "Thread") as Thread:
            r = client.post("/edit/api/prune-drift", json={"confirm": True})
        assert r.status_code == 200
        assert r.json()["ok"] is True
        Thread.assert_called_once()
        _reset_job_for_tests()

    def test_prune_drift_rejects_overlapping_job(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        with patch.object(routes_edit.threading, "Thread"):
            first = client.post("/edit/api/prune-drift", json={"confirm": True})
            assert first.status_code == 200
            second = client.post("/edit/api/prune-drift", json={"confirm": True})
        assert second.status_code == 400
        assert second.json()["error"] == "job_already_running"
        _reset_job_for_tests()

    def test_prune_drift_runner_swallows_worker_exception(self, tmp_path):
        _reset_job_for_tests()
        _, client = _edit_client(tmp_path)
        captured = {}

        def _fake_thread(target=None, name=None, daemon=None):
            captured["target"] = target
            return MagicMock()

        with (
            patch.object(routes_edit.threading, "Thread", side_effect=_fake_thread),
            patch.object(
                routes_edit,
                "_run_drift_prune_job",
                side_effect=RuntimeError("worker boom"),
            ),
        ):
            r = client.post("/edit/api/prune-drift", json={"confirm": True})
            assert r.status_code == 200
            captured["target"]()
        _reset_job_for_tests()


class TestEditRouterImportGuard:
    def test_missing_fastapi_raises_importerror(self, tmp_path):
        db = ProgressDB(db_path=tmp_path / "guard.db")
        with patch.dict("sys.modules", {"fastapi": None}):
            with pytest.raises(ImportError, match="fastapi and uvicorn are required"):
                build_edit_router(db)


def test_edit_page_template_markers():
    """Rendered page carries title, design CSS, and no unresolved placeholders."""
    import re

    html = render_edit_html("/edit")
    assert "<title>pyimgtag Edit</title>" in html
    assert ":root{--bg:" in html  # nav_styles (design CSS) injected
    assert '<nav class="nav">' in html  # nav shell injected
    assert not re.findall(r"__[A-Z][A-Z0-9_]+__", html)


# --- the drift scan runs off the event loop (#390) ---------------------------


def _seed_one_image(tmp_path):
    db_path = tmp_path / "progress.db"
    db = ProgressDB(db_path=db_path)
    img = tmp_path / "a.jpg"
    img.write_bytes(b"\x00")
    db.mark_done(img, ImageResult(file_path=str(img), file_name="a.jpg", tags=["x"]))
    db.close()
    return db_path, img


def test_drift_scan_does_not_block_other_requests(tmp_path):
    import threading

    import requests

    from pyimgtag.webapp.unified_app import create_unified_app
    from tests.e2e_support import assert_health_stays_responsive

    db_path, _ = _seed_one_image(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def slow_probe(timeout):
        entered.set()
        release.wait(15.0)
        return set(), None

    with patch("pyimgtag.applescript_writer.fetch_photos_membership", slow_probe):
        response = assert_health_stays_responsive(
            create_unified_app(db_path=db_path),
            lambda base: requests.get(f"{base}/edit/api/drift", timeout=30),
            entered,
            release,
        )
    assert response.status_code == 200
    assert response.json()["total"] == 1


def test_the_web_drift_probe_uses_a_short_timeout(tmp_path):
    seen: list[int] = []

    def probe(timeout):
        seen.append(timeout)
        return set(), "probe timed out"

    db, client = _edit_client(tmp_path, seed_delete=1)
    with patch("pyimgtag.applescript_writer.fetch_photos_membership", probe):
        r = client.get("/edit/api/drift")
    assert r.status_code == 200
    assert seen and all(0 < t <= 60 for t in seen)
    assert seen == [routes_edit.WEB_DRIFT_PROBE_TIMEOUT_SECONDS]
    assert r.json()["photos_probe_error"] == "probe timed out"


def _library_with_lost_files(tmp_path):
    """Originals of a Photos library: one on the disk, one in iCloud, one deleted."""
    paths = [_in_library(tmp_path, number) for number in range(3)]
    paths[0].parent.mkdir(parents=True)
    paths[0].write_bytes(b"x")
    db, client = _edit_client(tmp_path)
    for path in paths:
        db.mark_done(path, ImageResult(str(path), path.name))
    return db, client, [str(path) for path in paths]


@pytest.mark.parametrize(
    ("answer", "counts", "left"),
    [
        ((set(_IDS[:2]), None), (1, 1, 0, 0), [0, 1]),
        ((set(), "timeout"), (0, 0, 2, 2), [0, 1, 2]),
    ],
)
def test_the_page_keeps_photos_that_are_only_in_icloud(tmp_path, answer, counts, left):
    """The panel counts them, and the prune job asks Photos before it deletes one."""
    db, client, paths = _library_with_lost_files(tmp_path)
    timeouts: list[int] = []

    def probe(timeout):
        timeouts.append(timeout)
        return answer

    _reset_job_for_tests()
    with patch("pyimgtag.applescript_writer.fetch_photos_membership", probe):
        panel = client.get("/edit/api/drift").json()
        job = _Job(job_id="icloud", state="running")
        _run_drift_prune_job(db, job)
    assert (
        panel["disk_missing"],
        panel["in_icloud"],
        panel["unreachable"],
        panel["not_confirmed"],
    ) == counts
    assert (job.state, job.ok, job.last_error) == ("done", counts[0], answer[1])
    assert list(db.iter_image_paths()) == [paths[i] for i in left]
    assert timeouts == [routes_edit.WEB_DRIFT_PROBE_TIMEOUT_SECONDS] * 2


def test_the_panel_and_the_prune_job_do_not_ask_photos_at_the_same_time(tmp_path):
    """Two enumerations slow each other down until both hit the time limit."""
    db, client, _paths = _library_with_lost_files(tmp_path)
    asking, most = [], []
    first_is_in = threading.Event()

    def probe(timeout):
        asking.append(1)
        most.append(len(asking))
        first_is_in.set()
        time.sleep(0.3)
        asking.pop()
        return set(), "timeout"

    _reset_job_for_tests()
    job = _Job(job_id="busy", state="running")
    with patch("pyimgtag.applescript_writer.fetch_photos_membership", probe):
        panel = threading.Thread(target=client.get, args=("/edit/api/drift",))
        panel.start()
        assert first_is_in.wait(10)
        _run_drift_prune_job(db, job)
        panel.join(10)
    assert most == [1, 1]
    assert job.state == "done"


def test_the_cli_drift_probe_keeps_its_long_default(tmp_path, monkeypatch):
    import inspect

    from pyimgtag.applescript_writer import fetch_photos_membership
    from pyimgtag.main import main

    default = inspect.signature(fetch_photos_membership).parameters["timeout"].default
    assert default == 1800

    # The CLI path must call the probe with that default, not a short cap.
    calls: list[tuple[tuple, dict]] = []

    def probe(*args, **kwargs):
        calls.append((args, kwargs))
        return set(), None

    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    db_path, _ = _seed_one_image(tmp_path)
    monkeypatch.setattr("pyimgtag.cleanup_drift.fetch_photos_membership", probe)
    assert main(["cleanup-drift", "--db", str(db_path), "--dry-run"]) == 0
    assert calls == [((), {})]


def test_concurrent_drift_scans_run_one_at_a_time(tmp_path):
    import threading
    import time

    import requests

    from pyimgtag.webapp.server_thread import DashboardServer
    from pyimgtag.webapp.unified_app import create_unified_app
    from tests.e2e_support import free_port

    db_path, _ = _seed_one_image(tmp_path)
    active = 0
    peak = 0
    guard = threading.Lock()

    def probe(timeout):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.3)
        with guard:
            active -= 1
        return set(), None

    server = DashboardServer(create_unified_app(db_path=db_path), port=free_port())
    assert server.start(ready_timeout=15.0)
    try:
        with patch("pyimgtag.applescript_writer.fetch_photos_membership", probe):
            results: list[int] = []
            threads = [
                threading.Thread(
                    target=lambda: results.append(
                        requests.get(f"{server.url}/edit/api/drift", timeout=30).status_code
                    )
                )
                for _ in range(3)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
    finally:
        server.stop()
    assert results == [200, 200, 200]
    assert peak == 1
