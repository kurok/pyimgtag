"""Tests for the post-audit security, performance, reliability, and UX improvements."""

from __future__ import annotations

import pytest


def test_unified_app_blocks_dns_rebinding_and_cross_origin_csrf(tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.webapp.unified_app import create_unified_app

    app = create_unified_app(db_path=tmp_path / "test.db")
    with TestClient(app) as client:
        # Normal loopback/testserver GET succeeds.
        assert client.get("/health").status_code == 200

        # DNS rebinding: non-loopback Host header rejected.
        bad_host = client.get("/health", headers={"Host": "evil.example.com:8770"})
        assert bad_host.status_code == 403
        assert bad_host.json()["error"] == "host_not_allowed"

        # Cross-site fetch metadata rejected on state-mutating request.
        cross_site = client.post(
            "/dedup/api/apply",
            json={"group_ids": [], "move_to": str(tmp_path / "q")},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert cross_site.status_code == 403
        assert cross_site.json()["error"] == "cross_site_request_blocked"

        # Mismatched Origin header rejected on state-mutating request.
        cross_origin = client.post(
            "/dedup/api/apply",
            json={"group_ids": [], "move_to": str(tmp_path / "q")},
            headers={"Origin": "https://evil.example.com"},
        )
        assert cross_origin.status_code == 403
        assert cross_origin.json()["error"] == "cross_origin_request_blocked"

        # Matching Origin header allowed through to route validation.
        same_origin = client.post(
            "/dedup/api/apply",
            json={"group_ids": [], "move_to": str(tmp_path / "q")},
            headers={"Origin": "http://testserver"},
        )
        assert same_origin.status_code == 400
        assert same_origin.json()["error"] == "no_groups_selected"


def test_dedup_apply_rejects_relative_root_and_overlapping_quarantine(tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.progress_db import ProgressDB
    from pyimgtag.webapp.unified_app import create_unified_app

    db_path = tmp_path / "test.db"
    photos = tmp_path / "photos"
    photos.mkdir()
    a = photos / "a.jpg"
    b = photos / "b.jpg"
    a.write_bytes(b"aaaa")
    b.write_bytes(b"bb")

    from pyimgtag.models import ImageResult

    with ProgressDB(db_path=db_path) as db:
        db.mark_done(a, ImageResult(file_path=str(a), file_name="a.jpg", phash="0" * 16))
        db.mark_done(b, ImageResult(file_path=str(b), file_name="b.jpg", phash="0" * 16))
        db.replace_unresolved_dedup_groups([("duplicate", [str(a), str(b)])], 5)
        group_id = db.list_dedup_groups()[0]["id"]

    app = create_unified_app(db_path=db_path)
    with TestClient(app) as client:
        # Relative path rejected
        r_rel = client.post(
            "/dedup/api/apply", json={"group_ids": [group_id], "move_to": "relative/q"}
        )
        assert r_rel.status_code == 400
        assert r_rel.json()["error"] == "move_to_must_be_absolute"

        # Root directory rejected
        r_root = client.post(
            "/dedup/api/apply", json={"group_ids": [group_id], "move_to": str(tmp_path.anchor)}
        )
        assert r_root.status_code == 400
        assert r_root.json()["error"] == "move_to_cannot_be_root"

        # Same directory as photo rejected without moving file
        r_overlap = client.post(
            "/dedup/api/apply",
            json={"group_ids": [group_id], "move_to": str(photos)},
        )
        assert r_overlap.status_code == 200
        body = r_overlap.json()
        assert body["ok"] is False
        assert body["moved"] == 0
        assert a.exists() and b.exists()


def test_delete_image_and_rows_cascade_to_satellite_tables(tmp_path):
    import numpy as np

    from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
    from pyimgtag.progress_db import ProgressDB

    p1 = tmp_path / "p1.jpg"
    p2 = tmp_path / "p2.jpg"
    p1.write_bytes(b"111")
    p2.write_bytes(b"222")

    with ProgressDB(db_path=tmp_path / "test.db") as db:
        for p in (p1, p2):
            db.mark_done(p, ImageResult(file_path=str(p), file_name=p.name, tags=["sky"]))
            db.save_judge_result(
                JudgeResult(
                    file_path=str(p),
                    file_name=p.name,
                    scores=JudgeScores(score=8, reason="good"),
                    weighted_score=8,
                    core_score=8,
                    visible_score=8,
                )
            )
            db.upsert_embedding(p, "clip", np.ones(4, dtype=np.float32))
            db.insert_face(str(p), FaceDetection(str(p), 0, 0, 10, 10, 0.9))
            db.mark_face_scanned(str(p))
        db.replace_unresolved_dedup_groups([("duplicate", [str(p1), str(p2)])], 5)

        assert db.delete_image(str(p1)) is True
        assert db.get_judge_result(str(p1)) is None
        assert db.get_embedding(p1) is None
        assert db.get_faces_for_image(str(p1)) == []
        assert db.is_face_scanned(str(p1)) is False
        assert db.get_judge_result(str(p2)) is not None

        assert db.delete_image_rows([str(p2)]) == 1
        assert db.get_judge_result(str(p2)) is None
        assert db.get_embedding(p2) is None
        assert db.get_faces_for_image(str(p2)) == []
        assert db.is_face_scanned(str(p2)) is False


def test_run_pipeline_respects_remaining_budget_without_overshoot():
    import time

    from pyimgtag.concurrent_pipeline import run_pipeline

    called: list[int] = []
    processed = 0

    def _prepare(x: int) -> int:
        called.append(x)
        time.sleep(0.02)
        return x

    def _finalize(_seq: int, _x: int, _res: int) -> None:
        nonlocal processed
        processed += 1

    run_pipeline(
        range(20),
        _prepare,
        _finalize,
        jobs=8,
        should_stop=lambda: processed >= 3,
        remaining_budget=lambda: max(0, 3 - processed),
    )
    assert processed == 3
    assert len(called) == 3


def test_applescript_bulk_membership_and_nul_escaping():
    from unittest.mock import patch

    from pyimgtag.applescript_writer import (
        _build_membership_applescript,
        _escape_applescript_string,
        read_keywords_from_photos,
    )

    script = _build_membership_applescript()
    assert "id of every media item" in script
    assert "filename of every media item" in script
    assert "text item delimiters" in script
    assert "\x00" not in _escape_applescript_string("a\x00b")

    # photoscript returning None falls back to osascript in read_keywords_from_photos.
    with (
        patch("pyimgtag.applescript_writer._IS_MACOS", True),
        patch("pyimgtag.applescript_writer._use_photoscript", return_value=True),
        patch("pyimgtag.applescript_writer._read_via_photoscript", return_value=None),
        patch("pyimgtag.applescript_writer._read_via_osascript", return_value=["beach"]),
    ):
        assert read_keywords_from_photos("/dir/IMG_1234.JPG") == ["beach"]


def test_update_check_negative_caching_and_about_single_refresh(tmp_path):
    from unittest.mock import patch

    from pyimgtag import update_check

    update_check.reset_cache()
    calls = 0

    def _fail():
        nonlocal calls
        calls += 1
        return None

    try:
        with patch.object(update_check, "_fetch_latest_pypi", side_effect=_fail):
            assert update_check.latest_pypi_version(now=100.0) is None
            assert update_check.latest_pypi_version(now=150.0) is None
            assert calls == 1  # negative-cached for 5 minutes
            assert update_check.latest_pypi_version(now=500.0) is None
            assert calls == 2
    finally:
        update_check.reset_cache()


def test_search_route_rejects_whitespace_query(tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.webapp.unified_app import create_unified_app

    app = create_unified_app(db_path=tmp_path / "test.db")
    with TestClient(app) as client:
        r = client.get("/search/api/search?q=%20%20%20")
        assert r.status_code == 400


def test_prepare_image_b64_applies_exif_orientation(tmp_path):
    import base64
    import io

    from PIL import Image

    from pyimgtag.ollama_client import prepare_image_b64

    # Create a 200x100 landscape image tagged with EXIF Orientation=6 (90° CW -> 100x200 portrait).
    img = Image.new("RGB", (200, 100), color=(255, 0, 0))
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation = Rotate 90 CW
    p = tmp_path / "rotated.jpg"
    img.save(p, format="JPEG", exif=exif)

    raw_bytes = base64.b64decode(prepare_image_b64(str(p), max_dim=1280))
    with Image.open(io.BytesIO(raw_bytes)) as decoded:
        assert decoded.size == (100, 200)


def test_events_list_includes_cover_without_extra_queries(tmp_path):
    from pyimgtag.progress_db import ProgressDB

    a = str(tmp_path / "a.jpg")
    b = str(tmp_path / "b.jpg")
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.reconcile_events(
            [
                {
                    "members": [b, a],
                    "started_at": "2026-06-01T10:00:00",
                    "ended_at": "2026-06-01T11:00:00",
                    "place": "Lisbon",
                    "trip": None,
                    "fallback_name": "Lisbon — June 2026",
                }
            ]
        )
        events = db.list_events()
    assert len(events) == 1
    assert events[0]["cover"] == a


def test_disk_cache_atomic_unique_tmp_and_roundtrip(tmp_path):
    from pyimgtag.cache import DiskCache

    cache_file = tmp_path / "geo.json"
    c = DiskCache(cache_file)
    c.set("k1", {"city": "Zürich"})
    assert not list(tmp_path.glob("*.tmp"))
    c2 = DiskCache(cache_file)
    assert c2.get("k1") == {"city": "Zürich"}


def test_immich_client_context_manager_and_batch_chunking():
    from unittest.mock import MagicMock

    from pyimgtag.immich import ImmichClient

    fake_session = MagicMock()
    resp = MagicMock(status_code=200, content=b"{}")
    resp.json.return_value = {}
    fake_session.request.return_value = resp

    with ImmichClient("http://immich.local", "secret", session=fake_session) as client:
        client.tag_assets(["t1"], [f"id-{i}" for i in range(1200)])
        client.set_favorite([f"id-{i}" for i in range(1200)])

    # 1200 assets split into 3 chunks of <= 500 each for both tag_assets and set_favorite.
    assert fake_session.request.call_count == 6


def test_anthropic_extract_text_skips_thinking_block():
    from pyimgtag.cloud_clients import AnthropicClient

    client = AnthropicClient(api_key="test-key")
    payload = {
        "content": [
            {"type": "thinking", "thinking": "hmm..."},
            {"type": "text", "text": '{"tags": ["sunset"]}'},
        ]
    }
    assert client._extract_text(payload) == '{"tags": ["sunset"]}'
    client.close()


def test_insights_empty_histogram_and_run_session_stop_requested():
    from pyimgtag.insights_report import _histogram
    from pyimgtag.run_session import RunSession

    assert 'class="hist"' in _histogram({})
    s = RunSession(command="run")
    assert s.snapshot()["stop_requested"] is False
    s.request_stop()
    assert s.snapshot()["stop_requested"] is True


def test_review_thumbnail_applies_exif_orientation_and_map_attribution_not_double_escaped(tmp_path):
    import io

    from PIL import Image

    from pyimgtag.webapp.routes_map import render_map_html
    from pyimgtag.webapp.routes_review import _make_thumbnail

    # Landscape 200x100 raw image with EXIF Orientation=6 (Rotate 90° CW -> portrait 100x200).
    img = Image.new("RGB", (200, 100), color=(40, 120, 200))
    exif = Image.Exif()
    exif[0x0112] = 6
    p = tmp_path / "rot6.jpg"
    img.save(p, format="JPEG", exif=exif)

    thumb_bytes = _make_thumbnail(str(p), 120)
    assert thumb_bytes is not None
    with Image.open(io.BytesIO(thumb_bytes)) as thumb:
        w, h = thumb.size
    assert h > w, f"Expected upright portrait thumbnail, got {w}x{h}"

    map_html = render_map_html("/map")
    assert (
        "\\u00a9 OpenStreetMap contributors" in map_html
        or "© OpenStreetMap contributors" in map_html
    )
    assert "&amp;copy;" not in map_html
