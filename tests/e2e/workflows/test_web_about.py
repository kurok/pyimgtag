"""WEB-14: the installed version, the help links and the update check."""

from __future__ import annotations

import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.workflows import support as S
from tests.e2e_support import run_cli


@contextmanager
def _recording_proxy() -> Iterator[tuple[str, list[str]]]:
    """A proxy that notes what it was asked to reach and refuses all of it."""
    asked: list[str] = []

    class Refuse(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            asked.append(self.rfile.readline().decode("latin-1").strip())
            self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Refuse)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", asked
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.workflow("WEB-14", case="success", kind="real")
def test_the_installed_version_and_the_help_links(page: Page, library: S.Library, web: str) -> None:
    with S.isolated_env():
        printed = run_cli("--version", home=library.home)
    version = printed.stdout.split()[-1]

    page.goto(web + "/review")
    link = page.locator("nav a.nav-version")
    expect(link).to_have_text(f"v{version}")
    link.focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(web + "/about/")
    expect(page.locator("#installed-ver")).to_have_text(version)
    assert page.request.get(web + "/health").json()["version"] == version

    # The help pages are on GitHub: checked as links, not followed.
    repo = "https://github.com/kurok/pyimgtag"
    for name, target in (
        ("GitHub repo", repo),
        ("Wiki (full documentation)", f"{repo}/wiki"),
        ("Use-case diagrams", f"{repo}/wiki/Use-Case-Diagrams"),
        ("Changelog", f"{repo}/blob/main/CHANGELOG.md"),
        ("All releases", f"{repo}/releases"),
    ):
        help_link = page.get_by_role("link", name=name, exact=True)
        expect(help_link).to_have_attribute("href", target)
        expect(help_link).to_have_attribute("target", "_blank")
        expect(help_link).to_have_attribute("rel", "noopener")


@pytest.mark.workflow("WEB-14", case="safety", kind="real")
@pytest.mark.parametrize("disabled", ["1", ""], ids=["check-off", "check-on"])
def test_with_the_update_check_off_nothing_is_asked_of_pypi(
    page: Page, library: S.Library, disabled: str
) -> None:
    # "check-on" is the control: it shows that the proxy would see a check.
    # ``review`` is started by hand here, because the shared dashboard helper
    # always switches the check off.
    with _recording_proxy() as (proxy, asked):
        env = {"PYIMGTAG_NO_UPDATE_CHECK": disabled, "HTTPS_PROXY": proxy, "https_proxy": proxy}
        with S.cli_server(library, "review", env=env) as base:
            page.goto(base + "/about")
            status = page.locator("#update-status")
            expect(status).to_have_text("check disabled" if disabled else "PyPI lookup failed")
            if disabled:
                expect(page.locator("#latest-ver")).to_have_text("—")
                assert asked == []
            else:
                assert asked and all(line.startswith("CONNECT pypi.org:443 ") for line in asked)
