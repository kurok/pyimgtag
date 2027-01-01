"""Helpers for end-to-end tests that drive the real CLI and dashboard.

These run ``python -m pyimgtag`` and ``python -m pyimgtag.webapp`` as child
processes against a database in ``tmp_path``, with ``HOME`` pointed at
``tmp_path`` so nothing touches the developer's real cache. The dashboard
binds to a free loopback port; no test reaches the network or Ollama.
"""

from __future__ import annotations

import itertools
import json
import os
import socket
import subprocess  # nosec B404 — the tests run the package's own entry points
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

_SRC = Path(__file__).resolve().parent.parent / "src"


def child_env(home: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an environment for a child process isolated under *home*."""
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(_SRC), env.get("PYTHONPATH")]))
    env["PYTHONIOENCODING"] = "utf-8"
    # The CLI otherwise asks PyPI for a newer release on every invocation.
    env["PYIMGTAG_NO_UPDATE_CHECK"] = "1"
    # Model downloads and cloud calls fail at once: nothing listens on this port.
    env["HTTPS_PROXY"] = env["https_proxy"] = "http://127.0.0.1:9"
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    env.pop("PYIMGTAG_DB", None)
    if extra:
        env.update(extra)
    return env


def own_interpreter(env: dict[str, str]) -> str:
    """Return the interpreter to start, so that the process started is the one that runs.

    In a virtual environment on Windows ``sys.executable`` is a launcher that
    starts the interpreter as its child. ``kill()`` then ends the launcher, and
    ``wait()`` returns while the interpreter is still ending; a database it had
    open can answer "disk I/O error" for that moment. Starting the interpreter
    itself, and telling it its environment, is what :mod:`multiprocessing` does.
    *env* is changed to say so.
    """
    if sys.platform != "win32" or sys.executable == sys._base_executable:
        return sys.executable
    env["__PYVENV_LAUNCHER__"] = sys.executable
    return sys._base_executable


def run_cli(
    *args: str,
    home: Path,
    env: Mapping[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m pyimgtag *args`` and capture its output."""
    return subprocess.run(  # nosec B603 — fixed interpreter and module
        [sys.executable, "-m", "pyimgtag", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=child_env(home, env),
        timeout=timeout,
        check=False,
    )


def free_port() -> int:
    """Return a TCP port on 127.0.0.1 that is free right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def serves(base: str, db_path: Path) -> bool:
    """True when the server at *base* answers for *db_path*, not for another database."""
    try:
        served = requests.get(f"{base}/health", timeout=1).json()["db"]
    except (requests.RequestException, ValueError, KeyError):
        return False
    return Path(served).resolve() == db_path.resolve()


@contextmanager
def dashboard(db_path: Path, home: Path, timeout: float = 60.0, attempts: int = 3) -> Iterator[str]:
    """Serve the dashboard for *db_path*; yield its base URL until the block exits.

    ``free_port`` can race with another xdist worker grabbing the same port
    before the child binds it, so a child that exits during startup is
    retried on a fresh port. Until then the other worker's server can answer
    on that port; only one that serves *db_path* counts.
    """
    for attempt in range(attempts):
        try:
            proc, base = _start_dashboard(db_path, home, timeout)
        except _ExitedEarly:
            if attempt == attempts - 1:
                raise
            continue
        try:
            yield base
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(10)
        return


class _ExitedEarly(RuntimeError):
    """The dashboard child exited before it answered ``/health``."""


def _start_dashboard(
    db_path: Path, home: Path, timeout: float
) -> tuple[subprocess.Popen[bytes], str]:
    port = free_port()
    env = child_env(
        home,
        {
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "PYIMGTAG_DB": str(db_path),
            "PYIMGTAG_LOG_LEVEL": "warning",
        },
    )
    log = home / f"dashboard-{port}.log"
    with open(log, "w", encoding="utf-8") as out:
        proc = subprocess.Popen(  # nosec B603 — fixed interpreter and module
            [own_interpreter(env), "-m", "pyimgtag.webapp"],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + timeout
    while True:
        if proc.poll() is not None:
            raise _ExitedEarly(f"dashboard exited early:\n{log.read_text('utf-8')}")
        if serves(base, db_path):
            return proc, base
        if time.monotonic() > deadline:
            proc.kill()
            proc.wait(10)
            raise RuntimeError(f"dashboard did not start:\n{log.read_text('utf-8')}")
        time.sleep(0.1)


def assert_health_stays_responsive(
    app: object,
    slow_request: Callable[[str], requests.Response],
    entered: threading.Event,
    release: threading.Event,
) -> requests.Response:
    """Serve *app* in a thread and check ``/health`` answers during a slow request.

    *slow_request* gets the base URL and issues the request whose handler is
    patched to set *entered* and then wait for *release*. While it is held,
    ``GET /health`` must answer; afterwards the slow request is released and
    its response returned.
    """
    from pyimgtag.webapp.server_thread import DashboardServer

    # free_port() can race with a parallel xdist worker taking the same port
    # before uvicorn binds it; a server that fails to start retries on another.
    for _ in range(3):
        server = DashboardServer(app, host="127.0.0.1", port=free_port())
        if server.start(ready_timeout=15.0):
            break
        server.stop()
    else:
        raise AssertionError("dashboard thread did not start")
    result: dict[str, requests.Response] = {}
    worker = threading.Thread(
        target=lambda: result.setdefault("r", slow_request(server.url)), daemon=True
    )
    try:
        worker.start()
        assert entered.wait(15.0), "the slow handler was never reached"
        health = requests.get(f"{server.url}/health", timeout=5)
        assert health.status_code == 200
        assert worker.is_alive(), "the slow request finished before /health was checked"
    finally:
        release.set()
        worker.join(15.0)
        server.stop()
    assert "r" in result, "the slow request never completed"
    return result["r"]


@contextmanager
def fake_ollama(
    *,
    models: tuple[str, ...] = ("gemma4:latest",),
    chat_status: int = 200,
    judge_reply: str = '{"score": 7, "reason": "fine"}',
    tag_reply: str = "{}",
    tag_replies: Sequence[str] | None = None,
    received: list[dict] | None = None,
) -> Iterator[str]:
    """Serve a minimal Ollama on loopback; yield its base URL.

    ``GET /api/tags`` lists *models*. ``POST /api/chat`` answers with
    *chat_status*; on 200 the reply is *judge_reply* for a judge prompt (one
    that asks for a ``"score"``) and *tag_reply* otherwise. *tag_replies*,
    when given, are served in turn (cycling) instead of *tag_reply*. Every
    chat request body is appended to *received*.
    """
    tag_turn = itertools.count()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: object) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 — http.server API
            self._send(200, {"models": [{"name": m} for m in models]})

        def do_POST(self) -> None:  # noqa: N802 — http.server API
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if received is not None:
                received.append(request)
            if chat_status != 200:
                self._send(chat_status, {"error": "model crashed"})
                return
            prompt = request["messages"][-1]["content"]
            if '"score"' in prompt:
                reply = judge_reply
            elif tag_replies:
                reply = tag_replies[next(tag_turn) % len(tag_replies)]
            else:
                reply = tag_reply
            self._send(200, {"message": {"content": reply}})

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
