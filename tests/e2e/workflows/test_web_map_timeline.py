"""WEB-10 (map) and WEB-11 (timeline).

Map tiles come from a server of the test's own on loopback. The browser context
refuses any other address, so a page that asked the internet for anything
would fail.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e.workflows import support as S
from tests.e2e_support import run_cli

#: The seeded photos that have coordinates; north and south are the poles.
_WITH_GPS = {"beach.jpg", "castle.jpg", "dog.jpg", "cat.jpg", "north.jpg", "south.jpg"}


@pytest.fixture()
def tiled(library: S.Library) -> Iterator[tuple[str, list[str]]]:
    """A dashboard whose map tiles come from loopback; yields it and the tiles asked."""
    with S.tile_server() as (tiles, asked), S.serve(library, PYIMGTAG_MAP_TILES=tiles) as base:
        yield base, asked


def _markers(page: Page) -> Locator:
    return page.locator(".leaflet-marker-icon")


def _marked(page: Page) -> int:
    """Photos behind the markers now on the map."""
    # Read in one step: every answer of the server replaces the markers.
    titles = _markers(page).evaluate_all("markers => markers.map(m => m.title)")
    return sum(int(title.split()[0]) for title in titles)


#: The middle of every marker is between the upper and the lower edge of the map.
_ALL_INSIDE = """() => {
    const area = document.getElementById('map').getBoundingClientRect();
    const markers = [...document.querySelectorAll('.leaflet-marker-icon')];
    return markers.length > 0 && markers.every(m => {
        const box = m.getBoundingClientRect();
        const middle = box.top + box.height / 2;
        return area.top <= middle && middle <= area.bottom;
    });
}"""


def _cli_names(lib: S.Library, *args: str) -> set[str]:
    with S.isolated_env():
        result = run_cli("query", "--format", "paths", "--db", str(lib.db), *args, home=lib.home)
    assert result.returncode == 0, result.stderr
    return {Path(line).name for line in result.stdout.split("\n") if line}


def _open_map(page: Page, base: str) -> str:
    """Open the map; return the box it first asked the server about."""
    with page.expect_response(lambda r: "/map/api/clusters" in r.url) as first:
        page.goto(base + "/map")
    expect(page.locator("#meta")).to_contain_text("in view")
    return parse_qs(urlsplit(first.value.url).query)["bbox"][0]


@pytest.mark.workflow("WEB-10", case="success", kind="real")
def test_markers_match_a_query_of_the_same_box(
    page: Page, library: S.Library, tiled: tuple[str, list[str]]
) -> None:
    base, asked = tiled
    box = _open_map(page, base)
    # --bbox=... because a box may start with a minus sign.
    expected = _cli_names(library, f"--bbox={box}")
    assert expected == {"beach.jpg", "castle.jpg", "dog.jpg", "cat.jpg"}
    expect(page.locator("#meta")).to_contain_text(f"{len(expected)} photos in view")
    assert _marked(page) == len(expected)
    page.wait_for_function("document.querySelector('.leaflet-tile-loaded') !== null")
    assert asked, "the local tile server was never asked"

    page.get_by_role("button", name="Show as grid").click()
    expect(page.locator("#results td.fname a")).to_have_count(len(expected))
    assert set(page.locator("#results td.fname a").all_inner_texts()) == expected


@pytest.mark.workflow("WEB-10", case="success", kind="real")
def test_a_marker_and_its_photos_open_with_the_keyboard(
    page: Page, tiled: tuple[str, list[str]]
) -> None:
    base, _ = tiled
    _open_map(page, base)
    marker = _markers(page).first
    count = int(marker.get_attribute("title").split()[0])
    marker.focus()
    page.keyboard.press("Enter")
    photos = page.locator(".leaflet-popup .pop-grid img")
    expect(photos).to_have_count(count)
    page.wait_for_function(
        "[...document.querySelectorAll('.pop-grid img')].every(i => i.naturalWidth > 0)"
    )
    photos.first.focus()
    page.keyboard.press("Enter")
    viewer = page.get_by_role("dialog", name="Photo viewer")
    expect(viewer).to_be_focused()
    page.wait_for_function("document.getElementById('lightbox-img').naturalWidth === 320")
    page.keyboard.press("Escape")
    expect(viewer).to_be_hidden()
    expect(photos.first).to_be_focused()


@pytest.mark.workflow("WEB-10", case="safety", kind="real")
def test_the_poles_and_the_date_line_are_on_the_map_and_the_rest_is_counted(
    page: Page, library: S.Library, tiled: tuple[str, list[str]]
) -> None:
    base, _ = tiled
    _open_map(page, base)
    # Ten photos, six with coordinates.
    expect(page.locator("#offmap")).to_have_text("4")
    zoom_out = page.get_by_role("button", name="Zoom out")
    # Leaflet ignores a click while the zoom of the one before is drawn, so the
    # clicks are not counted. force: the last one may meet a disabled button.
    with page.expect_response(lambda r: "/map/api/clusters?zoom=0&" in r.url):

        def all_the_way_out() -> bool:
            if "leaflet-disabled" in (zoom_out.get_attribute("class") or ""):
                return True
            zoom_out.click(force=True)
            return False

        S.wait_until(all_the_way_out, "the smallest zoom")
    # The markers of the zoom before stay until that answer is drawn.
    page.wait_for_function(_ALL_INSIDE)
    expect(page.locator("#meta")).to_contain_text("6 photos in view")
    assert _marked(page) == 6
    assert _cli_names(library, "--bbox=-90,-180,90,180") == _WITH_GPS


@pytest.mark.workflow("WEB-10", case="safety", kind="real")
def test_a_library_without_coordinates_says_so(page: Page, tmp_path: Path) -> None:
    with (
        S.tile_server() as (tiles, _),
        S.serve(S.empty_library(tmp_path), PYIMGTAG_MAP_TILES=tiles) as base,
    ):
        page.goto(base + "/map")
        expect(page.locator("#meta")).to_contain_text("No photos have coordinates yet")
        expect(_markers(page)).to_have_count(0)


@pytest.mark.workflow("WEB-10", case="safety", kind="real")
def test_markers_are_drawn_when_no_tile_can_be_had(page: Page, web: str) -> None:
    # ``web`` points the tiles at a closed port: offline, the map is blank
    # but the photos are still placed on it.
    _open_map(page, web)
    assert _marked(page) == 4
    expect(page.locator(".leaflet-tile-loaded")).to_have_count(0)


# -- timeline -----------------------------------------------------------------

_MONTHS = {"2022-06": 2, "2023-11": 1, "2024-03": 3, "2024-04": 1, "2024-08": 1}


def _bar(page: Page, period: str) -> Locator:
    return page.get_by_role("button", name=re.compile(f"^{period}: "))


@pytest.mark.workflow("WEB-11", case="success", kind="real")
def test_months_days_and_photos_match_the_database(
    page: Page, library: S.Library, web: str
) -> None:
    stored = dict(
        library.query(
            "SELECT substr(image_date, 1, 7), COUNT(*) FROM processed_images"
            " WHERE image_date IS NOT NULL GROUP BY 1"
        )
    )
    assert stored == _MONTHS
    page.goto(web + "/timeline")
    expect(page.locator("#meta")).to_have_text("8 dated photos · 5 months")
    bars = page.locator("#months-chart .bar")
    expect(bars).to_have_count(len(_MONTHS))
    for period, count in _MONTHS.items():
        expect(_bar(page, period)).to_have_attribute("title", re.compile(rf"\b{count} photos?\b"))

    _bar(page, "2024-03").click()
    expect(page.locator("#days-chart .bar")).to_have_count(2)
    _bar(page, "2024-03-17").click()
    photos = page.locator("#day-grid .photos a")
    expect(photos).to_have_text(["castle.jpg", "beach.jpg"])

    with page.expect_popup() as opened:
        photos.filter(has_text="beach.jpg").click()
    expect(opened.value.locator("#grid .img-name")).to_have_text(["beach.jpg"])
    page.get_by_role("link", name="Open this day in Query").click()
    expect(page.locator("#results td.fname a")).to_have_count(2)


@pytest.mark.workflow("WEB-11", case="success", kind="real")
def test_the_chart_is_walked_with_the_keyboard(page: Page, web: str) -> None:
    page.goto(web + "/timeline")
    _bar(page, "2024-03").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#days-chart .bar")).to_have_count(2)
    _bar(page, "2024-03-18").focus()
    page.keyboard.press(" ")
    expect(page.locator("#day-grid .photos a")).to_have_text(["clip.mp4"])


@pytest.mark.workflow("WEB-11", case="safety", kind="real")
def test_undated_photos_are_not_given_a_date_by_the_page(
    page: Page, library: S.Library, web: str
) -> None:
    before = library.manifest()
    page.goto(web + "/timeline")
    # Ten photos, two of them (undated.jpg and broken.jpg) without a date.
    expect(page.locator("#meta")).to_have_text("8 dated photos · 5 months")
    for period in _MONTHS:
        _bar(page, period).click()
        expect(page.locator("#days-chart .bar").first).to_be_visible()
        expect(page.locator("#content")).not_to_contain_text("undated.jpg")
    assert library.manifest() == before


@pytest.mark.workflow("WEB-11", case="safety", kind="simulated")
def test_a_run_over_files_without_exif_dates_leaves_them_undated(
    page: Page, tmp_path: Path
) -> None:
    lib = S.empty_library(tmp_path)
    for name in ("one.jpg", "two.png"):
        S.write_picture(lib.photos / name, name)
        # An old file time, which must not be taken for the capture date.
        os.utime(lib.photos / name, (946_684_800, 946_684_800))
    with S.gated_ollama() as model:
        model.answer(2)
        args = ("run", "--input-dir", str(lib.photos), "--db", str(lib.db), "--no-web")
        with S.isolated_env():
            result = run_cli(*args, "--ollama-url", model.url, home=lib.home)
    assert result.returncode == 0, result.stderr
    assert lib.query("SELECT status, image_date FROM processed_images") == [("ok", None)] * 2
    with S.serve(lib) as base:
        page.goto(base + "/timeline")
        expect(page.locator("#meta")).to_have_text("empty library")
        expect(page.locator("#content")).to_contain_text("No dated photos yet")
        expect(page.locator(".chart .bar")).to_have_count(0)
