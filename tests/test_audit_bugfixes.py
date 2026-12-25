"""Regression tests for bugs uncovered during the full codebase & docs audit."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from pyimgtag.applescript_writer import _build_album_applescript, write_to_photos
from pyimgtag.commands.events import _apply_export
from pyimgtag.commands.faces import _write_person_keywords
from pyimgtag.commands.immich import build_plan
from pyimgtag.commands.run import _finalize_result, _rating_for
from pyimgtag.dedup_groups import RAW_EXTENSIONS, _fsync_dir
from pyimgtag.events import PhotoPoint, detect_events
from pyimgtag.geocoder import ReverseGeocoder
from pyimgtag.immich import ImmichClient, match_asset
from pyimgtag.main import build_parser
from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.ollama_client import prepare_image_b64
from pyimgtag.progress_db import ProgressDB
from pyimgtag.run_session import RunSession
from pyimgtag.scanner import partition_media
from pyimgtag.service_units import render_systemd_unit


def test_album_applescript_uses_the_item_not_undefined_found():
    script = _build_album_applescript("Portugal 2026", ["IMG_0001.JPG", "ABCD-1234.HEIC"])
    assert "found is not missing value" not in script
    assert "if theItem is not missing value then set end of matches to theItem" in script
    assert "set theItem to missing value" in script
    assert "try" in script


def test_write_to_photos_append_preserves_score_when_not_writing_score():
    with (
        patch("pyimgtag.applescript_writer._IS_MACOS", True),
        patch("pyimgtag.applescript_writer._use_photoscript", return_value=False),
        patch(
            "pyimgtag.applescript_writer.read_keywords_from_photos",
            return_value=["beach", "score:8"],
        ),
        patch("pyimgtag.applescript_writer._write_via_osascript", return_value=None) as mock_write,
    ):
        err = write_to_photos("/photos/img.jpg", ["sunset"], "desc", mode="append")
    assert err is None
    called_tags = mock_write.call_args[0][1]
    assert "score:8" in called_tags
    assert "sunset" in called_tags


def test_events_apply_export_honors_dry_run(tmp_path):
    photo = tmp_path / "p1.jpg"
    photo.write_bytes(b"jpg")
    export_dir = tmp_path / "albums"
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.mark_done(
            photo,
            ImageResult(
                file_path=str(photo),
                file_name="p1.jpg",
                tags=["beach"],
                image_date="2026-06-01 12:00:00",
            ),
        )
        events = [
            {
                "id": 1,
                "name": "Lisbon",
                "started_at": "2026-06-01T12:00:00",
                "ended_at": "2026-06-01T12:00:00",
            }
        ]
        with patch.object(db, "event_paths", return_value=[str(photo)]):
            args = argparse.Namespace(export_dir=str(export_dir), copy=False, dry_run=True)
            rc = _apply_export(args, db, events)
    assert rc == 0
    assert not export_dir.exists()


def test_run_finalize_persists_phash_before_mark_done(tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"abc")
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        res = ImageResult(file_path=str(photo), file_name="a.jpg", tags=["cat"])
        args = argparse.Namespace(
            write_back=False,
            dry_run=False,
            write_exif=False,
            sidecar_only=False,
            jsonl_stdout=False,
            verbose=False,
            limit=None,
        )
        stats = {
            "scanned": 1,
            "processed": 0,
            "skipped_date": 0,
            "skipped_no_gps": 0,
            "skipped_no_local": 0,
            "skipped_cached": 0,
            "skipped_existing": 0,
            "skipped_dedup": 0,
            "skipped_tagged": 0,
        }
        _finalize_result(
            res,
            photo,
            args,
            db,
            {str(photo): "deadbeef01234567"},
            [],
            stats,
        )
        row = db._conn.execute(
            "SELECT phash FROM processed_images WHERE file_path = ?", (str(photo),)
        ).fetchone()
    assert row is not None and row[0] == "deadbeef01234567"


def test_mark_done_preserves_width_height_phash_and_cached_video_metadata(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"mp4")
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.mark_done(
            clip,
            ImageResult(
                file_path=str(clip),
                file_name="clip.mp4",
                tags=["surfing"],
                phash="0123456789abcdef",
                media_type="video",
                duration_sec=12.5,
            ),
        )
        db._conn.execute(
            "UPDATE processed_images SET width = 1920, height = 1080 WHERE file_path = ?",
            (str(clip),),
        )
        db._conn.commit()

        # Re-saving without phash must not wipe width, height, or phash.
        db.mark_done(
            clip,
            ImageResult(
                file_path=str(clip),
                file_name="clip.mp4",
                tags=["surfing", "ocean"],
                phash=None,
                media_type="video",
                duration_sec=12.5,
            ),
        )
        row = db._conn.execute(
            "SELECT width, height, phash, media_type, duration_sec "
            "FROM processed_images WHERE file_path = ?",
            (str(clip),),
        ).fetchone()
        assert row == (1920, 1080, "0123456789abcdef", "video", 12.5)

        cached = db.get_cached_result(clip)
        assert cached is not None
        assert cached.media_type == "video"
        assert cached.duration_sec == 12.5
        assert cached.phash == "0123456789abcdef"


def test_get_image_includes_location_and_date_and_known_path_includes_embeddings(tmp_path):
    import numpy as np

    photo = tmp_path / "p.jpg"
    photo.write_bytes(b"jpg")
    indexed_only = tmp_path / "indexed.jpg"
    indexed_only.write_bytes(b"jpg")

    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.mark_done(
            photo,
            ImageResult(
                file_path=str(photo),
                file_name="p.jpg",
                tags=["bridge"],
                nearest_city="Lisbon",
                nearest_region="Lisboa",
                nearest_country="Portugal",
                image_date="2026-05-01 10:00:00",
            ),
        )
        row = db.get_image(str(photo))
        assert row is not None
        assert row["nearest_city"] == "Lisbon"
        assert row["nearest_region"] == "Lisboa"
        assert row["nearest_country"] == "Portugal"
        assert row["image_date"] == "2026-05-01 10:00:00"

        db.upsert_embedding(indexed_only, "clip-test", np.ones(4, dtype=np.float32))
        assert db.get_known_file_path(str(indexed_only)) == str(indexed_only)


def test_faces_apply_hierarchical_strips_person_prefix():
    args = argparse.Namespace(sidecar_only=True, hierarchical_keywords=True)
    with patch("pyimgtag.exif_writer.write_xmp_sidecar", return_value=None) as mock_write:
        err = _write_person_keywords("/photos/a.jpg", ["person:Alice"], args)
    assert err is None
    assert mock_write.call_args.kwargs["hierarchical"] == ["People|Alice"]


def test_immich_naive_datetime_widens_window_and_missing_id_unmatched():
    client = ImmichClient("http://immich.local", "secret")
    captured: list[dict] = []

    def fake_request(method, path, payload=None):
        captured.append(payload or {})
        return {"assets": {"items": []}}

    client._request = fake_request  # type: ignore[method-assign]
    naive = datetime(2026, 6, 1, 12, 0, 0)
    client.search_by_filename("IMG_1.JPG", naive)
    taken = captured[0]["filter"]["takenAt"]
    assert taken["gte"] == "2026-05-31T21:00:00Z"
    assert taken["lte"] == "2026-06-02T03:00:00Z"

    # Candidate lacking id must not produce asset_id="None".
    m = match_asset(
        "IMG_1.JPG",
        naive,
        [{"originalFileName": "IMG_1.JPG", "localDateTime": "2026-06-01T12:00:00Z"}],
    )
    assert not m.matched and m.asset_id is None

    # Undated photo should not trigger an HTTP search in build_plan.
    mock_client = MagicMock()
    plan = build_plan(
        [{"file_path": "/a.jpg", "file_name": "a.jpg", "image_date": None}],
        mock_client,
    )
    mock_client.search_by_filename.assert_not_called()
    assert len(plan.unmatched) == 1


def test_partition_media_scopes_live_photo_sidecars_to_same_directory(tmp_path):
    d1 = tmp_path / "trip1"
    d2 = tmp_path / "trip2"
    d1.mkdir()
    d2.mkdir()
    p1 = d1 / "IMG_0001.HEIC"
    v_sidecar = d1 / "IMG_0001.MOV"
    v_other = d2 / "IMG_0001.MOV"
    images, videos = partition_media([p1, v_sidecar, v_other])
    assert images == [p1]
    assert videos == [v_other]


def test_dedup_raw_extensions_include_cr3_and_fsync_dir_ignores_oserror(tmp_path):
    assert "cr3" in RAW_EXTENSIONS
    with patch("os.open", side_effect=OSError("EINVAL")):
        _fsync_dir(tmp_path)  # must not raise


def test_judge_db_sorts_untagged_photos_deterministically(tmp_path):
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.save_judge_result(
            JudgeResult(
                file_path="/z.jpg",
                file_name="z.jpg",
                scores=JudgeScores(score=8, reason="great"),
                weighted_score=8,
                core_score=8,
                visible_score=8,
            )
        )
        db.save_judge_result(
            JudgeResult(
                file_path="/a.jpg",
                file_name="a.jpg",
                scores=JudgeScores(score=8, reason="great"),
                weighted_score=8,
                core_score=8,
                visible_score=8,
            )
        )
        res = db.query_judge_results(sort="path_asc")
    assert [r["file_path"] for r in res["items"]] == ["/a.jpg", "/z.jpg"]


def test_search_db_limit_zero_and_mixed_dimensions(tmp_path):
    from pathlib import Path

    import numpy as np

    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.upsert_embedding(Path("/a.jpg"), "m2", np.array([1.0, 0.0], dtype=np.float32))
        db.upsert_embedding(Path("/b.jpg"), "m3", np.array([1.0, 0.0, 0.0], dtype=np.float32))
        assert db.search_similar(np.array([1.0, 0.0], dtype=np.float32), limit=0) == []
        hits = db.search_similar(np.array([1.0, 0.0], dtype=np.float32), limit=5)
        assert [p for p, _ in hits] == ["/a.jpg"]


def test_events_do_not_merge_distant_cities_across_gpsless_photo():
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 6, 1, 11, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    paris = PhotoPoint("/1.jpg", t0, lat=48.8566, lon=2.3522)
    no_gps = PhotoPoint("/2.jpg", t1, lat=None, lon=None)
    london = PhotoPoint("/3.jpg", t2, lat=51.5074, lon=-0.1278)
    events, _ = detect_events([paris, no_gps, london])
    assert len(events) == 2


def test_geocoder_handles_null_address(tmp_path):
    geo = ReverseGeocoder(cache_dir=tmp_path)
    resp = MagicMock()
    resp.json.return_value = {"address": None}
    resp.raise_for_status.return_value = None
    with patch.object(geo._session, "get", return_value=resp):
        res = geo.resolve(10.0, 20.0)
    assert res.error is None
    assert res.nearest_city is None


def test_prepare_image_b64_handles_extreme_panorama_aspect_ratio(tmp_path):
    from PIL import Image

    pano = tmp_path / "pano.jpg"
    Image.new("RGB", (5000, 1)).save(pano, format="JPEG")
    encoded = prepare_image_b64(str(pano), max_dim=1280)
    assert isinstance(encoded, str) and len(encoded) > 0


def test_map_db_timeline_normalizes_exiftool_colon_dates(tmp_path):
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        p = tmp_path / "x.jpg"
        p.write_bytes(b"x")
        db.mark_done(
            p,
            ImageResult(
                file_path=str(p),
                file_name="x.jpg",
                tags=["park"],
                image_date="2024:03:17 12:00:00",
            ),
        )
        months = db.timeline_months()
        days = db.timeline_days("2024-03")
    assert [m["period"] for m in months] == ["2024-03"]
    assert [d["period"] for d in days] == ["2024-03-17"]


def test_face_db_get_faces_by_uuid_excludes_ignored(tmp_path):
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        fid1 = db.insert_face("/lib/UUID1.jpg", FaceDetection("/lib/UUID1.jpg", 0, 0, 10, 10, 0.9))
        fid2 = db.insert_face(
            "/lib/UUID1.jpg", FaceDetection("/lib/UUID1.jpg", 20, 20, 10, 10, 0.9)
        )
        db.ignore_face(fid2)
        rows = db.get_faces_by_uuid("UUID1")
    assert [r["id"] for r in rows] == [fid1]


def test_systemd_unit_escapes_percent_and_rejects_newlines():
    unit = render_systemd_unit(["/py", "-m", "pyimgtag", "watch", "--input-dir", "/pics/100%"])
    assert '"/pics/100%%"' in unit
    with pytest.raises(ValueError, match="newlines"):
        render_systemd_unit(["/py", "bad\nExecStart=/bin/sh"])


def test_cli_flags_write_rating_and_faces_ui_no_browser(tmp_path):
    parser = build_parser()
    run_args = parser.parse_args(["run", "--input-dir", str(tmp_path), "--write-rating"])
    assert run_args.write_rating is True
    faces_args = parser.parse_args(["faces", "ui", "--no-browser"])
    assert faces_args.no_browser is True

    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.save_judge_result(
            JudgeResult(
                file_path="/p.jpg",
                file_name="p.jpg",
                scores=JudgeScores(score=8, reason="nice"),
                weighted_score=8,
                core_score=8,
                visible_score=8,
            )
        )
        res = ImageResult(file_path="/p.jpg", file_name="p.jpg")
        assert _rating_for(res, run_args, db) == 4


def test_run_session_mark_running_does_not_clobber_pausing():
    s = RunSession(command="run")
    s.request_pause()
    s.mark_running()
    assert s.snapshot()["state"] == "pausing"


def test_mcp_valid_event_id_rejects_bool():
    from pyimgtag.mcp_server import _valid_event_id

    assert _valid_event_id(True) is False
    assert _valid_event_id(1) is True


def test_webapp_xss_and_cleanup_validation(tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.webapp.routes_map import render_map_html
    from pyimgtag.webapp.unified_app import create_unified_app

    with patch.dict("os.environ", {"PYIMGTAG_MAP_TILES_ATTRIBUTION": '<img src=x onerror="1">'}):
        html_out = render_map_html()
    assert "<img src=x" not in html_out
    assert "lt;img" in html_out

    app = create_unified_app(db_path=str(tmp_path / "test.db"))
    client = TestClient(app)
    resp = client.patch(
        "/review/api/images/cleanup",
        json={"file_path": "/nope.jpg", "cleanup_class": "bogus"},
    )
    assert resp.status_code == 422

    # Null event name must return 400, not rename to "None".
    ev_resp = client.post("/events/api/events/1/name", json={"name": None})
    assert ev_resp.status_code == 400
