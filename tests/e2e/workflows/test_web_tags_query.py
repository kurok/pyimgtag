"""WEB-04 (tags) and WEB-05 (query), each compared with the command line."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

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
    expect(page.locator("#count")).to_have_text("1 result")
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
