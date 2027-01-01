"""WEB-13 in the browser: what the Edit page says before and after a delete.

Nothing here reaches Apple Photos. That a photo is really deleted, and that the
right one is, is checked in a macOS guest by ``scripts/native/check.py edit``.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from tests.e2e.workflows import support as S

_ORIGINAL = "A1B2C3D4-E5F6-7890-ABCD-000000000001.jpeg"


def _mark_original(library: S.Library, name: str) -> None:
    original = library.photos / "Test.photoslibrary/originals/A" / name
    original.parent.mkdir(parents=True, exist_ok=True)
    S.write_picture(original, name)
    with ProgressDB(library.db) as db:
        db.mark_done(original, ImageResult(str(original), name, cleanup_class="delete"))


def test_a_marked_file_outside_a_photos_library_is_left_out(
    page: Page, library: S.Library, web: str
) -> None:
    # The seed marks one file of an ordinary folder: cat.jpg.
    page.goto(web + "/edit")
    left_out = page.locator("#leftOut")
    button = page.locator("#runBtn")
    confirm = page.locator("#confirmChk")
    expect(left_out).to_contain_text(
        "1 marked photo is left out: not an original of a Photos library."
    )
    expect(left_out).to_contain_text("Delete such a file yourself")
    expect(page.locator("#leftOutList")).to_have_text("cat.jpg")
    expect(page.locator("#markedCount")).to_have_text("0")
    confirm.check()
    expect(button).to_be_disabled()

    _mark_original(library, _ORIGINAL)
    before = library.manifest()
    page.reload()
    expect(page.locator("#markedCount")).to_have_text("1")
    package = library.photos / "Test.photoslibrary"
    expect(page.locator("#sampleList")).to_have_text(f"{_ORIGINAL} ({package})")
    expect(page.locator("#handsOff")).to_contain_text("Do not use this Mac while the job runs")
    expect(page.locator("#confirmText")).to_have_text(
        "I understand and want to delete 1 photo from Photos. 1 marked photo is left out."
    )
    expect(button).to_have_text("Delete 1 from Photos")
    confirm.check()
    button.click()

    # Photos cannot be reached from this dashboard, so the other one fails.
    expect(page.locator("#finalSummary")).to_have_text("Finished: 0 deleted, 1 failed, 1 left out.")
    skipped = page.locator("#eventsList li", has_text="cat.jpg")
    expect(skipped).to_contain_text("skipped")
    expect(skipped).to_contain_text("not an original of a Photos library, delete it yourself")
    expect(page.locator("#eventsList li", has_text=_ORIGINAL)).to_contain_text("error")
    assert library.manifest() == before


def test_a_photo_marked_after_the_page_was_loaded_is_not_deleted(
    page: Page, library: S.Library, web: str
) -> None:
    """The page asks again, about the photos that are marked now."""
    _mark_original(library, _ORIGINAL)
    page.goto(web + "/edit")
    shown = page.locator("#sampleList li")
    expect(shown).to_have_count(1)
    later = _ORIGINAL.replace("0001", "0002")
    _mark_original(library, later)
    before = library.manifest()

    said: list[str] = []
    page.on("dialog", lambda dialog: (said.append(dialog.message), dialog.accept()))
    page.locator("#confirmChk").check()
    with page.expect_event("dialog"):
        page.locator("#runBtn").click()
    expect(shown).to_have_count(2)
    expect(shown.nth(1)).to_contain_text(later)
    assert said[0].startswith("Nothing was deleted: other photos are marked now")
    expect(page.locator("#confirmChk")).not_to_be_checked()
    expect(page.locator("#runBtn")).to_be_disabled()
    expect(page.locator("#statePill")).to_have_text("idle")

    page.locator("#confirmChk").check()
    page.locator("#runBtn").click()
    expect(page.locator("#finalSummary")).to_have_text("Finished: 0 deleted, 2 failed, 1 left out.")
    assert library.manifest() == before
