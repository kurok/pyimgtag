"""All 14 destinations: populated, empty, by keyboard and on a narrow screen."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.workflows import support as S

#: path -> (nav label, text with the seeded library, text with an empty one).
DESTINATIONS = {
    "/": ("Dashboard", "13 photo(s) tagged", "0 photo(s) tagged"),
    "/review": ("Review", "13 images · 1 errors", "No photos tagged yet"),
    "/faces": ("Faces", "2 person(s)", "0 person(s)"),
    "/tags": ("Tags", "12 tags", "No tags yet"),
    "/query": ("Query", "beach.jpg", "No photos in the library yet"),
    "/search": ("Search", "No semantic index yet", "No semantic index yet"),
    "/events": ("Events", "8 event(s)", "No events yet"),
    "/judge": ("Judge", "3 scored", "No photos scored yet"),
    "/insights": ("Insights", "13 photos in database", "Nothing tagged yet"),
    "/map": ("Map", "photos in view", "No photos have coordinates yet"),
    "/timeline": ("Timeline", "8 dated photos", "No dated photos yet"),
    "/dedup": ("Dedup", "1 group(s)", "No duplicates found"),
    "/edit": ("Edit", "Delete photos marked for cleanup", "Delete photos marked for cleanup"),
    "/about": ("About", "check disabled", "check disabled"),
}


@pytest.fixture()
def full(library: S.Library) -> Iterator[str]:
    """A dashboard on a library that has something for every page."""
    S.add_events(library)
    S.add_duplicates(library)
    with S.tile_server() as (tiles, _), S.serve(library, PYIMGTAG_MAP_TILES=tiles) as base:
        yield base


def _arrive(page: Page, path: str) -> None:
    """Do what a page needs before it shows its content."""
    if path == "/query":
        page.get_by_role("button", name="Search").click()
    elif path == "/search":
        page.locator("#q").fill("a beach")
        page.locator("#q").press("Enter")


def _expect_current(page: Page, label: str) -> None:
    expect(page.locator("nav.nav a.nav-link[aria-current=page]")).to_have_text(label)


def _watch_requests(page: Page) -> list[str]:
    """Note every request of *page* that the server refused or failed."""
    failed: list[str] = []
    page.on("response", lambda r: r.status >= 400 and failed.append(f"{r.status} {r.url}"))
    return failed


def _assert_clean(page: Page, failed: list[str]) -> None:
    errors = page.console_errors  # type: ignore[attr-defined]
    if not shutil.which("ffmpeg"):
        # Without FFmpeg the video has no still frame. That one request may
        # fail; any other failed request is still in the list.
        failed = [f for f in failed if not ("/review/thumbnail" in f and "clip.mp4" in f)]
        errors = [e for e in errors if "status of 404" not in e]
    assert not failed, failed
    assert not errors, errors


def _tour(page: Page, base: str, column: int) -> None:
    page.goto(base + "/")
    for path, spec in DESTINATIONS.items():
        page.locator("nav.nav").get_by_role("link", name=spec[0], exact=True).click()
        _expect_current(page, spec[0])
        _arrive(page, path)
        expect(page.locator("body")).to_contain_text(spec[column])


def test_every_destination_shows_the_seeded_library(page: Page, full: str) -> None:
    failed = _watch_requests(page)
    _tour(page, full, 1)
    _assert_clean(page, failed)


def test_every_destination_says_that_an_empty_library_is_empty(page: Page, tmp_path: Path) -> None:
    failed = _watch_requests(page)
    # The map asks for tiles even when it has no photos to put on them.
    nothing = S.empty_library(tmp_path)
    with S.tile_server() as (tiles, _), S.serve(nothing, PYIMGTAG_MAP_TILES=tiles) as base:
        _tour(page, base, 2)
    _assert_clean(page, failed)


def test_every_destination_is_reached_with_the_keyboard(page: Page, full: str) -> None:
    page.goto(full + "/")
    for path, (label, populated, _) in DESTINATIONS.items():
        link = page.locator("nav.nav").get_by_role("link", name=label, exact=True)
        # Tab wraps at the end of the document, so the link comes round.
        for _press in range(300):
            page.keyboard.press("Tab")
            if link.evaluate("el => el === document.activeElement"):
                break
        else:
            pytest.fail(f"Tab never reached the {label} link")
        page.keyboard.press("Enter")
        _expect_current(page, label)
        page.wait_for_load_state("load")
        if path not in ("/query", "/search"):
            expect(page.locator("body")).to_contain_text(populated)


@pytest.mark.parametrize("column", [1, 2], ids=["populated", "empty"])
def test_every_destination_fits_a_narrow_screen(
    page: Page, tmp_path: Path, library: S.Library, column: int
) -> None:
    if column == 1:
        S.add_events(library)
        S.add_duplicates(library)
    else:
        library = S.empty_library(tmp_path / "nothing")
    page.set_viewport_size({"width": 390, "height": 800})
    failed = _watch_requests(page)
    with S.tile_server() as (tiles, _), S.serve(library, PYIMGTAG_MAP_TILES=tiles) as base:
        page.goto(base + "/")
        for path, spec in DESTINATIONS.items():
            # A click scrolls the sideways navigation to the link first.
            page.locator("nav.nav").get_by_role("link", name=spec[0], exact=True).click()
            _expect_current(page, spec[0])
            _arrive(page, path)
            expect(page.locator("body")).to_contain_text(spec[column])
            width = page.evaluate("document.documentElement.scrollWidth")
            assert width <= 390, f"{path} scrolls sideways: {width}px"
            active = page.locator("nav.nav a.nav-link[aria-current=page]").bounding_box()
            assert active and active["x"] >= 0 and active["x"] + active["width"] <= 390, path
    _assert_clean(page, failed)
