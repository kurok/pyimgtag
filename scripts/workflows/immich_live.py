"""Check ``pyimgtag immich-sync`` against a real, disposable immich server.

One command, from the repository root, in an environment with ``.[dev]``::

    python scripts/workflows/immich_live.py

It needs Docker with Compose and network access to GitHub and the image
registries. It downloads the compose file of the immich release pinned below,
starts the server, its database and its cache on a loopback port (no machine
learning), creates a throwaway account and keys, runs
``tests/local/test_immich_server.py`` and removes the containers and volumes.
No key or password is printed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import secrets
import shutil
import signal
import socket
import subprocess  # nosec B404
import sys
import tempfile
import time
from pathlib import Path

import requests

VERSION = "3.2.0"
RELEASE = f"https://github.com/immich-app/immich/releases/download/v{VERSION}"
#: sha256 of the release's docker-compose.yml, which pins the database and
#: cache images by digest.
COMPOSE_SHA256 = "fa98c3eb0884b0b88aaee11a9c9acb8cfb17a0f495d12c21358deb6d3e8a546b"
#: What ``immich-sync`` needs and nothing more.
SYNC_PERMISSIONS = ["asset.read", "asset.update", "tag.read", "tag.create", "tag.asset"]
ROOT = Path(__file__).resolve().parents[2]

OVERRIDE = """\
services:
  immich-server:
    container_name: {project}-server
    # The server exits if the database is not listening yet.
    restart: on-failure:10
    ports: !override
      - "127.0.0.1:{port}:2283"
    volumes: !override
      - upload:/data
  redis:
    container_name: {project}-redis
    restart: "no"
  database:
    container_name: {project}-postgres
    restart: "no"
    volumes: !override
      - pgdata:/var/lib/postgresql/data
volumes:
  upload:
  pgdata:
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _compose_file(work: Path) -> Path:
    answer = requests.get(f"{RELEASE}/docker-compose.yml", timeout=60)
    answer.raise_for_status()
    digest = hashlib.sha256(answer.content).hexdigest()
    if digest != COMPOSE_SHA256:
        raise SystemExit(f"docker-compose.yml of v{VERSION} changed: sha256 {digest}")
    path = work / "docker-compose.yml"
    path.write_bytes(answer.content)
    return path


def _write_private(path: Path, text: str) -> None:
    path.touch(mode=0o600)
    path.write_text(text, encoding="utf-8")


def _wait_for_server(base: str, timeout: float = 600) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # A refused or reset connection only means the server is still starting.
        with contextlib.suppress(requests.RequestException):
            if _local_session().get(f"{base}/server/ping", timeout=5).status_code == 200:
                return
        time.sleep(2)
    raise SystemExit("immich did not answer in time")


def _local_session() -> requests.Session:
    """For the server on loopback: no proxy or netrc from the environment."""
    session = requests.Session()
    session.trust_env = False
    return session


def _project_exists(project: str) -> bool:
    """Whether Docker already holds containers or volumes of *project*."""
    label = f"label=com.docker.compose.project={project}"
    return any(
        subprocess.run(  # nosec B603 B607
            ["docker", *listing, "--quiet", "--filter", label],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        for listing in (["ps", "--all"], ["volume", "ls"])
    )


def _stop(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)  # unwinds, so the clean-up runs


def _post(url: str, body: dict, token: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    answer = _local_session().post(url, json=body, headers=headers, timeout=60)
    if answer.status_code >= 300:
        raise SystemExit(f"POST {url} returned {answer.status_code}")
    return answer.json()


def _create_keys(base: str) -> tuple[str, str]:
    """Make the throwaway admin account; return (admin key, sync key)."""
    login = {"email": "admin@example.com", "password": secrets.token_urlsafe(24)}
    _post(f"{base}/auth/admin-sign-up", {**login, "name": "admin"})
    token = _post(f"{base}/auth/login", login)["accessToken"]
    admin, sync = (
        _post(f"{base}/api-keys", {"name": name, "permissions": permissions}, token)["secret"]
        for name, permissions in (("setup", ["all"]), ("sync", SYNC_PERMISSIONS))
    )
    return admin, sync


def _disable_machine_learning(base: str, admin: str) -> None:
    headers = {"x-api-key": admin}
    session = _local_session()
    config = session.get(f"{base}/system-config", headers=headers, timeout=60).json()
    config["machineLearning"]["enabled"] = False
    session.put(
        f"{base}/system-config", json=config, headers=headers, timeout=60
    ).raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--project",
        default=f"pyimgtag-immich-{secrets.token_hex(3)}",
        help="Compose project name; it must not exist yet (default: a new random name)",
    )
    parser.add_argument("pytest_args", nargs="*", help="more arguments for pytest, after --")
    args = parser.parse_args()

    if _project_exists(args.project):
        # The clean-up removes volumes, so never take over somebody's project.
        raise SystemExit(f"the Compose project {args.project} already exists")
    for name in ("SIGTERM", "SIGHUP"):  # Windows has no SIGHUP
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop)

    work = Path(tempfile.mkdtemp(prefix="pyimgtag-immich-"))
    port = _free_port()
    compose = ["docker", "compose", "--project-name", args.project]
    try:
        _write_private(
            work / ".env",
            f"IMMICH_VERSION=v{VERSION}\nDB_PASSWORD={secrets.token_hex(24)}\n"
            "DB_USERNAME=postgres\nDB_DATABASE_NAME=immich\n"
            "UPLOAD_LOCATION=upload\nDB_DATA_LOCATION=pgdata\n",
        )
        (work / "override.yml").write_text(
            OVERRIDE.format(project=args.project, port=port), encoding="utf-8"
        )
        compose += ["-f", str(_compose_file(work)), "-f", str(work / "override.yml")]
        compose += ["--env-file", str(work / ".env"), "--project-directory", str(work)]
        try:
            # The machine-learning service is not named, so it never starts.
            subprocess.run(  # nosec B603
                [*compose, "up", "--detach", "--quiet-pull", "immich-server"], check=True
            )
            base = f"http://127.0.0.1:{port}/api"
            _wait_for_server(base)
            admin, sync = _create_keys(base)
            _disable_machine_learning(base, admin)
            version = _local_session().get(f"{base}/server/version", timeout=30).json()
            found = ".".join(str(version[part]) for part in ("major", "minor", "patch"))
            print(f"immich {found} at 127.0.0.1:{port}", flush=True)
            if found != VERSION:
                raise SystemExit(f"expected immich {VERSION}")
            env = {
                **os.environ,
                "BROWSER": "true",  # no child may open a tab in the user's browser
                "PYIMGTAG_TEST_IMMICH_URL": f"http://127.0.0.1:{port}",
                "PYIMGTAG_TEST_IMMICH_ADMIN_KEY": admin,
                "PYIMGTAG_TEST_IMMICH_SYNC_KEY": sync,
            }
            return subprocess.run(  # nosec B603
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/local/test_immich_server.py",
                    "--override-ini=addopts=",
                    "-v",
                    "-rs",
                    *args.pytest_args,
                ],
                cwd=ROOT,
                env=env,
                check=False,
            ).returncode
        finally:
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):  # let the clean-up finish
                if hasattr(signal, name):
                    signal.signal(getattr(signal, name), signal.SIG_IGN)
            subprocess.run(  # nosec B603
                [*compose, "down", "--volumes", "--remove-orphans"], check=False
            )
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
