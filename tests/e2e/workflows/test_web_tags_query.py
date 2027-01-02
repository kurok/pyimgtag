"""WEB-04 (tags) and WEB-05 (query), each compared with the command line."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from tests.e2e.workflows import support as S
from tests.e2e_support import run_cli


def _cli(lib: S.Library, *args: str) -> str:
    with S.isolated_env():
        result = run_cli(*args, "--db", str(lib.db), home=lib.home)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _cli_tags(lib: S.Library) -> dict[str, int]:
    rows = _cli(lib, "tags", "list").split("-\n", 1)[1].splitlines()
    pairs = [line.rsplit(None, 1) for line in rows]
    # A closing "N tag(s)." line follows the table.
    return {pair[0]: int(pair[1]) for pair in pairs if len(pair) == 2 and pair[1].isdigit()}


def _page_tags(page: Page) -> dict[str, int]:
    rows = page.locator("#list .row")
    names = rows.locator(".tag-name").all_inner_texts()
    counts = rows.locator(".cnt").all_inner_texts()
    return {name: int(count.split()[0]) for name, count in zip(names, counts)}


def _row(page: Page, tag: str) -> Locator:
    link = page.get_by_role("link", name=tag, exact=True)
    return page.locator("#list .row").filter(has=link)


def _change(page: Page, tag: str, action: str, value: str | None = None) -> None:
    _row(page, tag).get_by_role("button", name=action).click()
    dialog = page.get_by_role("dialog")
    if value is not None:
        field = dialog.get_by_role("textbox")
        expect(field).to_be_focused()
        field.fill(value)
    dialog.get_by_role("button", name="Merge" if action == "Merge into" else action).click()


@pytest.mark.workflow("WEB-04", case="success", kind="real")
def test_tag_counts_and_changes_agree_with_the_command_line(
    page: Page, library: S.Library, web: str
) -> None:
    page.goto(web + "/tags")
    expect(page.locator("#status")).to_have_text("11 tags")
    assert _page_tags(page) == _cli_tags(library)

    _change(page, "beach", "Rename", "seaside")
    expect(_row(page, "seaside")).to_contain_text("2")
    assert _page_tags(page) == _cli_tags(library)

    _change(page, "dog", "Merge into", "cat")
    expect(_row(page, "cat")).to_contain_text("2")
    assert _page_tags(page) == _cli_tags(library)

    _change(page, "pole", "Delete")
    expect(_row(page, "pole")).to_have_count(0)
    page.reload()
    expect(page.locator("#status")).to_have_text("9 tags")
    assert _page_tags(page) == _cli_tags(library)
    assert library.tags("north.jpg") == []
    assert sorted(library.tags("dog.jpg")) == ["cat", "park"]
    assert library.tags("undated.jpg") == ["seaside"]


@pytest.mark.workflow("WEB-04", case="safety", kind="real")
def test_a_failed_tag_change_keeps_the_dialog_for_a_retry(
    page: Page, library: S.Library, web: str
) -> None:
    before = _cli_tags(library)
    page.goto(web + "/tags")
    with library.locked():
        _change(page, "dog", "Rename", "puppy")
        # The server gives a held database lock a few seconds before failing.
        expect(page.locator("#modal-sub")).to_contain_text("Error:", timeout=30_000)
        expect(page.get_by_role("dialog").get_by_role("textbox")).to_have_value("puppy")
    assert _cli_tags(library) == before
    page.get_by_role("dialog").get_by_role("button", name="Rename").click()
    expect(_row(page, "puppy")).to_be_visible()
    assert library.tags("dog.jpg") == ["puppy", "park"]


@pytest.mark.workflow("WEB-04", case="safety", kind="real")
def test_a_refused_or_cancelled_tag_change_changes_nothing(
    page: Page, library: S.Library, web: str
) -> None:
    before = library.manifest()
    page.goto(web + "/tags")
    _change(page, "dog", "Rename", "dog")
    expect(page.locator("#modal-sub")).to_contain_text("Error:")
    page.keyboard.press("Escape")
    _row(page, "dog").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    expect(page.get_by_role("dialog")).to_be_hidden()
    assert library.manifest() == before


def _search(page: Page, **fields: str) -> None:
    for name, value in fields.items():
        control = page.locator(f"#f_{name}")
        if control.evaluate("el => el.tagName") == "SELECT":
            control.select_option(value)
        else:
            control.fill(value)
    page.get_by_role("button", name="Search").click()


def _files(page: Page) -> Locator:
    return page.locator("#results td.fname a")


def _cli_names(lib: S.Library, *args: str) -> set[str]:
    return {
        Path(line).name
        for line in _cli(lib, "query", "--format", "paths", *args).split("\n")
        if line
    }


@pytest.mark.workflow("WEB-05", case="success", kind="real")
def test_composed_filters_match_the_command_line(page: Page, library: S.Library, web: str) -> None:
    page.goto(web + "/query")
    _search(page, tag="pole", year="2022", sort="shot_asc")
    expect(_files(page)).to_have_text(["north.jpg", "south.jpg"])
    assert _cli_names(library, "--tag", "pole", "--year", "2022") == {"north.jpg", "south.jpg"}

    _search(page, sort="shot_desc", limit="1")
    expect(_files(page)).to_have_text(["south.jpg"])
    expect(page.locator("#count")).to_have_text("Result 1")
    assert len(_cli_names(library, "--tag", "pole", "--year", "2022", "--limit", "1")) == 1

    page.goto(web + "/query")
    _search(page, country="Portugal", bbox="39,-10,40,-9")
    expect(_files(page)).to_have_text(["castle.jpg"])
    assert _cli_names(library, "--country", "Portugal", "--bbox", "39,-10,40,-9") == {"castle.jpg"}

    # The address alone reproduces a search, and the keyboard runs one.
    page.goto(web + "/query?cleanup=delete")
    expect(_files(page)).to_have_text(["cat.jpg"])
    assert _cli_names(library, "--cleanup", "delete") == {"cat.jpg"}
    page.locator("#f_cleanup").select_option("review")
    page.locator("#f_tag").press("Enter")
    expect(_files(page)).to_have_text(["dog.jpg"])


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_no_matches_and_an_empty_library_read_differently(
    page: Page, tmp_path: Path, web: str
) -> None:
    page.goto(web + "/query")
    _search(page, tag="zebra")
    expect(page.locator("#results")).to_contain_text("No images match these filters")
    expect(page.locator("#count")).to_have_text("0 results")

    with S.serve(S.empty_library(tmp_path / "nothing")) as base:
        page.goto(base + "/query")
        _search(page)
        expect(page.locator("#results")).to_contain_text("No photos in the library yet")
        expect(page.locator("#results code")).to_have_text("pyimgtag run --input-dir <folder>")


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_a_value_that_cannot_be_read_is_explained(page: Page, web: str) -> None:
    page.goto(web + "/query")
    _search(page, year="abc")
    expect(page.locator("#count")).to_have_text("Search failed")
    expect(page.get_by_role("alert")).to_contain_text("year")
    expect(page.locator("#f_year")).to_have_value("abc")


def _many(tmp_path: Path, trips: int, others: int = 0) -> S.Library:
    """*trips* photos tagged ``trip`` as ``p001.jpg`` on, then *others* tagged ``home``."""
    lib = S.empty_library(tmp_path / "many")
    with ProgressDB(lib.db) as db:
        for number in range(1, trips + others + 1):
            path = lib.photos / f"p{number:03}.jpg"
            path.write_bytes(b"x")  # the table reads only the database
            tag = "trip" if number <= trips else "home"
            db.mark_done(path, ImageResult(file_path=str(path), file_name=path.name, tags=[tag]))
    return lib


def _names(start: int, stop: int) -> list[str]:
    return [f"p{number:03}.jpg" for number in range(start, stop + 1)]


def _cli_page(lib: S.Library, *args: str) -> list[str]:
    output = _cli(lib, "query", "--format", "paths", *args)
    return [Path(line).name for line in output.splitlines() if line]


def _button(page: Page, name: str) -> Locator:
    return page.get_by_role("button", name=name, exact=True)


def _expect_page(page: Page, start: int, stop: int) -> None:
    expect(page.locator("#count")).to_have_text(f"Results {start}\u2013{stop}")
    expect(_files(page)).to_have_text(_names(start, stop))


@pytest.mark.workflow("WEB-05", case="success", kind="real")
def test_paging_by_keyboard_matches_the_command_line(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=23, others=4)
    previous, following = _button(page, "Previous"), _button(page, "Next")
    filters = ("--tag", "trip", "--limit", "10")
    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, tag="trip", limit="10")
        _expect_page(page, 1, 10)
        expect(previous).to_be_disabled()
        assert _names(1, 10) == _cli_page(lib, *filters)

        following.focus()
        page.keyboard.press("Enter")
        _expect_page(page, 11, 20)
        expect(following).to_be_focused()
        assert _names(11, 20) == _cli_page(lib, *filters, "--offset", "10")

        page.keyboard.press("Enter")
        _expect_page(page, 21, 23)
        expect(following).to_be_disabled()
        expect(previous).to_be_focused()  # the place is not lost at the end
        assert _names(21, 23) == _cli_page(lib, *filters, "--offset", "20")

        page.keyboard.press("Space")
        _expect_page(page, 11, 20)
        expect(page.locator("#f_tag")).to_have_value("trip")
        previous.click()
        _expect_page(page, 1, 10)
        expect(following).to_be_focused()
        assert _names(1, 23) == _cli_page(lib, "--tag", "trip")


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_the_last_page_of_an_exact_multiple_has_no_next(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=20)
    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, limit="10")
        _button(page, "Next").click()
        _expect_page(page, 11, 20)
        expect(_button(page, "Next")).to_be_disabled()

        # One page holds everything: there is nothing to page through.
        for limit in ("20", "10000"):
            _search(page, limit=limit)
            expect(page.locator("#count")).to_have_text("20 results")
            expect(_button(page, "Next")).to_be_hidden()
            expect(_button(page, "Previous")).to_be_hidden()

        # Photos that go away meanwhile do not leave an empty page.
        _search(page, limit="10")
        expect(_button(page, "Next")).to_be_enabled()
        library_rows = "DELETE FROM processed_images WHERE file_path > ?"
        lib.execute(library_rows, lib.path("p007.jpg"))
        _button(page, "Next").click()
        expect(page.locator("#count")).to_have_text("The results changed. 7 results")
        expect(_files(page)).to_have_text(_names(1, 7))


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_the_largest_limit_still_finds_the_next_page(page: Page, tmp_path: Path) -> None:
    lib = S.empty_library(tmp_path / "huge")
    with sqlite3.connect(lib.db) as con:
        con.executemany(
            "INSERT INTO processed_images (file_path, status) VALUES (?, 'ok')",
            [(f"/photos/p{number:05}.jpg",) for number in range(1, 10_002)],
        )
    con.close()
    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, limit="10000")
        expect(page.locator("#count")).to_have_text("Results 1\u201310000", timeout=60_000)
        _button(page, "Next").click()
        expect(page.locator("#count")).to_have_text("Result 10001", timeout=60_000)
        expect(_files(page)).to_have_text(["p10001.jpg"])
        expect(_button(page, "Next")).to_be_disabled()


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_a_new_filter_sort_or_limit_starts_at_the_first_page(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=25, others=5)
    following = _button(page, "Next")
    with S.serve(lib) as base:
        page.goto(base + "/query")

        def second_page() -> None:
            _search(page, tag="trip", sort="path_asc", limit="10")
            following.click()
            _expect_page(page, 11, 20)

        # Through Search, and through a pager button that is pressed instead of it.
        second_page()
        _search(page, limit="5")
        _expect_page(page, 1, 5)
        second_page()
        page.locator("#f_sort").select_option("path_desc")
        following.click()
        expect(_files(page)).to_have_text(_names(16, 25)[::-1])
        expect(page.locator("#count")).to_have_text("Results 1\u201310")
        second_page()
        page.locator("#f_tag").fill("home")
        _button(page, "Previous").click()
        expect(_files(page)).to_have_text(_names(26, 30))
        expect(page.locator("#count")).to_have_text("5 results")


@pytest.mark.workflow("WEB-05", case="safety", kind="simulated")
def test_a_late_page_does_not_replace_a_newer_one(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=25, others=5)
    held: list[Route] = []
    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, tag="trip", limit="10")
        _expect_page(page, 1, 10)
        page.route("**/query/api/images?*offset=10*", held.append)
        with page.expect_request("**/query/api/images?*offset=10*"):
            _button(page, "Next").click()
        _search(page, tag="home")
        expect(_files(page)).to_have_text(_names(26, 30))

        with page.expect_response("**/query/api/images?*offset=10*"):
            held[0].continue_()
        # The held page is a full one, so the script also asks for the row after it.
        page.wait_for_load_state("networkidle")
        expect(page.locator("#count")).to_have_text("5 results")
        expect(_files(page)).to_have_text(_names(26, 30))
        expect(_button(page, "Next")).to_be_hidden()


@pytest.mark.workflow("WEB-05", case="safety", kind="simulated")
def test_a_page_that_fails_to_load_can_be_asked_for_again(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=25)

    def drop(route: Route) -> None:
        route.abort("connectionfailed")

    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, limit="10")
        _button(page, "Next").click()
        _expect_page(page, 11, 20)
        page.route("**/query/api/images?*", drop)
        _button(page, "Next").click()
        expect(page.get_by_role("alert")).to_contain_text("Cannot reach the pyimgtag server")
        expect(page.locator("#count")).to_have_text("Search failed")
        page.unroute("**/query/api/images?*")
        page.get_by_role("button", name="Retry").click()
        _expect_page(page, 21, 25)


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_next_does_not_skip_results_that_have_left_the_list(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=30)
    lib.execute("UPDATE processed_images SET cleanup_class = 'review'")
    with S.serve(lib) as base:
        page.goto(base + "/query?cleanup=review&limit=10")
        _expect_page(page, 1, 10)
        # The ten on screen are decided, as on the review page.
        keep = "UPDATE processed_images SET cleanup_class = 'keep' WHERE file_path <= ?"
        lib.execute(keep, lib.path("p010.jpg"))

        _button(page, "Next").click()
        expect(page.locator("#count")).to_have_text("The results changed. Results 1\u201310")
        expect(_files(page)).to_have_text(_names(11, 20))
        _button(page, "Next").click()
        expect(page.locator("#count")).to_have_text("Results 11\u201320")
        expect(_files(page)).to_have_text(_names(21, 30))


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
@pytest.mark.parametrize("sort", ["path_asc", "judge_desc"])
def test_next_shows_the_first_unseen_photo_when_more_than_a_page_left(
    page: Page, tmp_path: Path, sort: str
) -> None:
    lib = _many(tmp_path, trips=60)
    lib.execute("UPDATE processed_images SET cleanup_class = 'review'")
    # Equal scores, so that the path decides the order.
    lib.execute(
        "INSERT INTO judge_scores "
        "(file_path, scored_at, weighted_score, core_score, visible_score) "
        "SELECT file_path, '2024-01-01', 7.35, 7, 7 FROM processed_images"
    )
    with S.serve(lib) as base:
        page.goto(f"{base}/query?cleanup=review&sort={sort}&limit=10")
        _expect_page(page, 1, 10)
        for start in (11, 21):
            _button(page, "Next").click()
            _expect_page(page, start, start + 9)
        # Everything seen so far is decided: three pages of it.
        keep = "UPDATE processed_images SET cleanup_class = 'keep' WHERE file_path <= ?"
        lib.execute(keep, lib.path("p030.jpg"))

        _button(page, "Next").click()
        expect(page.locator("#count")).to_have_text("The results changed. Results 1\u201310")
        expect(_files(page)).to_have_text(_names(31, 40))
        _expect_address(page, 0)
        _button(page, "Next").click()
        expect(_files(page)).to_have_text(_names(41, 50))
        _expect_address(page, 10)


@pytest.mark.workflow("WEB-05", case="safety", kind="simulated")
def test_next_does_not_repeat_results_when_photos_were_added(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=25)

    def drop(route: Route) -> None:
        route.abort("connectionfailed")

    with S.serve(lib) as base:
        page.goto(base + "/query?limit=10")
        _expect_page(page, 1, 10)
        # The check is made again when a failed Next is retried.
        page.route("**/query/api/images?*", drop)
        _button(page, "Next").click()
        expect(page.get_by_role("alert")).to_be_visible()
        with ProgressDB(lib.db) as db:
            path = lib.photos / "p000.jpg"
            path.write_bytes(b"x")
            db.mark_done(path, ImageResult(file_path=str(path), file_name=path.name))
        page.unroute("**/query/api/images?*")

        page.get_by_role("button", name="Retry").click()
        # What follows the last photo that was on screen, not that photo again.
        expect(page.locator("#count")).to_have_text("The results changed. Results 12\u201321")
        expect(_files(page)).to_have_text(_names(11, 20))
        _button(page, "Previous").click()
        expect(_files(page)).to_have_text(_names(1, 10))
        _button(page, "Previous").click()
        expect(_files(page)).to_have_text(_names(0, 9))


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
@pytest.mark.parametrize("button", ["Previous", "Next"])
def test_an_emptied_page_is_left_in_a_few_requests(page: Page, tmp_path: Path, button: str) -> None:
    lib = _many(tmp_path, trips=40)
    requests: list[str] = []
    with S.serve(lib) as base:
        page.goto(base + "/query?limit=2")
        _expect_page(page, 1, 2)
        for start in range(3, 20, 2):
            _button(page, "Next").click()
            _expect_page(page, start, start + 1)
        lib.execute("DELETE FROM processed_images WHERE file_path > ?", lib.path("p001.jpg"))

        page.on("request", lambda r: requests.append(r.url) if "/api/images" in r.url else None)
        _button(page, button).click()
        expect(page.locator("#count")).to_have_text("The results changed. 1 result")
        expect(_files(page)).to_have_text(_names(1, 1))
        page.wait_for_load_state("networkidle")
        # However far the page was from the first: Next asks for the page and the row
        # before it, then (after asking where the last photo stands) for the page it
        # was on, then for the first one.
        assert len(requests) <= 4, requests


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
@pytest.mark.parametrize("button", ["Previous", "Next"])
def test_the_keyboard_keeps_its_place_when_the_pager_goes_away(
    page: Page, tmp_path: Path, button: str
) -> None:
    lib = _many(tmp_path, trips=15)
    with S.serve(lib) as base:
        page.goto(base + "/query?limit=5")
        _button(page, "Next").click()
        _expect_page(page, 6, 10)
        # Everything now fits on one page.
        page.locator("#f_limit").fill("100")
        _button(page, button).focus()
        page.keyboard.press("Enter")
        expect(page.locator("#count")).to_have_text("15 results")
        expect(page.get_by_role("navigation", name="Result pages")).to_be_hidden()
        expect(page.locator("#count")).to_be_focused()
        # The next Tab goes on into the results, not back to the top of the page.
        page.keyboard.press("Tab")
        expect(_files(page).first).to_be_focused()


def _address(page: Page) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(page.url).query))


def _expect_address(page: Page, offset: int) -> None:
    wanted = rf"[?&]offset={offset}(&|$)" if offset else r"^(?!.*[?&]offset=)"
    expect(page).to_have_url(re.compile(wanted))


@pytest.mark.workflow("WEB-05", case="success", kind="real")
def test_the_address_keeps_the_page_of_results(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=23, others=4)
    following = _button(page, "Next")
    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, tag="trip", sort="path_desc", limit="10")
        expect(_files(page)).to_have_text(_names(14, 23)[::-1])
        _expect_address(page, 0)
        following.click()
        expect(_files(page)).to_have_text(_names(4, 13)[::-1])
        _expect_address(page, 10)
        assert _address(page) == {"tag": "trip", "sort": "path_desc", "limit": "10", "offset": "10"}
        shared = page.url

        # Reload and a shared link show the same page with the same filters.
        for load in (page.reload, lambda: page.goto(shared)):
            load()
            expect(page.locator("#count")).to_have_text("Results 11\u201320")
            expect(_files(page)).to_have_text(_names(4, 13)[::-1])
            expect(page.locator("#f_tag")).to_have_value("trip")
            expect(page.locator("#f_sort")).to_have_value("path_desc")
            expect(page.locator("#f_limit")).to_have_value("10")

        following.click()
        expect(_files(page)).to_have_text(_names(1, 3)[::-1])
        page.go_back()
        expect(page.locator("#count")).to_have_text("Results 11\u201320")
        expect(_files(page)).to_have_text(_names(4, 13)[::-1])
        page.go_forward()
        expect(page.locator("#count")).to_have_text("Results 21\u201323")
        expect(_files(page)).to_have_text(_names(1, 3)[::-1])


@pytest.mark.workflow("WEB-05", case="success", kind="real")
def test_back_brings_back_earlier_filters_and_the_empty_form(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=12, others=3)
    with S.serve(lib) as base:
        page.goto(base + "/query")
        _search(page, tag="trip")
        expect(page.locator("#count")).to_have_text("12 results")
        _search(page, tag="home")
        expect(page.locator("#count")).to_have_text("3 results")

        page.go_back()
        expect(page.locator("#count")).to_have_text("12 results")
        expect(page.locator("#f_tag")).to_have_value("trip")

        # A jump within the page is not another search.
        page.locator("#f_tag").fill("typed")
        page.evaluate("location.hash = 'results'")
        page.wait_for_load_state("networkidle")
        expect(page.locator("#f_tag")).to_have_value("typed")
        page.go_back()
        expect(page.locator("#f_tag")).to_have_value("typed")

        page.go_back()
        expect(page.locator("#count")).to_have_text("")
        expect(page.locator("#f_tag")).to_have_value("")
        expect(_files(page)).to_have_count(0)


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
@pytest.mark.parametrize("offset", ["-5", "abc", "1.5", "1e1", "99999999999999999999", ""])
def test_an_offset_that_is_no_number_shows_the_first_page(
    page: Page, tmp_path: Path, offset: str
) -> None:
    lib = _many(tmp_path, trips=15)
    with S.serve(lib) as base:
        page.goto(f"{base}/query?limit=10&offset={offset}")
        _expect_page(page, 1, 10)
        _expect_address(page, 0)


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
def test_an_offset_past_the_end_shows_the_first_page(page: Page, tmp_path: Path) -> None:
    lib = _many(tmp_path, trips=15)
    with S.serve(lib) as base:
        page.goto(base + "/about")
        page.goto(base + "/query?limit=10&offset=500")
        expect(page.locator("#count")).to_have_text("The results changed. Results 1\u201310")
        _expect_address(page, 0)
        # The address was replaced, not added to: Back leaves the page at once.
        page.go_back()
        expect(page).to_have_url(base + "/about/")


@pytest.mark.workflow("WEB-05", case="safety", kind="real")
@pytest.mark.parametrize("typed_only", [False, True], ids=["searched", "typed"])
def test_the_form_shows_the_search_that_back_returns_to(
    page: Page, tmp_path: Path, typed_only: bool
) -> None:
    """A browser puts old form values back after the script has filled the form."""
    lib = _many(tmp_path, trips=25, others=5)
    with S.serve(lib) as base:
        page.goto(base + "/query?tag=trip&limit=10")
        _expect_page(page, 1, 10)
        _button(page, "Next").click()
        _expect_page(page, 11, 20)
        if typed_only:
            steps = 1
            page.locator("#f_tag").fill("home")
            page.locator("#f_sort").select_option("path_desc")
        else:
            steps = 2
            _search(page, tag="home", sort="path_desc")
            expect(page.locator("#count")).to_have_text("5 results")
        page.goto(base + "/tags")
        expect(page.locator("#status")).to_have_text("2 tags")
        # Several steps at once, as the menu of the Back button does.
        page.evaluate(f"setTimeout(() => history.go(-{steps}))")

        _expect_page(page, 11, 20)
        expect(page.locator("#f_tag")).to_have_value("trip")
        expect(page.locator("#f_sort")).to_have_value("path_asc")
        page.wait_for_load_state("load")
        _button(page, "Next").click()
        expect(_files(page)).to_have_text(_names(21, 25))
