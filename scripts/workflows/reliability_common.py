"""Shared parts of the reliability runs. These run inside the containers.

The model is :class:`Model`, a stand-in that answers like Ollama with fixed
tags. The numbers of a run with it are those of pyimgtag, not of a model.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
import subprocess  # nosec B404 — runs the installed pyimgtag in a disposable container
import sys
import threading
import urllib.request
from collections import Counter
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODEL = "gemma4:e4b"
_REPLY = {"tags": ["beach", "sunset", "castle"], "summary": "A test picture.", "score": 7}


class Model:
    """A stand-in for Ollama on loopback that counts the calls per picture."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def _send(self, payload: object) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802 — http.server API
                self._send({"models": [{"name": MODEL}]})

            def do_POST(self) -> None:  # noqa: N802 — http.server API
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                images = request["messages"][-1].get("images") or [""]
                calls.append(hashlib.sha256(images[0].encode()).hexdigest())
                self._send({"message": {"content": json.dumps(_REPLY)}})

            def log_message(self, *_args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def repeated(self) -> int:
        """How many calls were for a picture the model had already seen."""
        return sum(count - 1 for count in Counter(self.calls).values())


def child_env(home: Path, db: Path | None = None) -> dict[str, str]:
    """Environment of a pyimgtag process that stays below *home*."""
    env = dict(os.environ)
    env.update(
        HOME=str(home),
        PYIMGTAG_NO_UPDATE_CHECK="1",
        PYTHONUNBUFFERED="1",
        BROWSER="true",
    )
    env.pop("PYIMGTAG_DB", None)
    if db is not None:
        env["PYIMGTAG_DB"] = str(db)
    return env


def run(
    command: list[str], home: Path, db: Path | None = None, timeout: float = 900
) -> subprocess.CompletedProcess[str]:
    """Run *command* and capture its output."""
    return subprocess.run(  # nosec B603 — commands built by these scripts
        command,
        capture_output=True,
        text=True,
        env=child_env(home, db),
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    )


def kill(process: subprocess.Popen) -> None:
    """Kill a process that this script started, and collect it."""
    if process.poll() is None:
        assert process.pid > 1
        process.kill()
    process.communicate(timeout=60)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def get(url: str) -> int:
    """GET a loopback URL; return the status."""
    assert url.startswith("http://127.0.0.1:")
    with urllib.request.urlopen(url, timeout=30) as response:  # nosec B310 — loopback only
        return int(response.status)


def make_photos(folder: Path, count: int, size: tuple[int, int], start: int = 0) -> None:
    """Write *count* synthetic JPEGs with a capture date, no two alike."""
    from PIL import Image, ImageDraw

    folder.mkdir(parents=True, exist_ok=True)
    noise = Image.effect_noise((size[0] // 4, size[1] // 4), 40).resize(size)
    for number in range(start, start + count):
        colour = (number * 37 % 256, number * 91 % 256, number * 53 % 256)
        image = Image.blend(noise.convert("RGB"), Image.new("RGB", size, colour), 0.5)
        draw = ImageDraw.Draw(image)
        # The number as blocks, which survive the resize done before the model call.
        block = size[0] // 16
        for bit in range(16):
            fill = "white" if number >> bit & 1 else "black"
            draw.rectangle((bit * block, 0, (bit + 1) * block - 1, size[1] // 8), fill=fill)
        exif = Image.Exif()
        exif.get_ifd(0x8769)[0x9003] = f"2026:{1 + number % 12:02}:{1 + number % 28:02} 12:00:00"
        image.save(folder / f"photo-{number:05}.jpg", quality=85, exif=exif)


def db_state(db: Path) -> dict:
    """Integrity verdict, schema version and row counts of every table."""
    with closing(sqlite3.connect(db)) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
            "version": conn.execute("PRAGMA user_version").fetchone()[0],
            # Table names come from the database's own catalogue.
            "rows": {
                table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]  # nosec B608
                for table in tables
            },
        }


def tree_bytes(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_blocks * 512
            except FileNotFoundError:
                continue
    return total


class Report:
    """Named checks and measurements, written as one JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict = {"checks": [], "load_at_start": os.getloadavg()}

    def check(self, name: str, ok: bool, detail: object = "") -> bool:
        self.data["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f": {detail}"), flush=True)
        return bool(ok)

    def note(self, key: str, value: object) -> None:
        self.data[key] = value
        print(f"{key}: {json.dumps(value)}", flush=True)

    def finish(self) -> int:
        self.data["load_at_end"] = os.getloadavg()
        failed = [c["name"] for c in self.data["checks"] if not c["ok"]]
        self.data["failed"] = failed
        self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        print(f"{len(self.data['checks']) - len(failed)} passed, {len(failed)} failed", flush=True)
        return 1 if failed else 0


def main_guard() -> None:
    """Refuse to run outside a container: these scripts fill disks and kill children."""
    if not Path("/.dockerenv").exists():
        sys.exit("run this through scripts/workflows/reliability.py")
