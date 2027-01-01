"""WEB-03 (the faces pages) and CLI-16 (``pyimgtag faces ui``).

The identities are synthetic: drawn shapes with boxes written into the
database, so no face detector is involved. What is checked is what the pages do
with them.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
import requests
from playwright.sync_api import Locator, Page, expect

from tests.e2e.workflows import support as S


def _persons(lib: S.Library) -> dict[int, tuple[str, int]]:
    return {
        row[0]: (row[1], row[2])
        for row in lib.query("SELECT id, label, trusted FROM persons ORDER BY id")
    }


def _faces(lib: S.Library) -> dict[str, tuple[int | None, int]]:
    """face key -> (person id, dismissed)."""
    rows = {
        row[0]: (row[1], row[2]) for row in lib.query("SELECT id, person_id, ignored FROM faces")
    }
    return {key: rows[face] for key, face in lib.faces.items()}


def _card(page: Page, name: str) -> Locator:
    return page.locator(".person-card").filter(has=page.get_by_role("link", name=name, exact=True))


def _dialog(page: Page) -> Locator:
    return page.get_by_role("dialog")


def _rename(page: Page, card: Locator, name: str, current: str = "") -> None:
    card.get_by_role("button", name="Rename").click()
    field = _dialog(page).get_by_placeholder("Type a new name…")
    # The page fills the field and the merge list a moment after the dialog
    # opens; typing before that would be overwritten.
    if current:
        expect(field).to_have_value(current)
    else:
        expect(page.locator("#m-merge-sel option")).to_have_count(2)
    field.fill(name)
    _dialog(page).get_by_role("button", name="Apply").click()


def _open_unassigned(page: Page) -> Locator:
    page.get_by_role("button", name="Unassigned").click()
    thumbs = page.locator("#unassigned-grid img")
    expect(thumbs).to_have_count(2)
    return thumbs


def _all_pictures_loaded(page: Page, selector: str) -> None:
    page.wait_for_function(
        "s => [...document.querySelectorAll(s)].every(i => i.complete && i.naturalWidth > 0)",
        arg=selector,
    )


@pytest.mark.workflow("WEB-03", case="success", kind="real")
def test_the_pages_show_each_identity_with_its_faces(
    page: Page, library: S.Library, web: str
) -> None:
    page.goto(web + "/faces")
    expect(page.locator("#status")).to_have_text("2 person(s)")
    unnamed = f"(unlabelled #{library.persons['auto']})"
    expect(_card(page, "Alice")).to_contain_text("trusted2 faces")
    expect(_card(page, unnamed)).to_contain_text("auto2 faces")
    expect(page.locator(".person-card img.face-thumb")).to_have_count(4)
    _all_pictures_loaded(page, ".person-card img.face-thumb")

    page.get_by_role("link", name="Alice", exact=True).click()
    expect(page.locator("#person-name")).to_have_text("Alice")
    expect(page.locator("#faces-grid img")).to_have_count(2)
    expect(page.locator("#cand-grid img")).to_have_count(2)
    _all_pictures_loaded(page, "#faces-grid img, #cand-grid img")


@pytest.mark.workflow("WEB-03", case="success", kind="real")
def test_a_person_is_named_then_merged_into_another(
    page: Page, library: S.Library, web: str
) -> None:
    hashes = library.hashes()
    auto, alice = library.persons["auto"], library.persons["alice"]
    page.goto(web + "/faces")
    _rename(page, _card(page, f"(unlabelled #{auto})"), "Bob")
    expect(_card(page, "Bob")).to_contain_text("trusted2 faces")
    assert _persons(library)[auto] == ("Bob", 1)

    _card(page, "Bob").get_by_role("button", name="Rename").click()
    page.locator("#m-merge-sel").select_option(str(alice))
    _dialog(page).get_by_role("button", name="Apply").click()
    expect(page.locator("#person-name")).to_have_text("Alice")
    expect(page.locator("#person-count")).to_have_text("4 faces")
    assert list(_persons(library)) == [alice]
    assert [_faces(library)[key][0] for key in ("a1", "a2", "b1", "b2")] == [alice] * 4
    assert library.hashes() == hashes


@pytest.mark.workflow("WEB-03", case="success", kind="real")
def test_faces_are_removed_dismissed_restored_and_assigned(
    page: Page, library: S.Library, web: str
) -> None:
    alice, auto = library.persons["alice"], library.persons["auto"]
    page.goto(web + "/faces")
    _card(page, "Alice").locator("img.face-thumb").first.click()
    expect(_card(page, "Alice")).to_contain_text("1 face")
    assert _faces(library)["a1"] == (None, 0)

    _card(page, f"(unlabelled #{auto})").get_by_role("button", name="Delete").click()
    _dialog(page).get_by_role("button", name="Delete").click()
    expect(page.locator(".person-card")).to_have_count(1)
    assert auto not in _persons(library)
    assert _faces(library)["b1"] == _faces(library)["b2"] == (None, 0)

    page.reload()
    page.get_by_role("button", name="Unassigned").click()
    thumbs = page.locator("#unassigned-grid img")
    expect(thumbs).to_have_count(5)
    page.get_by_role("button", name="Select all", exact=True).click()
    page.get_by_role("button", name="Dismiss (move to trash)").click()
    expect(page.locator("#status")).to_have_text("0 unassigned face(s)")
    assert all(_faces(library)[key][1] == 1 for key in ("a1", "b1", "b2", "loose1", "loose2"))

    page.get_by_role("button", name="🗑 Trash").click()
    trash = page.locator("#trash-grid img")
    expect(trash).to_have_count(5)
    trash.first.click()
    page.get_by_role("button", name="Restore selected").click()
    expect(trash).to_have_count(4)
    assert sum(ignored for _, ignored in _faces(library).values()) == 4

    page.get_by_role("button", name="Unassigned").click()
    expect(thumbs).to_have_count(1)
    thumbs.first.click()
    page.get_by_role("button", name="Assign to person…").click()
    page.locator("#m-person-sel").select_option(str(alice))
    _dialog(page).get_by_role("button", name="Assign").click()
    expect(page.locator("#status")).to_have_text("0 unassigned face(s)")
    assert [person for person, _ in _faces(library).values()].count(alice) == 2


@pytest.mark.workflow("WEB-03", case="safety", kind="real")
def test_nothing_happens_without_a_selection_or_after_cancel(
    page: Page, library: S.Library, web: str
) -> None:
    before = library.manifest()
    page.goto(web + "/faces")
    expect(page.get_by_role("button", name="Delete selected")).to_be_disabled()
    expect(page.get_by_role("button", name="Confirm selected")).to_be_disabled()
    _card(page, "Alice").get_by_role("button", name="Delete").click()
    _dialog(page).get_by_role("button", name="Cancel").click()
    expect(_dialog(page)).to_be_hidden()
    _card(page, "Alice").get_by_role("button", name="Rename").click()
    page.get_by_placeholder("Type a new name…").fill("Mallory")
    page.keyboard.press("Escape")
    expect(_dialog(page)).to_be_hidden()

    _open_unassigned(page)
    for name in ("Assign to person…", "New person from selected", "Dismiss (move to trash)"):
        expect(page.get_by_role("button", name=name)).to_be_disabled()
    page.reload()
    assert library.manifest() == before


@pytest.mark.workflow("WEB-03", case="safety", kind="real")
def test_selections_that_do_not_exist_are_rejected(
    page: Page, library: S.Library, web: str
) -> None:
    page.goto(web + "/faces")
    _open_unassigned(page).first.click()
    page.get_by_role("button", name="Assign to person…").click()
    page.locator("#m-person-sel").select_option(str(library.persons["auto"]))
    # Another tab deletes the person while this dialog is open.
    gone = library.persons["auto"]
    deleted = requests.delete(f"{web}/faces/api/persons/{gone}", timeout=30)
    assert deleted.ok
    before = library.manifest()
    _dialog(page).get_by_role("button", name="Assign").click()
    expect(page.locator("#modal-sub")).to_contain_text("Error:")
    expect(_dialog(page)).to_be_visible()

    alice = library.persons["alice"]
    assign = f"{web}/faces/api/faces/assign-batch"
    for url, body, status in (
        (assign, {"face_ids": [], "person_id": alice}, 400),
        (assign, {"face_ids": [library.faces["loose1"]], "person_id": 999_999}, 404),
        (f"{web}/faces/api/persons/{alice}/merge/999999", {}, 404),
    ):
        answer = requests.post(url, json=body, timeout=30)
        assert answer.status_code == status, url
    assert library.manifest() == before
    page.goto(f"{web}/faces/persons/999999")
    expect(page.locator("#status")).to_have_text("1 person(s)")


@pytest.mark.workflow("WEB-03", case="safety", kind="real")
def test_a_failed_rename_keeps_the_typed_name_for_a_retry(
    page: Page, library: S.Library, web: str
) -> None:
    alice = library.persons["alice"]
    page.goto(web + "/faces")
    with library.locked():
        _rename(page, _card(page, "Alice"), "Alicia", current="Alice")
        # The server gives a held database lock a few seconds before failing.
        expect(page.locator("#modal-sub")).to_contain_text("Error:", timeout=30_000)
        expect(page.get_by_placeholder("Type a new name…")).to_have_value("Alicia")
    assert _persons(library)[alice] == ("Alice", 1)
    _dialog(page).get_by_role("button", name="Apply").click()
    expect(_card(page, "Alicia")).to_be_visible()
    assert _persons(library)[alice] == ("Alicia", 1)


@pytest.mark.workflow("WEB-03", case="success", kind="real")
def test_faces_are_selected_and_named_with_the_keyboard(
    page: Page, library: S.Library, web: str
) -> None:
    page.clock.install()
    page.goto(web + "/faces")
    unassign = _card(page, "Alice").get_by_role("button", name="Unassign face").first
    unassign.focus()
    page.keyboard.press("Enter")
    expect(_card(page, "Alice")).to_contain_text("1 face")
    assert _faces(library)["a1"] == (None, 0)

    page.get_by_role("button", name="Unassigned").click()
    faces = page.get_by_role("button", name="Select face")
    expect(faces).to_have_count(3)
    for index in (0, 1):
        faces.nth(index).focus()
        page.keyboard.press(" ")
        expect(faces.nth(index)).to_have_attribute("aria-pressed", "true")
    page.keyboard.press(" ")
    expect(faces.nth(1)).to_have_attribute("aria-pressed", "false")
    page.keyboard.press("Enter")
    new_person = page.get_by_role("button", name="New person from selected")
    new_person.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_placeholder("Name (optional)")).to_be_focused()
    # The page focuses the field a second time from a short timer. Let that run
    # now, or it can pull the focus off the button pressed below.
    page.clock.run_for(100)
    page.keyboard.type("Carol")
    _dialog(page).get_by_role("button", name="Create").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#status")).to_have_text("1 unassigned face(s)")
    assert [label for label, _ in _persons(library).values()].count("Carol") == 1

    page.goto(f"{web}/faces/persons/{library.persons['alice']}")
    assign = page.get_by_role("button", name="Assign face", exact=True)
    assign.first.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#person-count")).to_have_text("2 faces")


@pytest.fixture()
def faces_ui(library: S.Library) -> Iterator[str]:
    """``pyimgtag faces ui`` on the seeded library."""
    with S.cli_server(library, "faces", "ui") as base:
        yield base


@pytest.mark.workflow("CLI-16", case="success", kind="real")
def test_faces_ui_renames_and_merges(page: Page, library: S.Library, faces_ui: str) -> None:
    auto, alice = library.persons["auto"], library.persons["alice"]
    assert requests.get(f"{faces_ui}/health", timeout=10).json()["db"] == str(library.db)
    page.goto(faces_ui + "/faces")
    _rename(page, _card(page, f"(unlabelled #{auto})"), "Bob")
    expect(_card(page, "Bob")).to_be_visible()
    _card(page, "Bob").get_by_role("button", name="Rename").click()
    page.locator("#m-merge-sel").select_option(str(alice))
    _dialog(page).get_by_role("button", name="Apply").click()
    expect(page.locator("#person-count")).to_have_text("4 faces")
    page.goto(faces_ui + "/faces")
    expect(page.locator("#status")).to_have_text("1 person(s)")
    assert list(_persons(library)) == [alice]


@pytest.mark.workflow("CLI-16", case="safety", kind="real")
def test_faces_ui_changes_nothing_on_cancel_or_an_invalid_selection(
    page: Page, library: S.Library, faces_ui: str
) -> None:
    before = library.manifest()
    page.goto(faces_ui + "/faces")
    _card(page, "Alice").get_by_role("button", name="Rename").click()
    page.locator("#m-merge-sel").wait_for()
    page.get_by_placeholder("Type a new name…").fill("Mallory")
    _dialog(page).get_by_role("button", name="Cancel").click()
    _open_unassigned(page)
    expect(page.get_by_role("button", name="New person from selected")).to_be_disabled()
    merge = f"{faces_ui}/faces/api/persons/{library.persons['auto']}/merge/999999"
    merged = requests.post(merge, timeout=30)
    assert merged.status_code == 404
    empty = {"face_ids": [], "label": "Nobody"}
    assign = f"{faces_ui}/faces/api/faces/assign-batch"
    assigned = requests.post(assign, json=empty, timeout=30)
    assert assigned.status_code == 400
    assert library.manifest() == before
