"""CLI-30 against a real immich 3.2.0 server. Local only.

Run it through ``python scripts/workflows/immich_live.py``, which starts a
disposable server and sets the environment. Without that it is skipped. Never
point it at a server that holds real photos: it uploads and tags assets.
"""

from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path

import pytest
import requests

from tests.workflows import immich_support as support

URL = os.environ.get("PYIMGTAG_TEST_IMMICH_URL", "")

pytestmark = pytest.mark.skipif(
    not URL.startswith("http://127.0.0.1:"),
    reason="run scripts/workflows/immich_live.py to start a disposable server",
)


class RealImmich:
    def __init__(self) -> None:
        self.url = URL
        self.sync_key = os.environ["PYIMGTAG_TEST_IMMICH_SYNC_KEY"]
        self._session = requests.Session()
        self._session.trust_env = False
        self._session.headers["x-api-key"] = os.environ["PYIMGTAG_TEST_IMMICH_ADMIN_KEY"]

    def _call(self, method: str, path: str, **kwargs):
        answer = self._session.request(method, f"{self.url}/api{path}", timeout=60, **kwargs)
        assert answer.status_code < 300, f"{method} {path}: {answer.status_code} {answer.text}"
        return answer.json() if answer.content else None

    def upload(self, photo: Path, taken_at: datetime) -> str:
        stamp = taken_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        with open(photo, "rb") as fh:
            made = self._call(
                "POST",
                "/assets",
                data={"fileCreatedAt": stamp, "fileModifiedAt": stamp},
                files={"assetData": (photo.name, fh, "image/jpeg")},
            )
        assert made["status"] == "created", made
        # The EXIF date is in place only after immich has read the file.
        deadline = time.monotonic() + 120
        while True:
            asset = self._call("GET", f"/assets/{made['id']}")
            if (asset.get("exifInfo") or {}).get("dateTimeOriginal"):
                assert asset["localDateTime"].startswith(stamp[:19]), asset["localDateTime"]
                return made["id"]
            assert time.monotonic() < deadline, f"immich did not read {photo.name}"
            time.sleep(0.5)

    def add_tag(self, asset_id: str, tag: str) -> None:
        (made,) = self._call("PUT", "/tags", json={"tags": [tag]})
        self._call("PUT", "/tags/assets", json={"tagIds": [made["id"]], "assetIds": [asset_id]})

    def favorite(self, asset_id: str) -> None:
        self._call("PUT", "/assets", json={"ids": [asset_id], "isFavorite": True})

    def asset(self, asset_id: str) -> tuple[list[str], bool]:
        asset = self._call("GET", f"/assets/{asset_id}")
        return sorted(tag["value"] for tag in asset.get("tags") or []), asset["isFavorite"]

    def tag_names(self) -> list[str]:
        # A nested tag also creates its parents; report only what can be pushed.
        values = [tag["value"] for tag in self._call("GET", "/tags")]
        return [v for v in values if not any(o.startswith(f"{v}/") for o in values)]


@pytest.fixture
def scenario(tmp_path: Path) -> support.Scenario:
    return support.Scenario(RealImmich(), tmp_path)


@pytest.mark.workflow("CLI-30", case="success", kind="real")
def test_preview_writes_nothing_and_apply_writes_the_preview(scenario) -> None:
    support.check_preview_then_apply(scenario)


@pytest.mark.workflow("CLI-30", case="safety", kind="real")
def test_ambiguous_and_undated_photos_are_left_alone(scenario) -> None:
    support.check_ambiguous_and_undated_photos_are_left_alone(scenario)


@pytest.mark.workflow("CLI-30", case="success", kind="real")
def test_the_tags_are_still_there_after_immich_rewrites_its_sidecars(tmp_path: Path) -> None:
    """immich writes a sidecar after tagging and reads the tags back from it."""
    server = RealImmich()
    libraries = [support.Scenario(server, tmp_path / str(n)) for n in range(5)]
    time.sleep(5)  # let immich finish what the setup started
    for library in libraries:
        applied = library.sync("--apply")
        assert applied.returncode == 0, applied.stderr
    time.sleep(10)
    for library in libraries:
        support.expect(library.state(), library.synced())


@pytest.mark.workflow("CLI-30", case="success", kind="real")
def test_a_second_apply_changes_nothing(scenario) -> None:
    support.check_a_second_apply_changes_nothing(scenario)


@pytest.mark.workflow("CLI-30", case="safety", kind="real")
def test_retry_after_failures_reaches_the_same_state(scenario) -> None:
    support.check_retry_after_failures(scenario)


@pytest.mark.workflow("CLI-30", case="safety", kind="real")
def test_a_refused_key_and_a_dead_server_change_nothing(scenario) -> None:
    support.check_refused_and_unreachable(scenario)
