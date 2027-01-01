"""WEB-01: the dashboard of a real ``pyimgtag run``.

The run, its dashboard and the controls are real; the vision model is a fake
Ollama that holds each reply until the test lets it go, so every state can be
looked at for as long as needed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.workflows import support as S
from tests.e2e_support import free_port

_PHOTOS = 4


@contextmanager
def _run(tmp: Path, model: S.Model, port: int, name: str) -> Iterator[S.Cli]:
    """``pyimgtag run`` over fresh photos, with its dashboard on *port*."""
    folder, home = tmp / name, tmp / "home"
    folder.mkdir()
    home.mkdir(exist_ok=True)
    for index in range(_PHOTOS):
        S.write_picture(folder / f"{name}{index}.jpg", f"{name}{index}")
    args = ("run", "--input-dir", str(folder), "--db", str(tmp / f"{name}.db"))
    args += ("--ollama-url", model.url, "--web-port", str(port), "--no-browser")
    base = f"http://127.0.0.1:{port}"
    with S.cli(*args, home=home) as child:
        S.wait_until(
            lambda: child.process.poll() is not None or S.healthy(base), "the run's dashboard", 60
        )
        assert child.process.poll() is None, child.output()
        yield child


def _counter(page: Page, name: str):
    label = page.locator(".stat-label", has_text=re.compile(f"^{name}$"))
    return page.locator("#counters .stat-card").filter(has=label).locator(".stat-val")


def _state(page: Page):
    return page.locator("#state")


@pytest.mark.workflow("WEB-01", case="success", kind="simulated")
def test_a_run_is_watched_paused_resumed_and_started_again(page: Page, tmp_path: Path) -> None:
    port = free_port()
    with S.gated_ollama() as model:
        with _run(tmp_path, model, port, "first") as child:
            page.goto(f"http://127.0.0.1:{port}/")
            expect(_state(page)).to_have_text("running")
            expect(page.locator("#command")).to_have_text("run")
            expect(page.locator("#current")).to_contain_text("first0.jpg")
            expect(_counter(page, "scanned")).to_have_text(str(_PHOTOS))
            expect(page.locator("#unpauseBtn")).to_be_disabled()

            # Pause: the request in flight finishes, no further one starts.
            page.locator("#pauseBtn").click()
            expect(_state(page)).to_have_text("pausing")
            model.answer()
            expect(_state(page)).to_have_text("paused")
            expect(_counter(page, "processed")).to_have_text("1")
            expect(page.locator("#recent")).to_contain_text("first0.jpg")
            assert len(model.asked) == 1

            page.locator("#unpauseBtn").click()
            expect(_state(page)).to_have_text("running")
            expect(page.locator("#current")).to_contain_text("first1.jpg")
            model.answer()
            expect(_counter(page, "processed")).to_have_text("2")

            model.answer(_PHOTOS - 2)
            code = child.process.wait(60)
            assert code == 0, child.output()

        # The run is over and took its dashboard with it ...
        expect(page.locator("#error")).to_contain_text("Status unavailable")

        # ... and the same tab picks up the next one without a reload.
        with _run(tmp_path, model, port, "second") as child:
            expect(_state(page)).to_have_text("running")
            expect(page.locator("#current")).to_contain_text("second0.jpg")
            expect(page.locator("#error")).to_be_empty()
            model.answer(_PHOTOS)
            code = child.process.wait(60)
            assert code == 0, child.output()


@pytest.mark.workflow("WEB-01", case="success", kind="simulated")
def test_stop_asks_first_then_ends_the_run_after_the_current_photo(
    page: Page, tmp_path: Path
) -> None:
    port = free_port()
    with S.gated_ollama() as model, _run(tmp_path, model, port, "run") as child:
        page.goto(f"http://127.0.0.1:{port}/")
        expect(_state(page)).to_have_text("running")

        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("#stopBtn").click()
        expect(page.locator("#stopBtn")).to_be_enabled()
        expect(_state(page)).to_have_text("running")

        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#stopBtn").click()
        expect(_state(page)).to_have_text("stopping…")
        expect(page.locator("#pauseBtn")).to_be_disabled()
        expect(page.locator("#stopBtn")).to_be_disabled()

        model.answer()
        code = child.process.wait(60)
        assert code == 1, child.output()
        assert "Interrupted." in child.output()
        assert len(model.asked) == 1, "a photo was started after the stop"


@pytest.mark.workflow("WEB-01", case="safety", kind="simulated")
def test_a_refused_action_is_shown_and_the_page_recovers(page: Page, tmp_path: Path) -> None:
    port = free_port()
    status = "**/api/run/current"
    with S.gated_ollama() as model:
        with _run(tmp_path, model, port, "gone") as child:
            page.goto(f"http://127.0.0.1:{port}/")
            expect(_state(page)).to_have_text("running")
            # Cut the page off from its status poll, so that it still offers
            # Pause after the run has ended. Wait for one poll to fail: an
            # earlier one could otherwise report the run as completed.
            page.route(status, lambda route: route.abort("connectionfailed"))
            expect(page.locator("#error")).to_contain_text("Status unavailable")
            model.answer(_PHOTOS)
            code = child.process.wait(60)
            assert code == 0, child.output()

        idle = S.empty_library(tmp_path / "idle")
        with S.cli_server(idle, "review", port=port):
            page.locator("#pauseBtn").click()
            expect(page.locator("#error")).to_have_text("Could not pause: no active run")
            page.unroute(status)
            expect(_state(page)).to_have_text("idle")
            expect(page.get_by_text("No run in progress")).to_be_visible()
            expect(page.locator("#pauseBtn")).to_be_disabled()
            # The refusal stays on screen for a few seconds.
            expect(page.locator("#error")).to_be_empty(timeout=15_000)
