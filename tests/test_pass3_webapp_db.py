"""Regression tests for pass-3 webapp and database bug fixes."""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import patch

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from pyimgtag import run_registry  # noqa: E402
from pyimgtag.db.dedup_db import ACTION_MOVE  # noqa: E402
from pyimgtag.models import ImageResult  # noqa: E402
from pyimgtag.progress_db import ProgressDB  # noqa: E402
from pyimgtag.webapp.dashboard_server import create_app as create_dashboard_app  # noqa: E402
from pyimgtag.webapp.routes_dedup import _validate_move_to, build_dedup_router  # noqa: E402
from pyimgtag.webapp.routes_edit import (  # noqa: E402
    _Job,
    _reset_job_for_tests,
    _run_drift_prune_job,
    render_edit_html,
)
from pyimgtag.webapp.routes_faces import build_faces_router, render_faces_html  # noqa: E402
from pyimgtag.webapp.routes_judge import render_judge_html  # noqa: E402
from pyimgtag.webapp.routes_map import render_map_html  # noqa: E402
from pyimgtag.webapp.routes_review import build_review_router, render_review_html  # noqa: E402
from pyimgtag.webapp.routes_search import build_search_router, render_search_html  # noqa: E402
from pyimgtag.webapp.routes_timeline import render_timeline_html  # noqa: E402
from pyimgtag.webapp.server_thread import DashboardServer  # noqa: E402

_OVERFLOW_INT = 1 << 63
_UNDERFLOW_INT = -(1 << 63) - 1


def _seed_image(db: ProgressDB, path: Path, **kwargs) -> str:
    db.mark_done(
        path,
        ImageResult(
            file_path=str(path),
            file_name=path.name,
            tags=kwargs.pop("tags", ["t"]),
            processing_status="ok",
            **kwargs,
        ),
    )
    return str(path)


# --- 1. ImageDB.query_images offset + _delete_satellite_rows -----------------


def test_query_images_offset_with_and_without_limit(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        for i in range(5):
            _seed_image(db, tmp_path / f"img_{i}.jpg")

        page = db.query_images(sort="path_asc", limit=2, offset=2)
        assert [r["file_name"] for r in page] == ["img_2.jpg", "img_3.jpg"]

        tail = db.query_images(sort="path_asc", limit=None, offset=3)
        assert [r["file_name"] for r in tail] == ["img_3.jpg", "img_4.jpg"]

        clamped_neg = db.query_images(sort="path_asc", limit=2, offset=-5)
        assert [r["file_name"] for r in clamped_neg] == ["img_0.jpg", "img_1.jpg"]

        past_end = db.query_images(sort="path_asc", limit=None, offset=99)
        assert past_end == []


def test_delete_image_preserves_partially_acted_dedup_group(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        a = _seed_image(db, tmp_path / "a.jpg", phash="ffffffffffffffff")
        b = _seed_image(db, tmp_path / "b.jpg", phash="fffffffffffffff0")
        c = _seed_image(db, tmp_path / "c.jpg", phash="0000000000000000")
        d = _seed_image(db, tmp_path / "d.jpg", phash="0000000000000001")
        db.replace_unresolved_dedup_groups([("duplicate", [a, b]), ("duplicate", [c, d])], 5)
        groups = db.list_dedup_groups()
        acted_group = next(g for g in groups if a in {m["file_path"] for m in g["members"]})
        unacted_group = next(g for g in groups if c in {m["file_path"] for m in g["members"]})

        # Simulate partial quarantine: member a is quarantined, then b is deleted.
        db.record_dedup_action(acted_group["id"], a, ACTION_MOVE, str(tmp_path / "q" / "a.jpg"))
        db.delete_image(b)

        # Deleting c leaves unacted_group with <2 unacted members, so it is pruned.
        db.delete_image(c)

        preserved = db.get_dedup_group(acted_group["id"])
        assert preserved is not None
        assert [m["file_path"] for m in preserved["members"]] == [a]
        assert preserved["members"][0]["action"] == ACTION_MOVE
        assert db.get_dedup_group(unacted_group["id"]) is None


# --- 2. FaceDB.confirm_persons chunking -------------------------------------


def test_confirm_persons_handles_more_than_500_ids(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        ids = [db.create_person(label=f"P{i}", confirmed=False, trusted=False) for i in range(600)]
        updated = db.confirm_persons(ids)
        assert updated == 600
        persons = db.get_persons()
        assert len(persons) == 600
        assert all(p.confirmed and p.trusted for p in persons)


def test_confirm_persons_handles_over_1000_ids_with_unknown(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        real_ids = [db.create_person(label=f"P{i}") for i in range(520)]
        ids = real_ids + list(range(100_000, 100_600))
        assert db.confirm_persons(ids) == 520


# --- 3. MapDB cluster bounds & invalid EXIF sentinel dates ------------------


def test_map_clusters_return_member_bounds(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        _seed_image(db, tmp_path / "a.jpg", gps_lat=10.2, gps_lon=20.4)
        _seed_image(db, tmp_path / "b.jpg", gps_lat=12.8, gps_lon=24.6)
        (cluster,) = db.map_clusters(zoom=1)
        assert cluster["count"] == 2
        assert cluster["lat"] == pytest.approx(11.5)
        assert cluster["lon"] == pytest.approx(22.5)
        assert cluster["min_lat"] == pytest.approx(10.2)
        assert cluster["max_lat"] == pytest.approx(12.8)
        assert cluster["min_lon"] == pytest.approx(20.4)
        assert cluster["max_lon"] == pytest.approx(24.6)


def test_timeline_filters_invalid_sentinel_exif_dates(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        _seed_image(db, tmp_path / "ok_iso.jpg", image_date="2024-03-17T10:00:00")
        _seed_image(db, tmp_path / "ok_exif.jpg", image_date="2024:03:18 11:00:00")
        _seed_image(db, tmp_path / "zero_all.jpg", image_date="0000:00:00 00:00:00")
        _seed_image(db, tmp_path / "zero_iso.jpg", image_date="0000-00-00")
        _seed_image(db, tmp_path / "zero_year.jpg", image_date="0000-05-10")
        _seed_image(db, tmp_path / "bad_month_00.jpg", image_date="2024-00-10")
        _seed_image(db, tmp_path / "bad_month_13.jpg", image_date="2024-13-10")
        _seed_image(db, tmp_path / "bad_day_00.jpg", image_date="2024-03-00")
        _seed_image(db, tmp_path / "bad_day_32.jpg", image_date="2024-03-32")
        _seed_image(db, tmp_path / "garbage.jpg", image_date="abcd-ef-gh")

        assert [(m["period"], m["count"]) for m in db.timeline_months()] == [("2024-03", 2)]
        assert [(d["period"], d["count"]) for d in db.timeline_days("2024-03")] == [
            ("2024-03-17", 1),
            ("2024-03-18", 1),
        ]
        assert db.timeline_days("0000-00") == []


# --- 4. SQLite int64 bounds, NUL in move_to, routes_search HTML -------------


@pytest.mark.parametrize("bad_id", [_OVERFLOW_INT, _UNDERFLOW_INT])
def test_faces_routes_reject_out_of_range_ids(tmp_path, bad_id):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        app = FastAPI()
        app.include_router(build_faces_router(db, api_base="/faces"), prefix="/faces")
        client = TestClient(app)

        assert client.get(f"/faces/persons/{bad_id}").status_code == 422
        assert client.get(f"/faces/api/persons/{bad_id}").status_code == 422
        assert client.get(f"/faces/api/persons/{bad_id}/faces").status_code == 422
        assert client.get(f"/faces/api/persons/{bad_id}/candidates").status_code == 422
        assert client.get(f"/faces/api/faces/{bad_id}/preview").status_code == 422
        assert (
            client.post(f"/faces/api/persons/{bad_id}/label", json={"label": "X"}).status_code
            == 422
        )
        assert client.post(f"/faces/api/persons/{bad_id}/merge/1").status_code == 422
        assert client.post(f"/faces/api/persons/1/merge/{bad_id}").status_code == 422
        delete_resp = client.delete(f"/faces/api/persons/{bad_id}")
        assert delete_resp.status_code == 422
        assert client.post(f"/faces/api/persons/{bad_id}/confirm").status_code == 422
        assert client.post(f"/faces/api/faces/{bad_id}/ignore").status_code == 422
        assert client.post(f"/faces/api/faces/{bad_id}/restore").status_code == 422
        assert client.post(f"/faces/api/faces/{bad_id}/unassign").status_code == 422
        assert (
            client.post(
                "/faces/api/persons/confirm-batch", json={"person_ids": [bad_id]}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/faces/api/persons/delete-batch", json={"person_ids": [bad_id]}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/faces/api/faces/assign-batch", json={"face_ids": [bad_id], "person_id": 1}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/faces/api/faces/assign-batch", json={"face_ids": [1], "person_id": bad_id}
            ).status_code
            == 422
        )


def test_dedup_routes_reject_out_of_range_ids_and_nul_move_to(tmp_path):
    assert _validate_move_to("/tmp/quarantine\x00evil") == "move_to_invalid_character"

    with ProgressDB(db_path=tmp_path / "p.db") as db:
        app = FastAPI()
        app.include_router(build_dedup_router(db, api_base="/dedup"), prefix="/dedup")
        client = TestClient(app)

        r_apply = client.post(
            "/dedup/api/apply", json={"group_ids": [_OVERFLOW_INT], "move_to": str(tmp_path / "q")}
        )
        assert r_apply.status_code == 422
        r_undo = client.post("/dedup/api/undo", json={"group_id": _OVERFLOW_INT})
        assert r_undo.status_code == 422
        r_nul = client.post(
            "/dedup/api/apply",
            json={"group_ids": [1], "move_to": str(tmp_path / "q") + "\x00bad"},
        )
        assert r_nul.status_code == 400
        assert r_nul.json()["error"] == "move_to_invalid_character"


def test_search_routes_reject_out_of_range_min_score_and_use_api_fetch(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        app = FastAPI()
        app.include_router(build_search_router(db, api_base="/search"), prefix="/search")
        client = TestClient(app)
        assert client.get(f"/search/api/search?q=cat&min_score={_OVERFLOW_INT}").status_code == 422
        assert client.get(f"/search/api/search?q=cat&min_score={_UNDERFLOW_INT}").status_code == 422

    html = render_search_html("/search")
    assert "apiFetch(API + '/api/search?" in html
    assert 'id="f-min-score" type="number" min="1" max="10" step="1"' in html
    assert 'id="f-top" type="number" min="1" max="200" step="1" value="30"' in html


# --- 5. Security middleware, bootstrap remote bind, DashboardServer.url -----


def test_standalone_dashboard_app_enforces_local_security_middleware(monkeypatch):
    monkeypatch.delenv("PYIMGTAG_ALLOW_REMOTE_HOST", raising=False)
    client = TestClient(create_dashboard_app())

    r_host = client.get("/api/run/current", headers={"host": "evil.example:8770"})
    assert r_host.status_code == 403
    assert r_host.json()["error"] == "host_not_allowed"

    r_cross_site = client.post(
        "/api/run/current/pause",
        headers={"host": "127.0.0.1:8770", "sec-fetch-site": "cross-site"},
    )
    assert r_cross_site.status_code == 403
    assert r_cross_site.json()["error"] == "cross_site_request_blocked"

    r_origin = client.post(
        "/api/run/current/pause",
        headers={"host": "127.0.0.1:8770", "origin": "http://evil.example"},
    )
    assert r_origin.status_code == 403
    assert r_origin.json()["error"] == "cross_origin_request_blocked"


def test_bootstrap_warns_and_allows_remote_for_non_loopback_host(monkeypatch, capsys):
    from pyimgtag.webapp import bootstrap
    from pyimgtag.webapp.server_thread import DashboardServer

    run_registry.set_current(None)
    calls: list[dict] = []

    def _fake_create_unified_app(**kwargs):
        calls.append(kwargs)
        return object()

    monkeypatch.delenv("PYIMGTAG_NO_WEB", raising=False)
    monkeypatch.setattr("pyimgtag.webapp.unified_app.create_unified_app", _fake_create_unified_app)
    monkeypatch.setattr(DashboardServer, "start", lambda self, ready_timeout=5.0: False)
    monkeypatch.setattr(DashboardServer, "is_alive", lambda self: False)

    args = argparse.Namespace(
        web=True, no_web=False, web_host="0.0.0.0", web_port=9999, no_browser=True, db=None
    )
    try:
        bootstrap.start_dashboard_for(args, command="run")
    finally:
        run_registry.set_current(None)

    assert calls == [{"db_path": None, "allow_remote": True}]
    err = capsys.readouterr().err
    assert "exposes it without authentication" in err


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("0.0.0.0", 8770, "http://127.0.0.1:8770"),
        ("::", 8770, "http://[::1]:8770"),
        ("::1", 8770, "http://[::1]:8770"),
        ("[::1]", 8770, "http://[::1]:8770"),
        ("127.0.0.1", 8770, "http://127.0.0.1:8770"),
        ("2001:db8::1", 9000, "http://[2001:db8::1]:9000"),
    ],
)
def test_dashboard_server_url_formatting(host, port, expected):
    server = DashboardServer(create_dashboard_app(), host=host, port=port)
    assert server.url == expected


# --- 6. /review/original streams videos + judge.html <video controls> -------


def test_review_original_streams_video_without_read_bytes(tmp_path):
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        clip = tmp_path / "clip.mp4"
        clip.write_bytes(b"FAKEVIDEOSTREAM")
        _seed_image(db, clip, media_type="video")

        app = FastAPI()
        app.include_router(build_review_router(db, api_base="/review"), prefix="/review")
        client = TestClient(app)

        real_read_bytes = Path.read_bytes

        def _guarded_read_bytes(self: Path) -> bytes:
            if self.resolve() == clip.resolve():
                raise AssertionError("must not buffer video")
            return real_read_bytes(self)

        with patch.object(Path, "read_bytes", _guarded_read_bytes):
            r = client.get("/review/original", params={"path": str(clip)})

        assert r.status_code == 200
        assert r.headers["content-type"] == "video/mp4"
        assert r.content == b"FAKEVIDEOSTREAM"


def test_judge_html_supports_video_lightbox():
    html = render_judge_html("/judge")
    assert '<video id="lightboxVideo" controls playsinline' in html
    assert "/review/video?path=" in html
    assert "['IMG', 'VIDEO'].includes(e.target.tagName)" in html
    assert "video.pause();" in html


# --- 7-10. Template regression markers --------------------------------------


def test_faces_html_and_person_html_fixes(tmp_path):
    html = render_faces_html("/faces")
    assert "Math.floor((_total - 1) / PAGE_SIZE) * PAGE_SIZE" in html
    assert "encodeURIComponent(_filter)" in html
    assert "encodeURIComponent(_sort)" in html
    assert "Math.floor((_uaTotal - 1) / UA_PAGE_SIZE) * UA_PAGE_SIZE" in html
    assert "Math.floor((_trTotal - 1) / UA_PAGE_SIZE) * UA_PAGE_SIZE" in html

    with ProgressDB(db_path=tmp_path / "p.db") as db:
        pid = db.create_person(label="Alice", confirmed=True, trusted=True)
        app = FastAPI()
        app.include_router(build_faces_router(db, api_base="/faces"), prefix="/faces")
        person_html = TestClient(app).get(f"/faces/persons/{pid}").text

    assert "apiFetch(_apiBase + '/api/persons/' + _personId)" in person_html
    assert "apiFetch(_apiBase + '/api/faces/' + f.id + '/unassign'" in person_html
    assert "apiFetch(_apiBase + '/api/persons/' + _personId + '/confirm'" in person_html
    assert "apiFetch(_apiBase + '/api/persons/' + _personId, {method: 'DELETE'})" in person_html
    assert "apiFetch(_apiBase + '/api/faces/assign-batch'" in person_html
    assert "showModalError(err.message); return;" in person_html
    assert "imgEl.style.pointerEvents = '';" in person_html
    assert "btn.textContent = 'Confirm cluster';" in person_html
    assert "fetch(_apiBase" not in person_html


def test_map_html_uses_cluster_bounds_with_fallback():
    html = render_map_html("/map")
    assert "function clusterBbox(cluster, zoom)" in html
    assert "cluster.min_lat != null" in html
    assert "cluster.max_lon != null" in html
    assert "return cellBbox(cluster, zoom);" in html
    assert "const bbox = clusterBbox(cluster, zoom);" in html


def test_timeline_html_uses_api_fetch_and_clears_day_grid_before_early_return():
    html = render_timeline_html("/timeline")
    assert "await apiFetch(API_BASE + '/api/months')" in html
    assert "await apiFetch(API_BASE + '/api/days?month='" in html
    assert "await apiFetch('/query/api/images?day='" in html
    assert html.index("if (old) old.remove();") < html.index("if (!DAYS.length)")


def test_review_html_clears_single_file_on_filter_sort_page_size():
    html = render_review_html("/review")
    assert "let _singleFile = (() => {" in html
    assert "const _singleFile" not in html
    assert "params.delete('file');" in html
    assert "history.replaceState(" in html
    for fn in ("setFilter", "setStatusFilter", "setSort", "setPageSize"):
        idx = html.index(f"function {fn}(")
        assert "_clearSingleFile();" in html[idx : idx + 120]


# --- 11. routes_edit._run_drift_prune_job + edit.html -----------------------


def test_run_drift_prune_job_has_no_empty_membership_error(tmp_path):
    _reset_job_for_tests()
    with ProgressDB(db_path=tmp_path / "p.db") as db:
        gone = tmp_path / "gone.jpg"
        _seed_image(db, gone)
        job = _Job(job_id="drift-clean", state="running")
        _run_drift_prune_job(db, job)

    assert job.state == "done"
    assert job.ok == 1
    assert job.last_error is None


def test_edit_html_uses_api_fetch_and_updates_buttons_on_attach():
    html = render_edit_html("/edit")
    assert "const d = await apiFetch('/edit/api/drift');" in html
    idx = html.index("if (d.state === 'running' && !_pollHandle)")
    block = html[idx : idx + 160]
    assert "updateRunButton();" in block
    assert "updatePruneButton();" in block
