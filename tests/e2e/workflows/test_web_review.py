"""WEB-02 (the review page) and CLI-08 (``pyimgtag review``)."""

from __future__ import annotations

import os
import socket
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import requests
from playwright.sync_api import Locator, Page, expect

from tests.e2e.workflows import support as S
from tests.e2e_support import free_port, run_cli

_ALL = [
    "beach.jpg",
    "broken.jpg",
    "castle.jpg",
    "cat.jpg",
    "clip.mp4",
    "dog.jpg",
    "north.jpg",
    "sign.jpg",
    "south.jpg",
    "undated.jpg",
]


def _names(page: Page) -> Locator:
    return page.locator("#grid .img-name")


def _card(page: Page, name: str) -> Locator:
    title = page.locator(".img-name").get_by_text(name, exact=True)
    return page.locator("#grid .img-card").filter(has=title)


def _tag_input(page: Page, name: str) -> Locator:
    return page.get_by_role("textbox", name=f"Add a tag to {name}")


def _chips(page: Page, name: str) -> Locator:
    return _card(page, name).locator(".tag-chip-label")


def _add_tag(page: Page, name: str, tag: str) -> None:
    _tag_input(page, name).fill(tag)
    _tag_input(page, name).press("Enter")


@pytest.mark.workflow("WEB-02", case="success", kind="real")
def test_filters_and_sorting_choose_what_is_shown(page: Page, web: str) -> None:
    page.goto(web + "/review")
    expect(_names(page)).to_have_text(_ALL)
    expect(page.locator("#count")).to_have_text("10 shown")
    for pill, names in (
        ("Delete", ["cat.jpg"]),
        ("Review", ["dog.jpg"]),
        ("Errors", ["broken.jpg"]),
    ):
        page.locator(".pill", has_text=pill).click()
        expect(_names(page)).to_have_text(names)
    expect(_card(page, "broken.jpg")).to_contain_text("Could not parse JSON")
    page.locator(".pill", has_text="All").click()
    page.locator("#sortSel").select_option(label="Name (Z→A)")
    expect(_names(page)).to_have_text(_ALL[::-1])


@pytest.mark.workflow("WEB-02", case="success", kind="real")
def test_a_photo_and_a_video_are_previewed(page: Page, web: str) -> None:
    page.goto(web + "/review")
    page.get_by_role("button", name="Open beach.jpg").click()
    viewer = page.get_by_role("dialog", name="Photo viewer")
    expect(viewer).to_be_visible()
    page.wait_for_function("document.getElementById('lightboxImg').naturalWidth === 320")
    viewer.get_by_role("button", name="Close").click()
    expect(viewer).to_be_hidden()

    page.get_by_role("button", name="Open clip.mp4").click()
    expect(page.get_by_role("dialog", name="Video viewer")).to_be_visible()
    # The clip itself is decoded, so /review/video delivered a playable file.
    page.wait_for_function("document.getElementById('lightboxVideo').videoWidth === 160")

    # Without Apple Photos the original opens in a tab of its own.
    page.keyboard.press("Escape")
    with page.expect_popup() as popup:
        _card(page, "beach.jpg").get_by_role("link", name="Open original").click()
    popup.value.wait_for_load_state()
    assert "/review/original?path=" in popup.value.url


@pytest.mark.workflow("WEB-02", case="success", kind="real")
def test_keywords_and_cleanup_state_are_saved(page: Page, library: S.Library, web: str) -> None:
    page.goto(web + "/review")
    _add_tag(page, "dog.jpg", "golden")
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park", "golden"])
    _card(page, "dog.jpg").get_by_role("button", name="Remove tag park").click()
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "golden"])
    _card(page, "dog.jpg").get_by_role("button", name="Delete", exact=True).click()
    expect(_card(page, "dog.jpg").locator(".img-badge")).to_have_text("DELETE")

    assert library.tags("dog.jpg") == ["dog", "golden"]
    assert library.cleanup("dog.jpg") == "delete"
    page.reload()
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "golden"])
    expect(_card(page, "dog.jpg").locator(".img-badge")).to_have_text("DELETE")

    _card(page, "dog.jpg").get_by_role("button", name="Keep").click()
    expect(_card(page, "dog.jpg").locator(".img-badge")).to_have_count(0)
    assert library.cleanup("dog.jpg") is None


@pytest.mark.workflow("WEB-02", case="safety", kind="real")
def test_a_failed_save_keeps_the_typed_keyword_for_a_retry(
    page: Page, library: S.Library, web: str
) -> None:
    page.goto(web + "/review")
    expect(_names(page)).to_have_count(10)
    with library.locked():
        with page.expect_event("dialog", timeout=30_000) as refused:
            _add_tag(page, "dog.jpg", "golden")
        assert refused.value.message.startswith("Failed to add tag:")
        refused.value.accept()
        expect(_tag_input(page, "dog.jpg")).to_have_value("golden")
        with page.expect_event("dialog", timeout=30_000) as refused:
            _card(page, "cat.jpg").get_by_role("button", name="Keep").click()
        assert refused.value.message.startswith("Failed to update:")
        refused.value.accept()
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park"])
    assert library.tags("dog.jpg") == ["dog", "park"]
    assert library.cleanup("cat.jpg") == "delete"

    _tag_input(page, "dog.jpg").press("Enter")
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park", "golden"])
    assert library.tags("dog.jpg") == ["dog", "park", "golden"]


@pytest.mark.workflow("WEB-02", case="safety", kind="real")
def test_what_is_not_confirmed_is_not_saved(page: Page, library: S.Library, web: str) -> None:
    before = library.manifest()
    page.goto(web + "/review")
    _tag_input(page, "dog.jpg").fill("abandoned")
    page.get_by_role("button", name="Open dog.jpg").click()
    page.keyboard.press("Escape")
    expect(page.locator("#lightbox")).to_be_hidden()
    page.reload()
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park"])
    expect(_tag_input(page, "dog.jpg")).to_have_value("")
    assert library.manifest() == before


@pytest.mark.workflow("WEB-02", case="safety", kind="real")
def test_the_keyboard_keeps_its_place(page: Page, library: S.Library, web: str) -> None:
    page.goto(web + "/review")
    thumbnail = page.get_by_role("button", name="Open beach.jpg")
    thumbnail.focus()
    page.keyboard.press("Enter")
    viewer = page.get_by_role("dialog", name="Photo viewer")
    expect(viewer.get_by_role("button", name="Close")).to_be_focused()
    for _press in range(6):
        page.keyboard.press("Tab")
        assert page.evaluate("!!document.activeElement.closest('#lightbox')")
    page.keyboard.press("Escape")
    expect(thumbnail).to_be_focused()

    _tag_input(page, "dog.jpg").focus()
    page.keyboard.type("golden")
    page.keyboard.press("Enter")
    expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park", "golden"])
    expect(_tag_input(page, "dog.jpg")).to_be_focused()

    delete = _card(page, "dog.jpg").get_by_role("button", name="Delete", exact=True)
    delete.focus()
    page.keyboard.press("Enter")
    expect(_card(page, "dog.jpg").locator(".img-badge")).to_have_text("DELETE")
    expect(delete).to_be_focused()


@contextmanager
def _read_only(folder: Path) -> Iterator[None]:
    files = list(folder.iterdir())
    for path in files:
        path.chmod(stat.S_IRUSR)
    folder.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        yield
    finally:
        folder.chmod(stat.S_IRWXU)
        for path in files:
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)


@pytest.mark.workflow("WEB-02", case="safety", kind="real")
def test_reviewing_read_only_photos_changes_only_the_database(
    page: Page, library: S.Library, web: str
) -> None:
    hashes = library.hashes()
    times = {p.name: p.stat().st_mtime_ns for p in library.photos.iterdir()}
    with _read_only(library.photos):
        page.goto(web + "/review")
        _add_tag(page, "beach.jpg", "golden")
        expect(_chips(page, "beach.jpg")).to_have_text(["beach", "sunset", "golden"])
        _card(page, "beach.jpg").get_by_role("button", name="Review", exact=True).click()
        expect(_card(page, "beach.jpg").locator(".img-badge")).to_have_text("REVIEW")
        page.get_by_role("button", name="Open beach.jpg").click()
        page.wait_for_function("document.getElementById('lightboxImg').naturalWidth === 320")
    assert library.tags("beach.jpg") == ["beach", "sunset", "golden"]
    assert library.cleanup("beach.jpg") == "review"
    assert library.hashes() == hashes
    assert {p.name: p.stat().st_mtime_ns for p in library.photos.iterdir()} == times


@pytest.mark.workflow("CLI-08", case="success", kind="real")
def test_review_serves_on_loopback_and_an_edit_survives_a_restart(
    page: Page, library: S.Library
) -> None:
    port = free_port()
    with S.cli_server(library, "review", port=port) as base:
        health = requests.get(f"{base}/health", timeout=10).json()
        assert health["ok"] and health["db"] == str(library.db)
        log = next(library.home.glob("cli-*.log")).read_text("utf-8")
        assert f"running on http://127.0.0.1:{port}" in log
        page.goto(base + "/review")
        _add_tag(page, "dog.jpg", "kept")
        expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park", "kept"])
    assert not S.healthy(base)
    with S.cli_server(library, "review", port=port):
        page.reload()
        expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park", "kept"])
    assert library.tags("dog.jpg") == ["dog", "park", "kept"]


@pytest.mark.workflow("CLI-08", case="safety", kind="real")
def test_review_says_that_the_port_is_taken(library: S.Library) -> None:
    before = library.manifest()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        args = ("review", "--db", str(library.db), "--port", str(port), "--no-browser")
        with S.isolated_env():
            result = run_cli(*args, home=library.home, timeout=60)
    assert result.returncode == 1, result.stderr
    assert f"could not start review server on 127.0.0.1:{port}" in result.stderr
    assert library.manifest() == before


@pytest.mark.workflow("CLI-08", case="safety", kind="real")
def test_review_works_without_ffmpeg_and_exiftool(
    page: Page, library: S.Library, tmp_path: Path
) -> None:
    nothing = tmp_path / "empty-path"
    nothing.mkdir()
    with S.cli_server(library, "review", env={"PATH": str(nothing)}) as base:
        page.goto(base + "/review")
        # No ffmpeg, no poster: the clip gets a labelled placeholder instead.
        expect(page.locator(".img-thumb-fallback")).to_have_text("clip.mp4")
        page.get_by_role("button", name="Open clip.mp4").click()
        page.wait_for_function("document.getElementById('lightboxVideo').videoWidth === 160")
        page.keyboard.press("Escape")
        _add_tag(page, "dog.jpg", "kept")
        expect(_chips(page, "dog.jpg")).to_have_text(["dog", "park", "kept"])
    assert library.tags("dog.jpg") == ["dog", "park", "kept"]


@pytest.mark.workflow("CLI-08", case="safety", kind="simulated")
def test_review_without_uvicorn_says_what_to_install(library: S.Library, tmp_path: Path) -> None:
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "uvicorn.py").write_text("raise ImportError('not installed')\n", encoding="utf-8")
    source = Path(__file__).resolve().parents[3] / "src"
    args = ("review", "--db", str(library.db), "--port", str(free_port()), "--no-browser")
    with S.isolated_env():
        result = run_cli(
            *args,
            home=library.home,
            env={"PYTHONPATH": os.pathsep.join([str(shim), str(source)])},
            timeout=60,
        )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "pip install 'pyimgtag[review]'" in result.stderr
