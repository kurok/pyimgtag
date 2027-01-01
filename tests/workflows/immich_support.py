"""CLI-30: one immich-sync scenario, run against a fake and a real server.

A *backend* is the server side as the test sees it: it takes uploads, lets the
test set tags and favourites the way a user would, and reports what every asset
carries. The command under test is always the real CLI, talking HTTP.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from PIL import Image

from pyimgtag.models import ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import free_port, run_cli


class Backend(Protocol):
    url: str
    sync_key: str

    def upload(self, photo: Path, taken_at: datetime) -> str:
        """Add a photo taken at *taken_at*; return the asset id."""

    def add_tag(self, asset_id: str, tag: str) -> None:
        """Tag an asset, as a user of the server would."""

    def favorite(self, asset_id: str) -> None:
        """Mark an asset as a favourite."""

    def asset(self, asset_id: str) -> tuple[list[str], bool]:
        """The asset's sorted tag names and its favourite flag."""

    def tag_names(self) -> list[str]:
        """Every tag the server holds."""


def make_photo(path: Path, taken_at: datetime) -> Path:
    """A JPEG with its own pixels and an EXIF capture date."""
    image = Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3))
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = taken_at.strftime("%Y:%m:%d %H:%M:%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "JPEG", exif=exif)
    return path


TAKEN = datetime(2025, 6, 1, 10, 0, 0)
EARLIER = datetime(2024, 6, 1, 10, 0, 0)


class Scenario:
    """A local database and server assets that share some file names."""

    def __init__(self, backend: Backend, root: Path) -> None:
        self.backend = backend
        self.root = root
        self.token = uuid.uuid4().hex[:8]
        self.prefix = f"pyimgtag-{self.token}/"
        self.db = root / "library.db"
        self.assets: dict[str, str] = {}
        with ProgressDB(self.db) as db:
            self._local(db, "match", ["castle", "places/óbidos"], score=9)
            self._local(db, "plain", ["beach"], score=5)
            self._local(db, "twin", ["twin"], score=9)
            self._local(db, "nodate", ["nodate"], score=9, date=None)
            self._local(db, "moved", ["moved"], score=9)
            self._local(db, "absent", ["absent"], score=9)
            self._local(db, "errored", ["errored"], score=9, status="error")
        for key, name, taken in (
            ("match", "match", TAKEN),
            ("match-last-year", "match", EARLIER),
            ("plain", "plain", TAKEN),
            ("twin-1", "twin", TAKEN),
            ("twin-2", "twin", TAKEN),
            ("nodate", "nodate", TAKEN),
            ("moved", "moved", EARLIER),
            ("errored", "errored", TAKEN),
            ("unrelated", "unrelated", TAKEN),
        ):
            photo = make_photo(root / "server" / key / self._file(name), taken)
            self.assets[key] = backend.upload(photo, taken)
        # What the user did in immich before any sync. It must all survive.
        self.user_tag = f"mine-{self.token}"
        backend.add_tag(self.assets["match"], self.user_tag)
        backend.add_tag(self.assets["unrelated"], self.user_tag)
        backend.favorite(self.assets["plain"])
        backend.favorite(self.assets["unrelated"])

    def _file(self, name: str) -> str:
        return f"{self.token}-{name}.jpg"

    def _local(
        self,
        db: ProgressDB,
        name: str,
        tags: list[str],
        *,
        score: int,
        date: str | None = TAKEN.isoformat(),
        status: str = "ok",
    ) -> None:
        photo = make_photo(self.root / "local" / self._file(name), TAKEN)
        db.mark_done(
            photo,
            ImageResult(
                file_path=str(photo),
                file_name=photo.name,
                tags=tags,
                image_date=date,
                processing_status=status,
            ),
        )
        db.save_judge_result(
            JudgeResult(
                file_path=str(photo),
                file_name=photo.name,
                scores=JudgeScores(score=score),
                weighted_score=score,
                core_score=score,
                visible_score=score,
            )
        )

    def sync(self, *flags: str, url: str | None = None, key: str | None = None) -> Any:
        return run_cli(
            "immich-sync",
            "--db",
            str(self.db),
            "--url",
            url or self.backend.url,
            "--tag-prefix",
            self.prefix,
            "--favorite-min-score",
            "8",
            *flags,
            home=self.root,
            env={"IMMICH_API_KEY": key or self.backend.sync_key, "BROWSER": "true"},
        )

    def state(self) -> dict[str, tuple[list[str], bool]]:
        return {key: self.backend.asset(asset) for key, asset in self.assets.items()}

    def own_tags(self) -> list[str]:
        return sorted(t for t in self.backend.tag_names() if self.token in t)

    def before(self) -> dict[str, tuple[list[str], bool]]:
        """The state the constructor left behind."""
        untouched: dict[str, tuple[list[str], bool]] = {k: ([], False) for k in self.assets}
        untouched["match"] = ([self.user_tag], False)
        untouched["unrelated"] = ([self.user_tag], True)
        untouched["plain"] = ([], True)
        return untouched

    def synced(self) -> dict[str, tuple[list[str], bool]]:
        """The only state an applied sync may produce."""
        after = self.before()
        pushed = [f"{self.prefix}castle", f"{self.prefix}places/óbidos"]
        after["match"] = (sorted([self.user_tag, *pushed]), True)
        after["plain"] = ([f"{self.prefix}beach"], True)
        return after


# --- the checks ------------------------------------------------------------


def expect(got: object, wanted: object) -> None:
    # pytest does not rewrite asserts outside test modules.
    assert got == wanted, f"got {got}\nwanted {wanted}"


def check_preview_then_apply(scenario: Scenario) -> None:
    preview = scenario.sync()
    assert preview.returncode == 0, preview.stderr
    assert "2 matched, 4 unmatched, 3 tag(s) to push, 1 favourite(s)" in preview.stderr
    assert "3 of 3 tag(s) would be created" in preview.stderr
    expect(scenario.state(), scenario.before())
    expect(scenario.own_tags(), [scenario.user_tag])

    applied = scenario.sync("--apply")
    assert applied.returncode == 0, applied.stderr
    assert "2 matched, 4 unmatched, 3 tag(s) to push, 1 favourite(s)" in applied.stderr
    assert "Pushed tags for 2 asset(s) and 1 favourite(s)." in applied.stderr
    assert "Warning" not in applied.stderr
    expect(scenario.state(), scenario.synced())


def check_ambiguous_and_undated_photos_are_left_alone(scenario: Scenario) -> None:
    applied = scenario.sync("--apply")
    assert applied.returncode == 0, applied.stderr
    reasons = {
        "twin": "2 assets matched; ambiguous",
        "nodate": "no capture date locally",
        "moved": "no asset with that filename",
        "absent": "no asset with that filename",
    }
    for name, reason in reasons.items():
        (line,) = [x for x in applied.stderr.splitlines() if f"-{name}.jpg" in x]
        assert reason in line, line
    state, before = scenario.state(), scenario.before()
    for key in ("match-last-year", "twin-1", "twin-2", "nodate", "moved", "errored", "unrelated"):
        assert state[key] == before[key], key


def check_a_second_apply_changes_nothing(scenario: Scenario) -> None:
    first = scenario.sync("--apply")
    assert first.returncode == 0, first.stderr
    state, tags = scenario.state(), scenario.own_tags()
    second = scenario.sync("--apply")
    assert second.returncode == 0, second.stderr
    expect((scenario.state(), scenario.own_tags()), (state, tags))
    preview = scenario.sync()
    assert "0 of 3 tag(s) would be created" in preview.stderr, preview.stderr


def check_retry_after_failures(scenario: Scenario) -> None:
    """Failures injected between the CLI and the server, then a clean retry."""
    with fault_proxy(scenario.backend.url) as proxy:
        # The server applies the write, the answer is lost: the client retries.
        proxy.fail("PUT", "/api/tags/assets", status=503, times=1, after_forwarding=True)
        lost = scenario.sync("--apply", url=proxy.url)
        assert lost.returncode == 0, lost.stderr
        assert proxy.failed == 1
        expect(scenario.state(), scenario.synced())

    other = Scenario(scenario.backend, scenario.root / "second")
    with fault_proxy(other.backend.url) as proxy:
        # A lasting failure half way through: tags are in, favourites are not.
        proxy.fail("PUT", "/api/assets", status=500, times=99)
        broken = other.sync("--apply", url=proxy.url)
        assert broken.returncode == 1, broken.stderr
        assert "PUT /assets returned 500" in broken.stderr
        partial = other.state()
        expect(partial, {**other.synced(), "match": (other.synced()["match"][0], False)})
    again = other.sync("--apply")
    assert again.returncode == 0, again.stderr
    expect(other.state(), other.synced())
    # The first library's assets were not touched by any of this.
    expect(scenario.state(), scenario.synced())


def check_refused_and_unreachable(scenario: Scenario) -> None:
    refused = scenario.sync("--apply", key="not-a-key")
    assert refused.returncode == 1, refused.stderr
    assert "returned 401" in refused.stderr
    assert "not-a-key" not in refused.stdout + refused.stderr
    gone = scenario.sync("--apply", url=f"http://127.0.0.1:{free_port()}")
    assert gone.returncode == 1, gone.stderr
    assert "Error:" in gone.stderr and "Traceback" not in gone.stderr
    expect(scenario.state(), scenario.before())
    expect(scenario.own_tags(), [scenario.user_tag])


# --- fault injection -------------------------------------------------------


class _Proxy:
    def __init__(self, url: str) -> None:
        self.url = url
        self.failed = 0
        self._rules: list[dict] = []

    def fail(
        self, method: str, path: str, *, status: int, times: int, after_forwarding: bool = False
    ) -> None:
        self._rules.append(
            {
                "match": (method, path),
                "status": status,
                "times": times,
                "after": after_forwarding,
            }
        )


@contextmanager
def serving(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


#: What ``immich-sync`` calls. The proxy forwards nothing else.
_ROUTES = (
    ("POST", "/api/search/metadata"),
    ("GET", "/api/tags"),
    ("PUT", "/api/tags"),
    ("PUT", "/api/tags/assets"),
    ("PUT", "/api/assets"),
)
_INJECTED = b'{"message": "injected failure"}'


@contextmanager
def fault_proxy(upstream: str) -> Iterator[_Proxy]:
    """Forward to the loopback server *upstream*, failing what the test asks to fail."""
    proxy = _Proxy("")
    port = urlsplit(upstream).port

    def forward(route: tuple[str, str], body: bytes, headers: dict) -> tuple[int, bytes]:
        # Host, method and path are constants of this module, never request text.
        connection = HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            connection.request(route[0], route[1], body=body, headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.read()
        finally:
            connection.close()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, body: bytes) -> tuple[int, bytes]:
            route = next((r for r in _ROUTES if r == (self.command, self.path)), None)
            if route is None:
                return 404, b'{"message": "not a route of the proxy"}'
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() in ("x-api-key", "content-type", "accept")
            }
            rule = next((r for r in proxy._rules if r["match"] == route and r["times"] > 0), None)
            if rule is None:
                return forward(route, body, headers)
            if rule["after"]:
                forward(route, body, headers)  # applied, and the answer is lost
            rule["times"] -= 1
            proxy.failed += 1
            return rule["status"], _INJECTED

        def _handle(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, content = self._answer(body)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = do_PUT = _handle

        def log_message(self, *_args: object) -> None:
            pass

    with serving(Handler) as url:
        proxy.url = url
        yield proxy
