"""CLI-30 against a fake immich 3.2.0 server: the simulated API contract.

The fake refuses request bodies that do not fit the pinned slice of immich's
OpenAPI specification. It shows what the command does with answers shaped like
immich's; it does not show what immich does. For that, see
tests/local/test_immich_server.py.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from tests.test_immich import SpecViolation, body_schema, validate
from tests.workflows import immich_support as support


class FakeImmich:
    """Just enough server state for the four endpoints the client uses."""

    sync_key = "fake-server-key"
    url = ""

    def __init__(self) -> None:
        self.assets: dict[str, dict] = {}
        self.tags: dict[str, str] = {}  # full path -> id
        self.violations: list[str] = []

    # --- what the test does to the server ---------------------------------

    def upload(self, photo: Path, taken_at: datetime) -> str:
        asset_id = str(uuid.uuid4())
        stamp = taken_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.assets[asset_id] = {
            "id": asset_id,
            "originalFileName": photo.name,
            "localDateTime": stamp,
            "fileCreatedAt": stamp,
            "tags": set(),
            "isFavorite": False,
        }
        return asset_id

    def add_tag(self, asset_id: str, tag: str) -> None:
        tag_id = self.tags.setdefault(tag, str(uuid.uuid4()))
        self.assets[asset_id]["tags"].add(tag_id)

    def favorite(self, asset_id: str) -> None:
        self.assets[asset_id]["isFavorite"] = True

    def asset(self, asset_id: str) -> tuple[list[str], bool]:
        names = {tag_id: name for name, tag_id in self.tags.items()}
        asset = self.assets[asset_id]
        return sorted(names[t] for t in asset["tags"]), asset["isFavorite"]

    def tag_names(self) -> list[str]:
        return list(self.tags)

    # --- the HTTP API -----------------------------------------------------

    def handle(self, method: str, path: str, body: dict) -> object:
        if method != "GET":
            operation = path.removeprefix("/api")
            try:
                validate(body, body_schema(operation, method.lower()))
            except SpecViolation as exc:
                self.violations.append(f"{method} {path}: {exc}")
                raise
        if (method, path) == ("POST", "/api/search/metadata"):
            wanted = body["filter"]["originalFileName"]["eq"]
            window = body["filter"].get("takenAt", {})
            items = [
                {k: v for k, v in a.items() if k not in ("tags", "isFavorite")}
                for a in self.assets.values()
                if a["originalFileName"] == wanted
                and window.get("gte", "") <= a["fileCreatedAt"] <= window.get("lte", "9")
            ]
            return {"assets": {"items": items}}
        if (method, path) == ("GET", "/api/tags"):
            return [{"id": i, "value": name} for name, i in self.tags.items()]
        if (method, path) == ("PUT", "/api/tags"):
            for name in body["tags"]:
                self.tags.setdefault(name, str(uuid.uuid4()))
            return [{"id": self.tags[name], "value": name} for name in body["tags"]]
        if (method, path) == ("PUT", "/api/tags/assets"):
            for asset_id in body["assetIds"]:
                self.assets[asset_id]["tags"].update(body["tagIds"])
            return {"count": len(body["assetIds"])}
        if (method, path) == ("PUT", "/api/assets"):
            for asset_id in body["ids"]:
                self.assets[asset_id]["isFavorite"] = body["isFavorite"]
            return None
        raise KeyError(path)


@pytest.fixture
def backend() -> Iterator[FakeImmich]:
    fake = FakeImmich()

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.headers["x-api-key"] != fake.sync_key:
                status, answer = 401, {"message": "Invalid API key"}
            else:
                try:
                    answer = fake.handle(self.command, self.path, json.loads(raw or b"{}"))
                    status = 200
                except (SpecViolation, KeyError) as exc:
                    status, answer = 400, {"message": str(exc)}
            content = b"" if answer is None else json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = do_PUT = _handle

        def log_message(self, *_args: object) -> None:
            pass

    with support.serving(Handler) as url:
        fake.url = url
        yield fake
    assert fake.violations == []


@pytest.fixture
def scenario(backend: FakeImmich, tmp_path: Path) -> support.Scenario:
    return support.Scenario(backend, tmp_path)


@pytest.mark.workflow("CLI-30", case="success", kind="simulated")
def test_preview_writes_nothing_and_apply_writes_the_preview(scenario) -> None:
    support.check_preview_then_apply(scenario)


@pytest.mark.workflow("CLI-30", case="safety", kind="simulated")
def test_ambiguous_and_undated_photos_are_left_alone(scenario) -> None:
    support.check_ambiguous_and_undated_photos_are_left_alone(scenario)


@pytest.mark.workflow("CLI-30", case="success", kind="simulated")
def test_a_second_apply_changes_nothing(scenario) -> None:
    support.check_a_second_apply_changes_nothing(scenario)


@pytest.mark.workflow("CLI-30", case="safety", kind="simulated")
def test_retry_after_failures_reaches_the_same_state(scenario) -> None:
    support.check_retry_after_failures(scenario)


@pytest.mark.workflow("CLI-30", case="safety", kind="simulated")
def test_a_refused_key_and_a_dead_server_change_nothing(scenario) -> None:
    support.check_refused_and_unreachable(scenario)
