"""Fixtures of the browser workflows.

Every test gets its own seeded library and its own dashboard on a free port,
so nothing here depends on, or disturbs, the server of the smoke tests. The
browser context refuses every request that would leave this computer and fails
the test that made one.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("fastapi", reason="install with: pip install 'pyimgtag[review]'")
pytest.importorskip("uvicorn", reason="install with: pip install 'pyimgtag[review]'")

# ruff: noqa: E402
from playwright.sync_api import BrowserContext, Page, Route

from tests.e2e.workflows import support as S

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _leaves_this_computer(url: str) -> bool:
    return urlsplit(url).hostname not in _LOOPBACK


@pytest.fixture()
def context(context: BrowserContext) -> Iterator[BrowserContext]:
    """The smoke suite's context, with everything but loopback refused."""
    blocked: list[str] = []

    def refuse(route: Route) -> None:
        blocked.append(route.request.url)
        route.abort()

    context.route(_leaves_this_computer, refuse)
    context.set_default_timeout(15_000)
    yield context
    assert not blocked, f"the page asked for a non-local address: {blocked}"


@pytest.fixture()
def page(page: Page) -> Iterator[Page]:
    """The smoke suite's page; an uncaught script error fails the test."""
    yield page
    assert not page.page_errors  # type: ignore[attr-defined]


@pytest.fixture()
def library(tmp_path: Path) -> S.Library:
    return S.seed(tmp_path)


@pytest.fixture()
def web(library: S.Library) -> Iterator[str]:
    """The base URL of a dashboard serving ``library``."""
    with S.serve(library) as base:
        yield base
