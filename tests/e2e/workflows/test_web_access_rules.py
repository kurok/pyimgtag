"""Only this computer, and only the dashboard's own pages, may change anything.

The rules are in ``pyimgtag/webapp/local_security.py``: a Host that is not
loopback is refused (DNS rebinding), and so is a changing request that comes
from another origin or another site. The dashboard has no login or token.

:data:`ROUTES` holds one working request for every route that changes
something. The first test reads the routes from the app object, so a new one
fails here until it is listed, and with that covered.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import requests
from playwright.sync_api import BrowserContext, Page

from pyimgtag.progress_db import ProgressDB
from tests.e2e.workflows import support as S

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass
class Route:
    row: str | None  # the FEATURE-COVERAGE row, None for a phase 4 page
    url: Callable[[S.Library], str]
    body: Callable[[S.Library], dict] = lambda lib: {}
    status: int = 200  # what the dashboard's own page gets
    changes: bool = True  # whether that request changes the library
    prepare: Callable[[S.Library], None] = lambda lib: None


def _fixed(url: str) -> Callable[[S.Library], str]:
    return lambda lib: url


def _dedup_group(lib: S.Library) -> int:
    return lib.query("SELECT id FROM dedup_groups")[0][0]


def _quarantined(lib: S.Library) -> None:
    """One group of duplicates already moved away, through the page's own route."""
    S.add_duplicates(lib)
    with S.serve(lib) as base:
        body = {"group_ids": [_dedup_group(lib)], "move_to": str(lib.root / "quarantine")}
        applied = requests.post(f"{base}/dedup/api/apply", json=body, timeout=30)
        assert applied.json()["ok"]


def _dismissed(lib: S.Library) -> None:
    lib.execute("UPDATE faces SET ignored = 1 WHERE id = ?", lib.faces["loose1"])


ROUTES: dict[str, Route] = {
    "POST /api/run/current/pause": Route(
        "WEB-01", _fixed("/api/run/current/pause"), status=404, changes=False
    ),
    "POST /api/run/current/unpause": Route(
        "WEB-01", _fixed("/api/run/current/unpause"), status=404, changes=False
    ),
    "POST /api/run/current/stop": Route(
        "WEB-01", _fixed("/api/run/current/stop"), status=404, changes=False
    ),
    "POST /review/api/open-in-photos": Route(
        "WEB-02",
        # A path the library does not hold, so that nothing is ever opened.
        _fixed("/review/api/open-in-photos?path=/not/in/the/library.jpg"),
        changes=False,
    ),
    "PATCH /review/api/images/tags": Route(
        "WEB-02",
        _fixed("/review/api/images/tags"),
        lambda lib: {"file_path": lib.path("dog.jpg"), "tags": ["changed"]},
    ),
    "PATCH /review/api/images/cleanup": Route(
        "WEB-02",
        _fixed("/review/api/images/cleanup"),
        lambda lib: {"file_path": lib.path("dog.jpg"), "cleanup_class": "delete"},
    ),
    "POST /faces/api/persons/confirm-batch": Route(
        "WEB-03",
        _fixed("/faces/api/persons/confirm-batch"),
        lambda lib: {"person_ids": [lib.persons["auto"]]},
    ),
    "POST /faces/api/persons/delete-batch": Route(
        "WEB-03",
        _fixed("/faces/api/persons/delete-batch"),
        lambda lib: {"person_ids": [lib.persons["alice"]]},
    ),
    "POST /faces/api/faces/assign-batch": Route(
        "WEB-03",
        _fixed("/faces/api/faces/assign-batch"),
        lambda lib: {"face_ids": [lib.faces["loose1"]], "person_id": lib.persons["alice"]},
    ),
    "POST /faces/api/persons/{person_id}/label": Route(
        "WEB-03",
        lambda lib: f"/faces/api/persons/{lib.persons['auto']}/label",
        lambda lib: {"label": "Mallory"},
    ),
    "POST /faces/api/persons/{source_id}/merge/{target_id}": Route(
        "WEB-03",
        lambda lib: f"/faces/api/persons/{lib.persons['auto']}/merge/{lib.persons['alice']}",
    ),
    "DELETE /faces/api/persons/{person_id}": Route(
        "WEB-03", lambda lib: f"/faces/api/persons/{lib.persons['alice']}"
    ),
    "POST /faces/api/faces/{face_id}/ignore": Route(
        "WEB-03", lambda lib: f"/faces/api/faces/{lib.faces['loose1']}/ignore"
    ),
    "POST /faces/api/faces/{face_id}/restore": Route(
        "WEB-03",
        lambda lib: f"/faces/api/faces/{lib.faces['loose1']}/restore",
        prepare=_dismissed,
    ),
    "POST /faces/api/faces/{face_id}/unassign": Route(
        "WEB-03", lambda lib: f"/faces/api/faces/{lib.faces['a1']}/unassign"
    ),
    "POST /faces/api/persons/{person_id}/confirm": Route(
        "WEB-03", lambda lib: f"/faces/api/persons/{lib.persons['auto']}/confirm"
    ),
    "POST /tags/api/tags/rename": Route(
        "WEB-04",
        _fixed("/tags/api/tags/rename"),
        lambda lib: {"old_tag": "dog", "new_tag": "puppy"},
    ),
    "POST /tags/api/tags/merge": Route(
        "WEB-04",
        _fixed("/tags/api/tags/merge"),
        lambda lib: {"source_tag": "dog", "target_tag": "cat"},
    ),
    "POST /tags/api/tags/delete": Route(
        "WEB-04", _fixed("/tags/api/tags/delete"), lambda lib: {"tag": "dog"}
    ),
    "POST /events/api/events/{event_id}/name": Route(
        "WEB-07",
        lambda lib: f"/events/api/events/{lib.query('SELECT MIN(id) FROM events')[0][0]}/name",
        lambda lib: {"name": "Renamed"},
        prepare=S.add_events,
    ),
    "POST /dedup/api/apply": Route(
        "WEB-12",
        _fixed("/dedup/api/apply"),
        lambda lib: {"group_ids": [_dedup_group(lib)], "move_to": str(lib.root / "quarantine")},
        prepare=lambda lib: void(S.add_duplicates(lib)),
    ),
    "POST /dedup/api/undo": Route(
        "WEB-12",
        _fixed("/dedup/api/undo"),
        lambda lib: {"group_id": _dedup_group(lib)},
        prepare=_quarantined,
    ),
    # The two destructive jobs of /edit are never confirmed here: on a Mac they
    # would ask Apple Photos to delete.
    "POST /edit/api/run": Route(
        None, _fixed("/edit/api/run"), lambda lib: {"confirm": False}, status=400, changes=False
    ),
    "POST /edit/api/prune-drift": Route(
        None,
        _fixed("/edit/api/prune-drift"),
        lambda lib: {"confirm": False},
        status=400,
        changes=False,
    ),
}


def void(_value: object) -> None:
    """Drop a helper's result where a step must return nothing."""


#: (headers a hostile page or a rebound name would send, the refusal).
ATTACKS: list[tuple[dict[str, str], str]] = [
    ({"Host": "attacker.example"}, "host_not_allowed"),
    ({"Origin": "http://attacker.example"}, "cross_origin_request_blocked"),
    ({"Origin": "null"}, "cross_origin_request_blocked"),
    ({"Origin": "http://127.0.0.1:1"}, "cross_origin_request_blocked"),
    ({"Sec-Fetch-Site": "cross-site"}, "cross_site_request_blocked"),
]


def _routes_of(app: Any) -> set[str]:
    """``METHOD path`` of every route of *app* that may change something."""
    found: set[str] = set()

    def walk(routes: list, prefix: str) -> None:
        for route in routes:
            # Newer FastAPI keeps an included router as one entry.
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes, prefix + route.include_context.prefix)
                continue
            methods = getattr(route, "methods", None)
            assert methods, f"unknown kind of route {route!r}: teach this walk about it"
            found.update(f"{method} {prefix}{route.path}" for method in methods - _SAFE_METHODS)

    walk(app.routes, "")
    return found


def test_every_changing_route_of_the_app_is_listed_here(tmp_path: Path) -> None:
    from pyimgtag.webapp.unified_app import create_unified_app

    with ProgressDB(tmp_path / "p.db"):
        app = create_unified_app(db_path=tmp_path / "p.db")
    assert _routes_of(app) == set(ROUTES)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(
            name,
            marks=[pytest.mark.workflow(route.row, case="safety", kind="real")]
            if route.row
            else [],
        )
        for name, route in ROUTES.items()
    ],
)
def test_only_the_dashboards_own_page_can_use_a_changing_route(
    library: S.Library, name: str
) -> None:
    method, route = name.split()[0], ROUTES[name]
    route.prepare(library)
    with S.serve(library) as base:
        url = base + route.url(library)
        body = route.body(library)
        before = library.manifest()
        for headers, refusal in ATTACKS:
            reply = requests.request(method, url, json=body, headers=headers, timeout=30)
            assert (reply.status_code, reply.json()["error"]) == (403, refusal), headers
        assert library.manifest() == before

        # The same request from the dashboard's own origin is served, so the
        # refusals above are what kept the library as it was.
        own = {"Origin": base, "Sec-Fetch-Site": "same-origin"}
        reply = requests.request(method, url, json=body, headers=own, timeout=30)
        assert reply.status_code == route.status, reply.text
        assert (library.manifest() != before) is route.changes


PAGES = [
    "/",
    "/review/",
    "/faces/",
    "/tags/",
    "/query/",
    "/search/",
    "/events/",
    "/judge/",
    "/insights/",
    "/insights/export",
    "/map/",
    "/timeline/",
    "/dedup/",
    "/edit/",
    "/about/",
    "/health",
]


def test_a_rebound_host_name_reads_nothing(web: str) -> None:
    for path in PAGES:
        reply = requests.get(web + path, headers={"Host": "attacker.example:8000"}, timeout=30)
        assert (reply.status_code, reply.json()["error"]) == (403, "host_not_allowed"), path


@contextmanager
def _hostile_site(action: str) -> Iterator[str]:
    """A page on another origin that posts a form to *action* as soon as it loads."""
    html = (
        f'<!doctype html><form method="post" action="{action}"></form>'
        "<script>document.forms[0].submit()</script>"
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server API
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.workflow("WEB-03", case="safety", kind="real")
def test_a_form_on_another_origin_cannot_confirm_a_person(
    page: Page, context: BrowserContext, library: S.Library, web: str
) -> None:
    person = library.persons["auto"]
    before = library.manifest()
    with _hostile_site(f"{web}/faces/api/persons/{person}/confirm") as hostile:
        with page.expect_response(lambda r: r.request.method == "POST") as sent:
            page.goto(hostile)
        assert sent.value.status == 403
        assert sent.value.json()["error"] == "cross_origin_request_blocked"
    assert library.manifest() == before
