"""WEB-06 (semantic search) and WEB-07 (events).

The similar-image tests write small vectors of their own into the index, so
they need no model. :func:`test_text_and_similar_search_with_the_real_model`
runs the real CLIP files and is skipped unless ``PYIMGTAG_E2E_SEARCH_MODEL_DIR``
names a directory that has them; nothing here downloads a model.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from playwright.sync_api import Locator, Page, Route, expect

from pyimgtag.progress_db import ProgressDB
from tests.e2e.workflows import support as S
from tests.e2e_support import run_cli

#: How alike each photo is to beach.jpg, as the cosine of the stored vectors.
_LIKENESS = {"beach.jpg": 1.0, "castle.jpg": 0.9, "cat.jpg": 0.2, "dog.jpg": 0.6}


def _vector(cosine: float) -> np.ndarray:
    return np.array([cosine, (1 - cosine**2) ** 0.5], dtype=np.float32)


def _index(lib: S.Library) -> None:
    with ProgressDB(lib.db) as db:
        for name, cosine in _LIKENESS.items():
            db.upsert_embedding(lib.photos / name, "test-vectors", _vector(cosine))


def _hits(page: Page) -> Locator:
    return page.locator("#grid .card-name")


def _search(page: Page, text: str) -> None:
    page.locator("#q").fill(text)
    page.locator("#q").press("Enter")


@pytest.mark.workflow("WEB-06", case="success", kind="simulated")
def test_more_like_this_ranks_by_the_stored_vectors(
    page: Page, library: S.Library, web: str
) -> None:
    _index(library)
    page.goto(web + "/review")
    page.get_by_role("button", name="Open beach.jpg").click()
    page.get_by_role("link", name="More like this").click()
    expect(page.locator("#status")).to_have_text("3 results like beach.jpg")
    expect(_hits(page)).to_have_text(["castle.jpg", "dog.jpg", "cat.jpg"])

    # Filters narrow the candidates; the order stays the vectors'.
    page.locator("#f-tag").fill("dog")
    page.locator("#go").click()
    expect(_hits(page)).to_have_text(["dog.jpg"])


@pytest.mark.workflow("WEB-06", case="success", kind="simulated")
def test_results_open_and_chain_with_the_keyboard(page: Page, library: S.Library, web: str) -> None:
    _index(library)
    page.goto(f"{web}/search?similar_to={library.path('beach.jpg')}")
    expect(_hits(page)).to_have_count(3)
    first = page.get_by_role("button", name="Open castle.jpg")
    first.focus()
    page.keyboard.press("Enter")
    more = page.get_by_role("button", name="More like this")
    expect(more).to_be_focused()
    page.keyboard.press("Escape")
    expect(first).to_be_focused()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    expect(page.locator("#status")).to_have_text("3 results like castle.jpg")
    expect(_hits(page).first).to_have_text("beach.jpg")


@pytest.mark.workflow("WEB-06", case="success", kind="real")
def test_text_and_similar_search_with_the_real_model(page: Page, tmp_path: Path) -> None:
    models = os.environ.get("PYIMGTAG_E2E_SEARCH_MODEL_DIR")
    if not models:
        pytest.skip("set PYIMGTAG_E2E_SEARCH_MODEL_DIR to a directory with the CLIP files")
    pytest.importorskip("onnxruntime", reason="install with: pip install 'pyimgtag[search]'")
    pytest.importorskip("tokenizers", reason="install with: pip install 'pyimgtag[search]'")
    lib = S.empty_library(tmp_path)
    colours = {
        "red.png": (220, 20, 20),
        "green.png": (20, 160, 40),
        "blue.png": (20, 40, 220),
        "dark-red.png": (170, 10, 10),
    }
    for name, colour in colours.items():
        Image.new("RGB", (224, 224), colour).save(lib.photos / name)
    with S.isolated_env():
        indexed = run_cli(
            "index",
            "--input-dir",
            str(lib.photos),
            "--db",
            str(lib.db),
            "--model-dir",
            models,
            home=lib.home,
            timeout=300,
        )
    assert indexed.returncode == 0, indexed.stderr

    with S.serve(lib, PYIMGTAG_SEARCH_MODEL_DIR=models) as base:
        page.goto(base + "/search")
        # The first query loads the model.
        _search(page, "a plain blue square")
        expect(_hits(page).first).to_have_text("blue.png", timeout=60_000)
        _search(page, "a plain green square")
        expect(_hits(page).first).to_have_text("green.png", timeout=60_000)
        page.get_by_role("button", name="Open green.png").click()
        page.get_by_role("button", name="More like this").click()
        expect(page.locator("#status")).to_have_text("3 results like green.png")

        page.goto(f"{base}/search?similar_to={lib.path('red.png')}")
        expect(_hits(page).first).to_have_text("dark-red.png")


@pytest.mark.workflow("WEB-06", case="safety", kind="real")
def test_a_library_without_an_index_says_how_to_build_one(page: Page, web: str) -> None:
    page.goto(web + "/search")
    _search(page, "a beach")
    expect(page.locator("#grid")).to_contain_text("No semantic index yet.")
    expect(page.locator("#grid code")).to_have_text("pyimgtag index --input-dir <DIR>")


@pytest.mark.workflow("WEB-06", case="safety", kind="real")
def test_a_photo_outside_the_index_is_explained(page: Page, library: S.Library, web: str) -> None:
    _index(library)
    page.goto(f"{web}/search?similar_to={library.path('sign.jpg')}")
    expect(page.locator("#grid")).to_contain_text("That photo is not in the semantic index.")


@pytest.mark.workflow("WEB-06", case="safety", kind="real")
def test_a_missing_model_is_reported(page: Page, library: S.Library, tmp_path: Path) -> None:
    pytest.importorskip("onnxruntime", reason="install with: pip install 'pyimgtag[search]'")
    pytest.importorskip("tokenizers", reason="install with: pip install 'pyimgtag[search]'")
    _index(library)
    nothing = tmp_path / "no-models"
    nothing.mkdir()
    # The child's HTTPS proxy is a closed port, so the download cannot happen.
    with S.serve(library, PYIMGTAG_SEARCH_MODEL_DIR=str(nothing)) as base:
        page.goto(base + "/search")
        _search(page, "a beach")
        expect(page.locator("#grid")).to_contain_text(
            "The search model is not available on this machine.", timeout=60_000
        )
        expect(page.locator("#grid code")).to_contain_text(str(nothing))
        expect(page.locator("#q")).to_have_value("a beach")


@pytest.mark.workflow("WEB-06", case="safety", kind="simulated")
def test_a_missing_search_extra_is_reported(page: Page, library: S.Library, tmp_path: Path) -> None:
    _index(library)
    shim = tmp_path / "shim"
    shim.mkdir()
    for module in ("onnxruntime", "tokenizers"):
        (shim / f"{module}.py").write_text("raise ImportError('not installed')\n", "utf-8")
    source = Path(__file__).resolve().parents[3] / "src"
    with S.serve(library, PYTHONPATH=os.pathsep.join([str(shim), str(source)])) as base:
        page.goto(base + "/search")
        _search(page, "a beach")
        expect(page.locator("#grid")).to_contain_text("needs the [search] extra")
        expect(page.locator("#grid code")).to_have_text("pip install 'pyimgtag[search]'")


# -- events -------------------------------------------------------------------

_TRIP = "Lisbon — March 2024"


@pytest.fixture()
def events(library: S.Library) -> S.Library:
    """The seeded library, grouped, with a Lisbon event of three photos."""
    with ProgressDB(library.db) as db:
        for name, minute in (("walk.jpg", "40"), ("tram.jpg", "50")):
            S.write_picture(library.photos / name, name)
            db.mark_done(
                library.photos / name,
                S.ImageResult(
                    file_path=library.path(name),
                    file_name=name,
                    tags=["walk"],
                    image_date=f"2024-03-17T18:{minute}:00",
                    nearest_city="Lisbon",
                    nearest_country="Portugal",
                    gps_lat=38.7223,
                    gps_lon=-9.1393,
                ),
            )
    S.add_events(library)
    return library


@pytest.fixture()
def events_web(events: S.Library) -> Iterator[str]:
    with S.serve(events) as base:
        yield base


def _stored(lib: S.Library, original: str = _TRIP) -> tuple[int, str, str]:
    sql = (
        "SELECT e.id, e.name, e.named_by FROM events e JOIN event_members m ON m.event_id = e.id"
        " WHERE m.file_path = ?"
    )
    return lib.query(sql, lib.path("beach.jpg"))[0]


def _event(page: Page, name: str) -> Locator:
    return page.locator(".ev").filter(has=page.locator(".ev-name", has_text=name))


def _fixed_card(page: Page, name: str) -> Locator:
    """The card that is named *name* now, still found after its name is edited."""
    expect(_event(page, name)).to_have_count(1)
    names = page.locator(".ev-name").all_inner_texts()
    return page.locator(".ev").nth(names.index(name))


def _type_name(card: Locator, name: str) -> None:
    card.locator(".ev-name").fill(name)
    card.locator(".ev-name").press("Enter")


@pytest.mark.workflow("WEB-07", case="success", kind="real")
def test_an_event_is_opened_and_renamed(page: Page, events: S.Library, events_web: str) -> None:
    page.goto(events_web + "/events")
    _event(page, _TRIP).locator(".ev-cover").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.locator("#detail-title")).to_have_text(_TRIP)
    expect(dialog.locator("#detail-grid img")).to_have_count(3)
    page.wait_for_function(
        "[...document.querySelectorAll('#detail-grid img')].every(i => i.naturalWidth > 0)"
    )
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    card = _fixed_card(page, _TRIP)
    with page.expect_response(lambda r: r.url.endswith("/name")):
        _type_name(card, "Spring in Lisbon")
    page.reload()
    expect(_event(page, "Spring in Lisbon")).to_contain_text("3 photos")
    assert _stored(events)[1:] == ("Spring in Lisbon", "user")

    # The command line sees the name, and detecting again does not undo it.
    S.add_events(events)
    with S.isolated_env():
        listed = run_cli("events", "list", "--db", str(events.db), home=events.home)
    assert "Spring in Lisbon" in listed.stdout
    assert _stored(events)[1] == "Spring in Lisbon"


@pytest.mark.workflow("WEB-07", case="safety", kind="real")
def test_a_failed_rename_keeps_the_former_name_and_offers_a_retry(
    page: Page, events: S.Library, events_web: str
) -> None:
    page.goto(events_web + "/events")
    card = _fixed_card(page, _TRIP)
    with events.locked():
        _type_name(card, "Spring in Lisbon")
        # The server gives a held database lock a few seconds before failing.
        alert = page.get_by_role("alert")
        expect(alert).to_contain_text("Spring in Lisbon", timeout=30_000)
        expect(card.locator(".ev-name")).to_have_text(_TRIP)
    assert _stored(events)[1:] == (_TRIP, "fallback")
    alert.get_by_role("button", name="Retry").click()
    expect(_event(page, "Spring in Lisbon")).to_be_visible()
    expect(page.get_by_role("alert")).to_have_count(0)
    assert _stored(events)[1:] == ("Spring in Lisbon", "user")


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
def test_a_rename_the_server_never_gets_is_not_shown_as_saved(
    page: Page, events: S.Library, events_web: str
) -> None:
    def drop(route: Route) -> None:
        route.abort("connectionfailed")

    page.goto(events_web + "/events")
    page.route("**/api/events/*/name", drop)
    card = _fixed_card(page, _TRIP)
    _type_name(card, "Spring in Lisbon")
    expect(page.get_by_role("alert")).to_contain_text("Cannot reach the pyimgtag server")
    expect(card.locator(".ev-name")).to_have_text(_TRIP)
    page.unroute("**/api/events/*/name")
    page.get_by_role("button", name="Retry").click()
    expect(_event(page, "Spring in Lisbon")).to_be_visible()
    assert _stored(events)[1] == "Spring in Lisbon"


@pytest.mark.workflow("WEB-07", case="safety", kind="real")
def test_an_emptied_name_is_not_saved(page: Page, events: S.Library, events_web: str) -> None:
    before = events.manifest()
    page.goto(events_web + "/events")
    card = _fixed_card(page, _TRIP)
    _type_name(card, "   ")
    expect(card.locator(".ev-name")).to_have_text(_TRIP)
    page.reload()
    expect(_event(page, _TRIP)).to_be_visible()
    assert events.manifest() == before


@pytest.mark.workflow("WEB-07", case="success", kind="real")
def test_an_event_is_opened_and_closed_with_the_keyboard(page: Page, events_web: str) -> None:
    page.goto(events_web + "/events")
    cover = page.get_by_role("button", name=f"Open {_TRIP}")
    cover.focus()
    page.keyboard.press("Enter")
    close = page.get_by_role("dialog").get_by_role("button", name="Close")
    expect(close).to_be_focused()
    page.keyboard.press("Tab")
    expect(close).to_be_focused()
    page.keyboard.press("Escape")
    expect(cover).to_be_focused()


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
@pytest.mark.parametrize("outcome", ["saved", "failed"])
def test_a_name_typed_while_a_rename_is_under_way_stays(
    page: Page, events: S.Library, events_web: str, outcome: str
) -> None:
    held: list[Route] = []

    def requested() -> bool:
        page.evaluate("null")  # lets Playwright run the route handler
        return bool(held)

    page.goto(events_web + "/events")
    page.route("**/api/events/*/name", held.append)
    card = _fixed_card(page, _TRIP)
    _type_name(card, "First name")
    S.wait_until(requested, "the rename request")
    card.locator(".ev-name").fill("Second name")

    if outcome == "saved":
        held[0].continue_()
        expect(card.locator(".ev-cover")).to_have_attribute("aria-label", "Open First name")
    else:
        held[0].abort("connectionfailed")
        expect(page.get_by_role("alert")).to_contain_text("First name")
    expect(card.locator(".ev-name")).to_have_text("Second name")

    # Leaving the field saves what is in it.
    page.unroute("**/api/events/*/name")
    with page.expect_response(lambda r: r.url.endswith("/name")):
        card.locator(".ev-name").press("Enter")
    assert _stored(events)[1] == "Second name"


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
def test_each_event_keeps_its_own_failed_rename(
    page: Page, events: S.Library, events_web: str
) -> None:
    def drop(route: Route) -> None:
        route.abort("connectionfailed")

    page.goto(events_web + "/events")
    page.route("**/api/events/*/name", drop)
    trip, other = _fixed_card(page, _TRIP), _fixed_card(page, "Kyiv — November 2023")
    _type_name(trip, "Spring in Lisbon")
    expect(page.get_by_role("alert")).to_have_count(1)
    _type_name(other, "Autumn in Kyiv")
    alerts = page.get_by_role("alert")
    expect(alerts).to_have_count(2)

    page.unroute("**/api/events/*/name")
    alerts.filter(has_text="Autumn in Kyiv").get_by_role("button", name="Retry").click()
    expect(_event(page, "Autumn in Kyiv")).to_be_visible()
    expect(alerts).to_have_count(1)
    alerts.get_by_role("button", name="Retry").click()
    expect(_event(page, "Spring in Lisbon")).to_be_visible()
    expect(alerts).to_have_count(0)
    assert _stored(events)[1] == "Spring in Lisbon"


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
@pytest.mark.parametrize("newer", ["saved", "failed"])
def test_a_late_answer_does_not_undo_a_newer_rename(
    page: Page, events: S.Library, events_web: str, newer: str
) -> None:
    held: list[Route] = []

    def hold_the_first(route: Route) -> None:
        if not held:
            held.append(route)
        elif newer == "saved":
            route.continue_()
        else:
            route.abort("connectionfailed")

    def requested() -> bool:
        page.evaluate("null")  # lets Playwright run the route handler
        return bool(held)

    page.goto(events_web + "/events")
    page.route("**/api/events/*/name", hold_the_first)
    card = _fixed_card(page, _TRIP)
    # Counts the renames the page has finished with.
    page.evaluate(
        "const real = rename; window.done = 0;"
        "rename = (...args) => real(...args).finally(() => window.done++);"
        # Not the new function: Playwright would call it.
        "null;"
    )
    _type_name(card, "First name")
    S.wait_until(requested, "the first rename request")
    _type_name(card, "Second name")
    page.wait_for_function("window.done === 1")

    if newer == "saved":
        held[0].abort("connectionfailed")
    else:
        held[0].continue_()
    page.wait_for_function("window.done >= 2")

    kept = "Second name" if newer == "saved" else "First name"
    expect(card.locator(".ev-name")).to_have_text(kept)
    expect(card.locator(".ev-cover")).to_have_attribute("aria-label", f"Open {kept}")
    alerts = page.get_by_role("alert")
    if newer == "saved":
        expect(alerts).to_have_count(0)
    else:
        expect(alerts).to_contain_text("Second name")
    assert _stored(events)[1] == kept


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
@pytest.mark.parametrize("failure", ["server error", "no server"])
def test_events_that_fail_to_load_are_not_shown_as_none(
    page: Page, events_web: str, failure: str
) -> None:
    def fail(route: Route) -> None:
        if failure == "no server":
            route.abort("connectionfailed")
        else:
            route.fulfill(status=500, json={"detail": "database is locked"})

    reason = "Cannot reach" if failure == "no server" else "database is locked"
    page.route("**/events/api/events", fail)
    page.goto(events_web + "/events")
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text(reason)
    expect(page.locator("#cards")).not_to_contain_text("No events yet")

    page.unroute("**/events/api/events")
    alert.get_by_role("button", name="Retry").click()
    expect(_event(page, _TRIP)).to_be_visible()
    expect(alert).to_have_count(0)


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
def test_an_event_that_fails_to_open_says_so_and_can_be_retried(
    page: Page, events_web: str
) -> None:
    def fail(route: Route) -> None:
        route.fulfill(status=500, json={"detail": "database is locked"})

    page.goto(events_web + "/events")
    page.route("**/events/api/events/*", fail)
    _event(page, _TRIP).locator(".ev-cover").click()
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text(f'Could not open "{_TRIP}": database is locked')
    expect(page.get_by_role("dialog")).to_be_hidden()

    page.unroute("**/events/api/events/*")
    alert.get_by_role("button", name="Retry").press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog.locator("#detail-grid img")).to_have_count(3)
    expect(alert).to_have_count(0)
    # Closing returns the keyboard to the cover that was asked for.
    page.keyboard.press("Escape")
    expect(_event(page, _TRIP).locator(".ev-cover")).to_be_focused()


@pytest.mark.workflow("WEB-07", case="safety", kind="simulated")
@pytest.mark.parametrize("answer", ["arrives", "fails"])
def test_a_late_event_does_not_replace_the_one_opened_after_it(
    page: Page, events_web: str, answer: str
) -> None:
    held: list[Route] = []

    def hold_the_first(route: Route) -> None:
        if held:
            route.continue_()
        else:
            held.append(route)

    page.goto(events_web + "/events")
    page.route("**/events/api/events/*", hold_the_first)
    # Counts the events the page has finished with.
    page.evaluate(
        "const real = openDetail; window.done = 0;"
        "openDetail = (...args) => real(...args).finally(() => window.done++);"
        # Not the new function: Playwright would call it.
        "null;"
    )
    names = page.locator(".ev-name").all_inner_texts()
    covers = page.locator(".ev-cover")
    with page.expect_request("**/events/api/events/*"):
        covers.nth(0).click()
    covers.nth(1).click()
    title = page.locator("#detail-title")
    expect(title).to_have_text(names[1])

    if answer == "arrives":
        held[0].continue_()
    else:
        held[0].abort("connectionfailed")
    page.wait_for_function("window.done === 2")
    expect(title).to_have_text(names[1])
    expect(page.get_by_role("alert")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(covers.nth(1)).to_be_focused()
