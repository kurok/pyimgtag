"""WEB-08 (judge scores) and WEB-09 (insights and its HTML export)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from tests.e2e.workflows import support as S


def _names(page: Page) -> Locator:
    return page.locator("#grid .img-name")


def _range(page: Page, low: str, high: str) -> None:
    page.locator("#minRating").fill(low)
    page.locator("#maxRating").fill(high)
    page.locator("#maxRating").press("Tab")


@pytest.mark.workflow("WEB-08", case="success", kind="real")
def test_scores_are_ordered_and_each_shows_its_detail(
    page: Page, library: S.Library, web: str
) -> None:
    page.goto(web + "/judge")
    expect(_names(page)).to_have_text(["beach.jpg", "castle.jpg", "dog.jpg"])
    expect(page.locator("#grid .img-judge")).to_have_text(["9/10", "7/10", "4/10"])
    card = page.locator("#grid .img-card").first
    expect(card).to_contain_text("Verdict for beach.jpg")
    expect(card).to_contain_text("Reason for beach.jpg")
    expect(card).to_contain_text("2024-03-17")

    page.locator("#sortSel").select_option("rating_asc")
    expect(_names(page)).to_have_text(["dog.jpg", "castle.jpg", "beach.jpg"])

    opener = page.get_by_role("button", name="Open beach.jpg")
    opener.focus()
    page.keyboard.press("Enter")
    page.wait_for_function("document.getElementById('lightboxImg').naturalWidth === 320")
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()

    _range(page, "5", "8")
    expect(_names(page)).to_have_text(["castle.jpg"])
    expect(page.locator("#count")).to_have_text("1 scored")


@pytest.mark.workflow("WEB-08", case="safety", kind="real")
def test_photos_without_a_score_are_left_out(
    page: Page, library: S.Library, web: str, tmp_path: Path
) -> None:
    page.goto(web + "/judge")
    # Ten photos, three scored.
    expect(page.locator("#count")).to_have_text("3 scored")
    expect(_names(page)).to_have_count(3)
    _range(page, "10", "10")
    expect(page.locator("#grid")).to_contain_text("No photos match these filters")

    library.execute("DELETE FROM judge_scores")
    page.reload()
    expect(page.locator("#count")).to_have_text("0 scored")
    expect(page.locator("#grid")).to_contain_text("No photos scored yet")


def _stat(page: Page, label: str) -> Locator:
    card = page.locator(".stat-card").filter(has=page.get_by_text(label, exact=True))
    return card.locator(".stat-val")


def _histogram(page: Page) -> dict[int, int]:
    """Photos per judge score, as drawn; scores nobody has are left out."""
    bars = {
        int(bar.locator("span").inner_text()): int(bar.locator("b").inner_text())
        for bar in page.locator(".hist > div").all()
    }
    return {score: count for score, count in bars.items() if count}


def _table(page: Page, title: str) -> dict[str, int]:
    box = page.locator("div").filter(has=page.locator(f"xpath=./h3[normalize-space()='{title}']"))
    cells = box.locator("tbody tr")
    expect(cells.first).to_be_visible()
    return {
        row.locator("td").nth(0).inner_text(): int(row.locator("td").nth(1).inner_text())
        for row in cells.all()
    }


@pytest.mark.workflow("WEB-09", case="success", kind="real")
def test_the_totals_and_the_export_agree_with_the_database(
    page: Page, library: S.Library, web: str, tmp_path: Path
) -> None:
    def count(where: str = "1") -> str:
        return str(library.query(f"SELECT COUNT(*) FROM processed_images WHERE {where}")[0][0])

    page.goto(web + "/insights")
    expect(_stat(page, "photos in database")).to_have_text(count())
    expect(_stat(page, "tagged ok")).to_have_text(count("status = 'ok'"))
    expect(_stat(page, "errors")).to_have_text(count("status = 'error'"))
    expect(_stat(page, "photos with a capture date")).to_have_text(count("image_date IS NOT NULL"))
    expect(_stat(page, "judged photos")).to_have_text("3")
    scores = dict(library.query("SELECT weighted_score, COUNT(*) FROM judge_scores GROUP BY 1"))
    assert _histogram(page) == scores

    years = dict(
        library.query(
            "SELECT substr(image_date, 1, 4), COUNT(*) FROM processed_images"
            " WHERE image_date IS NOT NULL GROUP BY 1"
        )
    )
    assert _table(page, "Photos per year") == years == {"2022": 2, "2023": 1, "2024": 5}
    tags: dict[str, int] = {}
    for (raw,) in library.query("SELECT tags FROM processed_images WHERE tags IS NOT NULL"):
        for tag in json.loads(raw):
            tags[tag] = tags.get(tag, 0) + 1
    shown = _table(page, "Top tags")
    assert shown == {tag: tags[tag] for tag in shown}
    assert len(shown) == min(10, len(tags))
    assert _table(page, "Top cities") == dict(
        library.query(
            "SELECT nearest_city, COUNT(*) FROM processed_images"
            " WHERE nearest_city IS NOT NULL GROUP BY 1"
        )
    )

    with page.expect_download() as download:
        page.get_by_role("link", name="Export HTML").click()
    saved = tmp_path / download.value.suggested_filename
    download.value.save_as(saved)
    report = saved.read_text("utf-8")
    assert saved.name == "pyimgtag-insights.html"
    assert report.count("data:image/jpeg;base64,") == 3
    assert "http://" not in report and "https://" not in report
    export = page.context.new_page()
    export.set_content(report)
    body = export.locator("body")
    for text in ("photos in database", "beach.jpg", "Lisbon", "2024-03-17"):
        expect(body).to_contain_text(text)
    totals = export.inner_text("body")
    assert f"{count()}\nphotos in database" in totals.replace("\n\n", "\n")
    assert _table(export, "Photos per year") == years
    assert _table(export, "Top tags") == shown
    assert _histogram(export) == scores


@pytest.mark.workflow("WEB-09", case="safety", kind="real")
def test_a_photo_that_has_gone_leaves_a_placeholder(
    page: Page, library: S.Library, web: str, tmp_path: Path
) -> None:
    (library.photos / "beach.jpg").unlink()
    page.goto(web + "/insights")
    expect(page.locator(".photos .img-thumb-fallback")).to_have_text("beach.jpg")
    expect(page.locator(".photos img")).to_have_count(2)
    with page.expect_download() as download:
        page.get_by_role("link", name="Export HTML").click()
    saved = tmp_path / "report.html"
    download.value.save_as(saved)
    report = saved.read_text("utf-8")
    assert report.count("data:image/jpeg;base64,") == 2
    assert "beach.jpg" in report


@pytest.mark.workflow("WEB-09", case="safety", kind="real")
def test_an_empty_library_has_no_charts(page: Page, tmp_path: Path) -> None:
    with S.serve(S.empty_library(tmp_path)) as base:
        page.goto(base + "/insights")
        expect(page.locator("#content")).to_contain_text("Nothing tagged yet")
        expect(page.locator(".stat-card")).to_have_count(0)


@pytest.mark.workflow("WEB-09", case="safety", kind="simulated")
@pytest.mark.parametrize("failure", ["server error", "no server"])
def test_a_report_that_fails_to_load_says_so_and_can_be_retried(
    page: Page, web: str, failure: str
) -> None:
    def fail(route: Route) -> None:
        if failure == "no server":
            route.abort("connectionfailed")
        else:
            route.fulfill(status=500, json={"detail": "database is locked"})

    reason = "Cannot reach" if failure == "no server" else "database is locked"
    page.route("**/insights/api/insights*", fail)
    page.goto(web + "/insights")
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text(reason)
    expect(page.locator("#meta")).to_have_text("could not load insights")
    expect(page.locator("#content")).not_to_contain_text("Nothing tagged yet")

    page.unroute("**/insights/api/insights*")
    alert.get_by_role("button", name="Retry").click()
    expect(_stat(page, "tagged ok")).to_have_text("9")
    expect(alert).to_have_count(0)


@pytest.mark.workflow("WEB-09", case="safety", kind="simulated")
def test_a_late_failure_does_not_replace_a_newer_report(page: Page, web: str) -> None:
    held: list[Route] = []
    page.goto(web + "/insights")
    expect(_stat(page, "tagged ok")).to_have_text("9")
    page.route("**/insights/api/insights?top=5", held.append)
    with page.expect_request("**/insights/api/insights?top=5"):
        page.locator("#topSel").select_option("5")
    with page.expect_response("**/insights/api/insights?top=25"):
        page.locator("#topSel").select_option("25")

    with page.expect_event("requestfailed"):
        held[0].abort("connectionfailed")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("alert")).to_have_count(0)
    expect(_stat(page, "tagged ok")).to_have_text("9")
