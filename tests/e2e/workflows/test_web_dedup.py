"""WEB-12: review, quarantine and undo duplicates on disposable copies.

Every file is compared by hash before and after. The groups come from the real
``pyimgtag dedup scan``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from pyimgtag.db.dedup_db import ACTION_TRASH
from pyimgtag.dedup_groups import quarantine_destination
from pyimgtag.progress_db import ProgressDB
from tests.e2e.workflows import support as S

_BEST, _OTHERS = "dup-large.jpg", ["dup-medium.jpg", "dup-small.jpg"]


@pytest.fixture()
def dups(library: S.Library) -> S.Library:
    S.add_duplicates(library)
    return library


@pytest.fixture()
def dups_web(dups: S.Library) -> Iterator[str]:
    with S.serve(dups) as base:
        yield base


def _records(lib: S.Library) -> list[tuple]:
    sql = "SELECT file_path, action, moved_to FROM dedup_members ORDER BY file_path"
    return lib.query(sql)


def _drop(route: Route) -> None:
    route.abort("connectionfailed")


def _banner(page: Page) -> Locator:
    return page.locator("#banner")


def _move(page: Page, folder: str | Path, button: str = "Apply plan") -> None:
    page.get_by_role("button", name=button, exact=True).click()
    page.locator("#modal-dir").fill(str(folder))
    page.get_by_role("button", name="Move copies").click()


def _show_resolved_and_undo(page: Page) -> None:
    page.get_by_label("show resolved").check()
    page.get_by_role("button", name="Undo").click()


def _quarantined(lib: S.Library, folder: Path, name: str) -> Path:
    return quarantine_destination(lib.path(name), str(folder))


@pytest.mark.workflow("WEB-12", case="success", kind="real")
def test_copies_are_reviewed_quarantined_and_brought_back(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.hashes()
    records = _records(dups)
    quarantine = tmp_path / "quarantine"
    page.goto(dups_web + "/dedup")
    expect(page.locator(".grp .cname")).to_have_text([_BEST, *_OTHERS])
    expect(page.locator(".copy.best .cname")).to_have_text(_BEST)
    page.wait_for_function(
        "[...document.querySelectorAll('.copy img')].every(i => i.naturalWidth > 0)"
    )

    _move(page, quarantine)
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    assert dups.hashes() == {k: v for k, v in before.items() if k not in _OTHERS}
    for name in _OTHERS:
        assert S.sha256(_quarantined(dups, quarantine, name)) == before[name]
    assert [r[1] for r in _records(dups)] == [None, "move", "move"]

    page.reload()
    expect(page.locator("#meta")).to_have_text("no duplicate groups")
    _show_resolved_and_undo(page)
    expect(_banner(page)).to_contain_text("Restored Group 1 from quarantine.")
    assert dups.hashes() == before
    assert _records(dups) == records
    assert not [p for p in quarantine.rglob("*") if p.is_file()]


@pytest.mark.workflow("WEB-12", case="success", kind="real")
def test_another_copy_is_kept_using_only_the_keyboard(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.hashes()
    page.goto(dups_web + "/dedup")
    radios = page.locator(".grp input[type=radio]")
    radios.first.focus()
    page.keyboard.press("ArrowDown")
    expect(radios.nth(1)).to_be_checked()
    page.get_by_role("button", name="Apply plan to all groups").focus()
    page.keyboard.press("Enter")
    folder = page.locator("#modal-dir")
    expect(folder).to_be_focused()
    folder.fill(str(tmp_path / "quarantine"))
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="Move copies")).to_be_focused()
    page.keyboard.press("Enter")
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    assert set(dups.hashes()) == set(before) - {_BEST, "dup-small.jpg"}


@pytest.mark.workflow("WEB-12", case="safety", kind="real")
def test_cancelling_moves_nothing(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.manifest()
    page.goto(dups_web + "/dedup")
    for button in ("Apply plan", "Apply plan to all groups"):
        for cancel in ("Escape", "Cancel"):
            page.get_by_role("button", name=button, exact=True).click()
            page.locator("#modal-dir").fill(str(tmp_path / "quarantine"))
            if cancel == "Escape":
                page.keyboard.press("Escape")
            else:
                page.get_by_role("button", name="Cancel").click()
            expect(page.locator("#modal-dir")).to_be_hidden()
    # Emptying the folder is not a way through either.
    _move(page, "")
    expect(page.locator("#modal-dir")).to_be_visible()
    assert dups.manifest() == before
    assert not (tmp_path / "quarantine").exists()


@pytest.mark.workflow("WEB-12", case="safety", kind="real")
def test_a_file_already_in_the_quarantine_is_not_overwritten(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.hashes()
    quarantine = tmp_path / "quarantine"
    occupied = _quarantined(dups, quarantine, "dup-medium.jpg")
    occupied.parent.mkdir(parents=True)
    occupied.write_bytes(b"someone else's file")

    page.goto(dups_web + "/dedup")
    _move(page, quarantine)
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    assert occupied.read_bytes() == b"someone else's file"
    assert S.sha256(occupied.with_name("dup-medium~1.jpg")) == before["dup-medium.jpg"]

    _show_resolved_and_undo(page)
    expect(_banner(page)).to_contain_text("Restored Group 1")
    assert dups.hashes() == before
    assert occupied.read_bytes() == b"someone else's file"


@pytest.mark.workflow("WEB-12", case="safety", kind="real")
def test_undo_keeps_both_files_when_the_old_place_is_taken(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.hashes()
    quarantine = tmp_path / "quarantine"
    page.goto(dups_web + "/dedup")
    _move(page, quarantine)
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    (dups.photos / "dup-medium.jpg").write_bytes(b"a new photo of the same name")

    _show_resolved_and_undo(page)
    kept = _quarantined(dups, quarantine, "dup-medium.jpg")
    expect(_banner(page)).to_contain_text(
        f"another file has this name now; the copy stays at {kept}"
    )
    assert (dups.photos / "dup-medium.jpg").read_bytes() == b"a new photo of the same name"
    assert S.sha256(kept) == before["dup-medium.jpg"]
    assert dups.hashes()["dup-small.jpg"] == before["dup-small.jpg"]


@pytest.mark.workflow("WEB-12", case="safety", kind="real")
def test_a_refused_folder_is_kept_for_another_try(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.manifest()
    page.goto(dups_web + "/dedup")
    page.locator(".grp input[type=radio]").nth(1).check()
    _move(page, "not/absolute")
    expect(_banner(page)).to_contain_text("must be an absolute path")
    assert dups.manifest() == before

    # Both the folder typed and the copy chosen are still there.
    expect(page.locator(".grp input[type=radio]").nth(1)).to_be_checked()
    page.get_by_role("button", name="Apply plan", exact=True).click()
    expect(page.locator("#modal-dir")).to_have_value("not/absolute")
    page.locator("#modal-dir").fill(str(tmp_path / "quarantine"))
    page.get_by_role("button", name="Move copies").click()
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    assert "dup-medium.jpg" in dups.hashes()
    assert _BEST not in dups.hashes()


@pytest.mark.workflow("WEB-12", case="safety", kind="real")
def test_a_failed_move_leaves_every_original(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.manifest()
    not_a_folder = tmp_path / "file"
    not_a_folder.write_bytes(b"x")
    page.goto(dups_web + "/dedup")
    _move(page, not_a_folder)
    expect(_banner(page)).to_contain_text("dup-medium.jpg:")
    expect(page.get_by_role("button", name="Apply plan", exact=True)).to_be_visible()
    assert dups.hashes() == before["files"]
    assert _records(dups) == [(dups.path(n), None, None) for n in sorted([_BEST, *_OTHERS])]


@pytest.mark.workflow("WEB-12", case="safety", kind="simulated")
def test_a_server_that_cannot_be_reached_is_reported(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.manifest()
    page.goto(dups_web + "/dedup")
    expect(page.locator(".grp")).to_have_count(1)
    page.route("**/dedup/api/apply", _drop)
    _move(page, tmp_path / "quarantine")
    expect(_banner(page)).to_contain_text("Cannot reach the pyimgtag server")
    assert dups.manifest() == before

    page.route("**/dedup/api/groups*", _drop)
    page.get_by_label("show resolved").check()
    expect(page.get_by_role("alert")).to_contain_text("Cannot reach the pyimgtag server")
    page.unroute("**/dedup/api/groups*")
    page.get_by_role("button", name="Retry").click()
    expect(page.locator(".grp")).to_have_count(1)


@pytest.mark.workflow("WEB-12", case="safety", kind="simulated")
def test_apply_all_after_an_outage_keeps_the_chosen_copy(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    before = dups.hashes()
    page.goto(dups_web + "/dedup")
    page.locator(".grp input[type=radio]").nth(1).check()
    page.route("**/dedup/api/apply", _drop)
    page.route("**/dedup/api/groups*", _drop)
    _move(page, tmp_path / "quarantine")
    expect(page.get_by_role("alert")).to_contain_text("Cannot reach the pyimgtag server")
    # A plan that is not on the screen cannot be applied.
    expect(page.get_by_role("button", name="Apply plan to all groups")).to_be_hidden()
    assert dups.hashes() == before
    page.unroute("**/dedup/api/apply")
    page.unroute("**/dedup/api/groups*")
    page.get_by_role("button", name="Retry").click()
    expect(page.locator(".grp input[type=radio]").nth(1)).to_be_checked()

    _move(page, tmp_path / "quarantine", "Apply plan to all groups")
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    assert set(dups.hashes()) == set(before) - {_BEST, "dup-small.jpg"}


def _trash(lib: S.Library, *names: str) -> None:
    """Leave what ``dedup resolve --delete`` leaves, without the real OS Trash."""
    with ProgressDB(lib.db) as db:
        group = db.list_dedup_groups(include_resolved=True)[0]
        for name in names:
            db.record_dedup_action(group["id"], lib.path(name), ACTION_TRASH)
            (lib.photos / name).unlink()
        db.mark_dedup_resolved(group["id"], lib.path(_BEST))


@pytest.mark.workflow("WEB-12", case="safety", kind="simulated")
def test_undo_does_not_claim_to_bring_copies_back_from_the_trash(
    page: Page, dups: S.Library, dups_web: str
) -> None:
    _trash(dups, *_OTHERS)
    page.goto(dups_web + "/dedup")
    _show_resolved_and_undo(page)
    expect(_banner(page)).to_contain_text("dup-medium.jpg, dup-small.jpg were sent to the Trash")
    expect(_banner(page)).not_to_contain_text("Restored")
    expect(_banner(page)).to_have_class(re.compile(r"\berr\b"))


@pytest.mark.workflow("WEB-12", case="safety", kind="real")
def test_undo_reports_a_leftover_together_with_a_lost_copy(
    page: Page, dups: S.Library, dups_web: str, tmp_path: Path
) -> None:
    quarantine = tmp_path / "quarantine"
    page.goto(dups_web + "/dedup")
    _move(page, quarantine)
    expect(_banner(page)).to_contain_text("Moved 2 copies")
    (dups.photos / "dup-medium.jpg").write_bytes(b"a new photo of the same name")
    _quarantined(dups, quarantine, "dup-small.jpg").unlink()

    _show_resolved_and_undo(page)
    kept = _quarantined(dups, quarantine, "dup-medium.jpg")
    expect(_banner(page)).to_contain_text(
        "dup-small.jpg: neither the original nor the quarantined copy exists"
    )
    expect(_banner(page)).to_contain_text(
        f"another file has this name now; the copy stays at {kept}"
    )
    expect(_banner(page)).not_to_contain_text("Restored")
