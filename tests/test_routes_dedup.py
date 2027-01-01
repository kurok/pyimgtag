"""Tests for the /dedup page router."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from pyimgtag.db.dedup_db import ACTION_MOVE, ACTION_TAG, ACTION_TRASH  # noqa: E402
from pyimgtag.models import ImageResult  # noqa: E402
from pyimgtag.progress_db import ProgressDB  # noqa: E402
from pyimgtag.webapp.routes_dedup import build_dedup_router, render_dedup_html  # noqa: E402

HASH_A = "ffffffffffffffff"
HASH_A_NEAR = "fffffffffffffff0"


@pytest.fixture(autouse=True)
def _fake_pictures(monkeypatch):
    """The "photos" here are runs of one byte: give them the size and hash of a picture."""

    def measure(path):
        content = Path(path).read_bytes()
        if not content or content.strip(b"x"):
            return None, None, None
        return HASH_A, 10, 10

    monkeypatch.setattr("pyimgtag.dedup.measure_image", measure)


def _record(db: ProgressDB, path: Path, phash: str) -> str:
    db.mark_done(
        path,
        ImageResult(
            file_path=str(path),
            file_name=path.name,
            processing_status="ok",
            phash=phash,
        ),
    )
    db.set_phash(str(path), phash, 10, 10)
    return str(path)


def _seeded_db(tmp_path: Path) -> tuple[ProgressDB, str, str]:
    """DB with one group: a small loser and a big keeper."""
    db = ProgressDB(db_path=tmp_path / "progress.db")
    lib = tmp_path / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    small_path = lib / "small.jpg"
    small_path.write_bytes(b"x" * 100)
    os.utime(small_path, (1_000_000, 1_000_000))
    small = _record(db, small_path, HASH_A)
    big_path = lib / "big.jpg"
    big_path.write_bytes(b"x" * 900)
    os.utime(big_path, (2_000_000, 2_000_000))
    big = _record(db, big_path, HASH_A_NEAR)
    db.replace_unresolved_dedup_groups([("duplicate", [small, big])], 5)
    return db, small, big


def _client(db, api_base="/dedup", prefix="/dedup"):
    app = FastAPI()
    app.include_router(build_dedup_router(db, api_base=api_base), prefix=prefix)
    return TestClient(app)


# --- page ------------------------------------------------------------------


def test_page_renders_with_nav_and_modal(tmp_path):
    db = ProgressDB(db_path=tmp_path / "p.db")
    client = _client(db)
    r = client.get("/dedup/")
    assert r.status_code == 200
    assert 'class="nav-link active" href="/dedup"' in r.text
    # The gated confirm modal shell + helpers come from nav.py.
    assert 'id="modal-overlay"' in r.text
    assert "function openModal(" in r.text
    assert "/dedup/api/groups" in r.text
    assert "pyimgtag dedup scan" in r.text
    assert "__" not in r.text.replace("__pycache__", "")
    db.close()


def test_render_dedup_html_has_the_quarantine_default(tmp_path):
    html = render_dedup_html("/dedup")
    assert "~/pyimgtag-duplicates" in html
    assert "/review/thumbnail" in html


def test_nav_exposes_the_dedup_link():
    from pyimgtag.webapp.nav import render_nav

    assert '<a class="nav-link" href="/dedup">Dedup</a>' in render_nav("insights")


# --- api/groups -------------------------------------------------------------


def test_api_groups_returns_the_ranked_plan(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    client = _client(db)
    doc = client.get("/dedup/api/groups").json()
    assert doc["total_groups"] == 1
    group = doc["groups"][0]
    assert group["best_path"] == big
    assert group["count"] == 2
    assert group["reclaimable_bytes"] == 100
    assert group["members"][0]["is_best"] is True
    assert "size" in group["best_reasons"]
    db.close()


def test_api_groups_honours_prefer(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    client = _client(db)
    doc = client.get("/dedup/api/groups?prefer=mtime").json()
    assert doc["groups"][0]["best_path"] == small
    assert doc["prefer"][0] == "mtime"
    db.close()


def test_api_groups_rejects_a_bad_prefer(tmp_path):
    db = ProgressDB(db_path=tmp_path / "p.db")
    r = _client(db).get("/dedup/api/groups?prefer=nope")
    assert r.status_code == 400
    error = r.json()["error"]
    # A fixed message: the exception text (and so the caller's input) is not
    # echoed, but the valid criteria are.
    assert "nope" not in error
    assert "invalid prefer order" in error
    assert "score" in error and "mtime" in error
    db.close()


def test_api_groups_can_include_resolved(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    db.mark_dedup_resolved(group_id, big)
    client = _client(db)
    assert client.get("/dedup/api/groups").json()["groups"] == []
    assert len(client.get("/dedup/api/groups?include_resolved=1").json()["groups"]) == 1
    db.close()


# --- api/apply --------------------------------------------------------------


def test_api_apply_moves_the_losers(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    quarantine = tmp_path / "quarantine"
    client = _client(db)

    body = {"group_ids": [group_id], "move_to": str(quarantine)}
    result = client.post("/dedup/api/apply", json=body).json()
    assert result["ok"] is True
    assert result["moved"] == 1
    assert not Path(small).exists()
    assert Path(big).exists()

    group = db.get_dedup_group(group_id)
    assert group["resolved_at"] is not None
    assert group["keep_path"] == big
    loser = next(m for m in group["members"] if m["file_path"] == small)
    assert loser["action"] == ACTION_MOVE
    assert Path(loser["moved_to"]).exists()
    db.close()


def test_api_apply_honours_an_explicit_keep(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    client = _client(db)
    body = {
        "group_ids": [group_id],
        "move_to": str(tmp_path / "q"),
        "keep": {str(group_id): small},
    }
    result = client.post("/dedup/api/apply", json=body).json()
    assert result["ok"] is True
    assert Path(small).exists()
    assert not Path(big).exists()
    assert db.get_dedup_group(group_id)["keep_path"] == small
    db.close()


def test_api_apply_requires_a_destination_and_groups(tmp_path):
    db, _small, _big = _seeded_db(tmp_path)
    client = _client(db)
    r = client.post("/dedup/api/apply", json={"group_ids": [1], "move_to": "  "})
    assert r.status_code == 400
    assert r.json()["error"] == "move_to_required"
    r = client.post("/dedup/api/apply", json={"group_ids": [], "move_to": "/q"})
    assert r.status_code == 400
    assert r.json()["error"] == "no_groups_selected"
    db.close()


def test_api_apply_rejects_a_keep_path_outside_the_group(tmp_path):
    db, _small, _big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    client = _client(db)
    body = {
        "group_ids": [group_id],
        "move_to": str(tmp_path / "q"),
        "keep": {str(group_id): "/nope.jpg"},
    }
    result = client.post("/dedup/api/apply", json=body).json()
    assert result["ok"] is False
    assert "keep path is not a member" in result["errors"][0]
    db.close()


def test_api_apply_never_moves_photos_library_originals(tmp_path):
    db = ProgressDB(db_path=tmp_path / "progress.db")
    original_path = tmp_path / "Photos.photoslibrary" / "originals" / "a.jpg"
    original_path.parent.mkdir(parents=True, exist_ok=True)
    original_path.write_bytes(b"x" * 100)
    original = _record(db, original_path, HASH_A)
    export_path = tmp_path / "export" / "a.jpg"
    export_path.parent.mkdir(parents=True, exist_ok=True)
    export_path.write_bytes(b"x" * 900)
    export = _record(db, export_path, HASH_A_NEAR)
    db.replace_unresolved_dedup_groups([("duplicate", [original, export])], 5)
    group_id = db.list_dedup_groups()[0]["id"]

    client = _client(db)
    body = {"group_ids": [group_id], "move_to": str(tmp_path / "q")}
    result = client.post("/dedup/api/apply", json=body).json()
    assert result["tagged"] == 1
    assert result["moved"] == 0
    assert Path(original).exists()
    member = next(m for m in db.get_dedup_group(group_id)["members"] if m["file_path"] == original)
    assert member["action"] == ACTION_TAG
    db.close()


def test_api_apply_skips_an_already_resolved_group(tmp_path):
    db, _small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    db.mark_dedup_resolved(group_id, big)
    client = _client(db)
    result = client.post(
        "/dedup/api/apply", json={"group_ids": [group_id], "move_to": str(tmp_path / "q")}
    ).json()
    assert result["ok"] is False
    assert "not an unresolved group" in result["errors"][0]
    db.close()


# --- api/undo ---------------------------------------------------------------


def test_api_undo_restores_the_moved_copies(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    client = _client(db)
    client.post(
        "/dedup/api/apply",
        json={"group_ids": [group_id], "move_to": str(tmp_path / "quarantine")},
    )
    assert not Path(small).exists()

    result = client.post("/dedup/api/undo", json={"group_id": group_id}).json()
    assert result["ok"] is True
    assert result["restored"] == 1
    assert Path(small).exists()
    group = db.get_dedup_group(group_id)
    assert group["resolved_at"] is None
    assert all(m["action"] is None for m in group["members"])
    db.close()


def test_api_undo_names_a_spare_copy_and_keeps_the_record_of_a_different_one(tmp_path):
    db, small, _ = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    client = _client(db)
    client.post(
        "/dedup/api/apply",
        json={"group_ids": [group_id], "move_to": str(tmp_path / "quarantine")},
    )
    moved = next(m for m in db.get_dedup_group(group_id)["members"] if m["file_path"] == small)
    copy = Path(moved["moved_to"])

    Path(small).write_bytes(b"a newer photo of the same name")
    body = client.post("/dedup/api/undo", json={"group_id": group_id}).json()
    assert body["leftover"] == []
    assert f"the copy stays at {copy}" in body["errors"][0]
    assert db.get_dedup_group(group_id)["resolved_at"] is not None

    Path(small).write_bytes(copy.read_bytes())  # the original itself is back
    body = client.post("/dedup/api/undo", json={"group_id": group_id}).json()
    assert body["leftover"] == [str(copy)]
    assert body["errors"] == []
    assert copy.exists()
    assert db.get_dedup_group(group_id)["resolved_at"] is None
    db.close()


def test_api_undo_names_the_copies_that_are_in_the_trash(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    db.record_dedup_action(group_id, small, ACTION_TRASH)
    Path(small).unlink()  # what the trash does, without the real one
    db.mark_dedup_resolved(group_id, big)

    body = _client(db).post("/dedup/api/undo", json={"group_id": group_id}).json()

    assert body["trashed"] == ["small.jpg"]
    assert body["restored"] == 0
    db.close()


def test_api_undo_does_not_count_a_trash_that_never_happened(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    db.record_dedup_action(group_id, small, ACTION_TRASH)  # recorded, then stopped
    db.mark_dedup_resolved(group_id, big)

    body = _client(db).post("/dedup/api/undo", json={"group_id": group_id}).json()

    assert body["trashed"] == []
    assert Path(small).exists()
    db.close()


def test_api_undo_unknown_group(tmp_path):
    db = ProgressDB(db_path=tmp_path / "p.db")
    r = _client(db).post("/dedup/api/undo", json={"group_id": 999})
    assert r.status_code == 404
    assert r.json()["error"] == "group_not_found"
    db.close()


def test_api_undo_reports_a_lost_copy_and_unlocks_the_group(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    db.record_dedup_action(group_id, small, ACTION_MOVE, str(tmp_path / "gone.jpg"))
    db.mark_dedup_resolved(group_id, big)
    Path(small).unlink()  # neither the quarantined copy nor the original is left
    (tmp_path / "gone.jpg").parent.mkdir(exist_ok=True)
    result = _client(db).post("/dedup/api/undo", json={"group_id": group_id}).json()
    assert result["ok"] is False
    assert "neither the original nor the quarantined copy exists" in result["errors"][0]
    # Reported, but no longer able to lock the group out of every later scan.
    assert db.get_dedup_group(group_id)["resolved_at"] is None
    db.close()


def test_api_apply_skips_copies_an_earlier_run_moved_and_refuses_a_moved_keeper(tmp_path):
    """#450: the web apply shares the CLI's part-done-group rules."""
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    moved = tmp_path / "q" / "small.jpg"
    moved.parent.mkdir(parents=True)
    Path(small).rename(moved)
    db.record_dedup_action(group_id, small, ACTION_MOVE, str(moved))

    refused = (
        _client(db)
        .post(
            "/dedup/api/apply",
            json={
                "group_ids": [group_id],
                "keep": {str(group_id): small},
                "move_to": str(tmp_path / "q2"),
            },
        )
        .json()
    )
    assert refused["ok"] is False
    assert "already moved" in refused["errors"][0]

    applied = (
        _client(db)
        .post(
            "/dedup/api/apply",
            json={
                "group_ids": [group_id],
                "keep": {str(group_id): big},
                "move_to": str(tmp_path / "q2"),
            },
        )
        .json()
    )
    assert applied["ok"] is True
    assert applied["moved"] == 0  # the small copy was already in quarantine
    assert Path(big).exists()
    assert db.get_dedup_group(group_id)["resolved_at"] is not None
    db.close()


def _post(db: ProgressDB, action: str, **body: object) -> dict:
    return _client(db).post(f"/dedup/api/{action}", json=body).json()


def test_api_apply_leaves_the_copy_when_the_kept_one_is_gone_or_changed(tmp_path):
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    body = {"group_ids": [group_id], "keep": {str(group_id): big}, "move_to": str(tmp_path / "q")}

    Path(big).write_bytes(b"another picture")
    changed = _post(db, "apply", **body)
    assert changed["ok"] is False and changed["moved"] == 0
    assert "changed since the scan" in changed["errors"][0]

    Path(big).unlink()
    gone = _post(db, "apply", **body)
    assert gone["ok"] is False and gone["moved"] == 0
    assert Path(small).read_bytes() == b"x" * 100
    db.close()


def test_api_undo_keeps_the_record_when_another_photo_has_the_name(tmp_path):
    db, small, _big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    applied = _post(db, "apply", group_ids=[group_id], move_to=str(tmp_path / "q"))
    assert applied["moved"] == 1
    Path(small).write_bytes(b"newcomer")

    refused = _post(db, "undo", group_id=group_id)
    assert refused["ok"] is False
    assert "another file has this name now" in refused["errors"][0]
    assert Path(small).read_bytes() == b"newcomer"

    Path(small).unlink()
    undone = _post(db, "undo", group_id=group_id)
    assert undone["restored"] == 1
    assert Path(small).read_bytes() == b"x" * 100
    db.close()


def test_api_apply_compares_the_pictures_and_not_the_records(tmp_path, monkeypatch):
    """A later run stored the hash of the replaced photo; the plan is older."""
    db, small, big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    other = "0f0f0f0f0f0f0f0f"
    _record(db, Path(big), other)
    monkeypatch.setattr(
        "pyimgtag.dedup.measure_image",
        lambda path: (other if str(path) == big else HASH_A, 10, 10),
    )
    body = {"group_ids": [group_id], "move_to": str(tmp_path / "q")}

    report = _post(db, "apply", **body)
    assert report["ok"] is False and report["moved"] == 0
    assert "is not like" in report["errors"][0]

    db.set_phash(big, other, None, None)
    unknown = _post(db, "apply", **body)
    assert unknown["ok"] is False and unknown["moved"] == 0
    assert "size in pixels of big.jpg is not known" in unknown["errors"][0]
    assert Path(small).exists() and Path(big).exists()
    db.close()


def test_api_undo_waits_for_the_quarantine_when_the_name_is_taken(tmp_path):
    db, small, _big = _seeded_db(tmp_path)
    group_id = db.list_dedup_groups()[0]["id"]
    applied = _post(db, "apply", group_ids=[group_id], move_to=str(tmp_path / "q"))
    assert applied["moved"] == 1
    (tmp_path / "q").rename(tmp_path / "away")
    Path(small).write_bytes(b"newcomer")
    _record(db, Path(small), HASH_A)

    refused = _post(db, "undo", group_id=group_id)
    assert refused["ok"] is False
    assert "not reachable" in refused["errors"][0]

    (tmp_path / "away").rename(tmp_path / "q")
    Path(small).unlink()
    undone = _post(db, "undo", group_id=group_id)
    assert undone["restored"] == 1
    assert Path(small).read_bytes() == b"x" * 100
    db.close()


def test_api_apply_does_not_tag_a_replaced_photos_original(tmp_path, monkeypatch):
    db = ProgressDB(db_path=tmp_path / "progress.db")
    kept, original = tmp_path / "a.jpg", tmp_path / "Photos.photoslibrary/originals/a.jpg"
    original.parent.mkdir(parents=True)
    kept.write_bytes(b"x" * 900)
    original.write_bytes(b"x" * 100)
    members = [_record(db, kept, HASH_A), _record(db, original, HASH_A)]
    db.replace_unresolved_dedup_groups([("duplicate", members)], 5)
    (group,) = db.list_dedup_groups()
    original.write_bytes(b"another picture")

    body = {"group_ids": [group["id"]], "move_to": str(tmp_path / "q")}
    result = _client(db).post("/dedup/api/apply", json=body).json()

    assert result["tagged"] == 0
    assert "left in place" in result["errors"][0]
    assert not any(m["action"] for m in db.get_dedup_group(group["id"])["members"])
    db.close()


def test_api_apply_keeps_a_group_open_while_its_photos_original_is_away(tmp_path):
    db = ProgressDB(db_path=tmp_path / "progress.db")
    kept, copy = tmp_path / "a.jpg", tmp_path / "b.jpg"
    original = tmp_path / "Photos.photoslibrary/originals/a.jpg"
    original.parent.mkdir(parents=True)
    for path, size in ((kept, 900), (copy, 200), (original, 100)):
        path.write_bytes(b"x" * size)
    members = [_record(db, path, HASH_A) for path in (kept, copy, original)]
    db.replace_unresolved_dedup_groups([("duplicate", members)], 5)
    (group,) = db.list_dedup_groups()
    original.rename(tmp_path / "offloaded")
    body = {"group_ids": [group["id"]], "move_to": str(tmp_path / "q")}

    result = _client(db).post("/dedup/api/apply", json=body).json()

    assert (result["moved"], result["tagged"]) == (1, 0)
    assert "only in iCloud" in result["errors"][0]
    assert len(db.list_dedup_groups()) == 1
    (tmp_path / "offloaded").rename(original)
    result = _client(db).post("/dedup/api/apply", json=body).json()
    assert (result["tagged"], result["errors"]) == (1, [])
    assert db.list_dedup_groups() == []
    db.close()
