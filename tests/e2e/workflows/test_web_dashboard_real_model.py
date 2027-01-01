"""WEB-01 against a real vision model. Runs only when an Ollama server is named.

``PYIMGTAG_E2E_OLLAMA_URL=http://127.0.0.1:11434`` with the default model
pulled there. On a CPU one photo can take minutes, so nothing here waits for a
reply by the clock: each step waits for the state that the reply brings.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.workflows import support as S
from tests.e2e_support import free_port

_URL = os.environ.get("PYIMGTAG_E2E_OLLAMA_URL", "")
pytestmark = pytest.mark.skipif(not _URL, reason="set PYIMGTAG_E2E_OLLAMA_URL to a real Ollama")

_PHOTOS = 4
#: One reply of the model, in milliseconds.
_REPLY = 900_000


@contextmanager
def _run(tmp: Path, port: int) -> Iterator[S.Cli]:
    """``pyimgtag run`` over the photos in *tmp*, with its dashboard on *port*."""
    folder, home = tmp / "photos", tmp / "home"
    if not folder.exists():
        folder.mkdir()
        home.mkdir()
        for index in range(_PHOTOS):
            S.write_picture(folder / f"photo{index}.jpg", f"photo{index}")
    args = ("run", "--input-dir", str(folder), "--db", str(tmp / "run.db"))
    args += ("--ollama-url", _URL, "--web-port", str(port), "--no-browser")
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


def _tagged(tmp: Path) -> int:
    """How many photos have tags in the database of the run."""
    sql = "SELECT COUNT(*) FROM processed_images WHERE status = 'ok' AND tags != '[]'"
    with contextlib.closing(sqlite3.connect(tmp / "run.db", timeout=10)) as con:
        return con.execute(sql).fetchone()[0]


@pytest.mark.workflow("WEB-01", case="success", kind="real")
def test_a_run_with_a_real_model_is_paused_resumed_stopped_and_restarted(
    page: Page, tmp_path: Path
) -> None:
    port = free_port()
    state = page.locator("#state")
    with _run(tmp_path, port) as child:
        page.goto(f"http://127.0.0.1:{port}/")
        expect(state).to_have_text("running")
        expect(page.locator("#current")).to_contain_text("photo0.jpg")
        expect(_counter(page, "scanned")).to_have_text(str(_PHOTOS))

        page.locator("#pauseBtn").click()
        expect(state).to_have_text("pausing")
        expect(state).to_have_text("paused", timeout=_REPLY)
        expect(_counter(page, "processed")).to_have_text("1")
        page.wait_for_timeout(5_000)  # no further photo is started
        expect(_counter(page, "processed")).to_have_text("1")

        page.locator("#unpauseBtn").click()
        expect(state).to_have_text("running")
        expect(page.locator("#current")).to_contain_text("photo1.jpg")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#stopBtn").click()
        expect(state).to_have_text("stopping…")
        code = child.process.wait(_REPLY / 1000)
        assert code == 1, child.output()
        assert "Interrupted." in child.output()
    assert _tagged(tmp_path) == 2

    expect(page.locator("#error")).to_contain_text("Status unavailable")
    with _run(tmp_path, port) as child:
        expect(state).to_have_text("running")
        expect(page.locator("#error")).to_be_empty()
        code = child.process.wait(2 * _REPLY / 1000)
        assert code == 0, child.output()
    assert _tagged(tmp_path) == _PHOTOS


@pytest.mark.workflow("WEB-01", case="safety", kind="real")
def test_a_refused_action_is_shown_after_a_run_with_a_real_model(
    page: Page, tmp_path: Path
) -> None:
    port = free_port()
    status = "**/api/run/current"
    with _run(tmp_path, port) as child:
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.locator("#state")).to_have_text("running")
        page.route(status, lambda route: route.abort("connectionfailed"))
        expect(page.locator("#error")).to_contain_text("Status unavailable")
        code = child.process.wait(_PHOTOS * _REPLY / 1000)
        assert code == 0, child.output()

    idle = S.empty_library(tmp_path / "idle")
    with S.cli_server(idle, "review", port=port):
        page.locator("#pauseBtn").click()
        expect(page.locator("#error")).to_have_text("Could not pause: no active run")
        page.unroute(status)
        expect(page.locator("#state")).to_have_text("idle")
        expect(page.get_by_text("No run in progress")).to_be_visible()
