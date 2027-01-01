"""A seeded, disposable library and the servers the browser workflows need.

:func:`seed` builds a library of real image files plus a progress database in a
directory of the test's own. :func:`serve` runs the real dashboard on it. Only
loopback is involved: map tiles come from :func:`tile_server`, and the child's
``PATH`` is cut so that no test can start ``osascript``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
import sqlite3
import subprocess  # nosec B404 — the tests run the package's own entry points
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests
from PIL import Image, ImageDraw

from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import child_env, dashboard, free_port, run_cli

CLIP = Path(__file__).parent / "fixtures" / "clip.mp4"

#: Nothing listens here, so a page that asks for a tile gets no answer.
NO_TILES = "http://127.0.0.1:9/{z}/{x}/{y}.png"

#: name -> the stored model result. ``score`` is the judge score, None = unjudged.
PHOTOS: dict[str, dict] = {
    "beach.jpg": {
        "tags": ["beach", "sunset"],
        "image_date": "2024-03-17T18:30:00",
        "gps": (38.7223, -9.1393),
        "nearest_city": "Lisbon",
        "nearest_country": "Portugal",
        "scene_category": "outdoor_travel",
        "score": 9,
    },
    "castle.jpg": {
        "tags": ["castle", "Óbidos"],
        "image_date": "2024-03-17T12:00:00",
        "gps": (39.3606, -9.1571),
        "nearest_city": "Óbidos",
        "nearest_country": "Portugal",
        "scene_category": "outdoor_travel",
        "score": 7,
    },
    "dog.jpg": {
        "tags": ["dog", "park"],
        "image_date": "2024-04-08T13:14:00",
        "gps": (52.52, 13.405),
        "nearest_city": "Berlin",
        "nearest_country": "Germany",
        "scene_category": "outdoor_leisure",
        "cleanup_class": "review",
        "score": 4,
    },
    "cat.jpg": {
        "tags": ["cat", "indoor"],
        "image_date": "2023-11-30T09:00:00",
        "gps": (50.45, 30.523),
        "nearest_city": "Kyiv",
        "nearest_country": "Ukraine",
        "scene_category": "indoor_home",
        "cleanup_class": "delete",
    },
    "sign.jpg": {
        "tags": ["sign"],
        "image_date": "2024-08-21T11:11:11",
        "has_text": True,
        "scene_category": "indoor_home",
    },
    # No capture date and no position.
    "undated.jpg": {"tags": ["beach"]},
    # The corners of the coordinate system.
    "north.jpg": {"tags": ["pole"], "image_date": "2022-06-01T00:00:00", "gps": (90.0, 180.0)},
    "south.jpg": {"tags": ["pole"], "image_date": "2022-06-02T00:00:00", "gps": (-90.0, -180.0)},
    "broken.jpg": {"tags": [], "status": "error", "error": "Could not parse JSON"},
    "clip.mp4": {"tags": ["waves"], "image_date": "2024-03-18T08:00:00", "media_type": "video"},
}


def write_picture(path: Path, seed: str, size: tuple[int, int] = (320, 240)) -> None:
    """Write a block pattern that *seed* alone decides, so no two hash alike."""
    rng = random.Random(seed)  # nosec B311 — test pictures, not secrets
    img = Image.new("RGB", (8, 8))
    img.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(64)])
    img.resize(size, Image.Resampling.NEAREST).save(path, quality=92)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class Library:
    """One seeded library: ``<root>/photos`` and ``<root>/library.db``."""

    root: Path
    home: Path
    persons: dict[str, int] = field(default_factory=dict)
    faces: dict[str, int] = field(default_factory=dict)

    @property
    def photos(self) -> Path:
        return self.root / "photos"

    @property
    def db(self) -> Path:
        return self.root / "library.db"

    def path(self, name: str) -> str:
        """The stored path of one photo."""
        return str(self.photos / name)

    def query(self, sql: str, *args: object) -> list[tuple]:
        """Read the database as another process would, after the server wrote it."""
        with _connect(self.db) as con:
            return con.execute(sql, args).fetchall()

    def execute(self, sql: str, *args: object) -> None:
        with _connect(self.db) as con:
            con.execute(sql, args)
            con.commit()

    def tags(self, name: str) -> list[str]:
        row = self.query("SELECT tags FROM processed_images WHERE file_path = ?", self.path(name))
        return json.loads(row[0][0])

    def cleanup(self, name: str) -> str | None:
        sql = "SELECT cleanup_class FROM processed_images WHERE file_path = ?"
        return self.query(sql, self.path(name))[0][0]

    def hashes(self, below: Path | None = None) -> dict[str, str]:
        """SHA-256 of every file below *below* (the photo folder by default)."""
        top = below or self.photos
        return {
            p.relative_to(top).as_posix(): sha256(p) for p in sorted(top.rglob("*")) if p.is_file()
        }

    def manifest(self) -> dict:
        """Everything the library holds: photo hashes and every database row."""
        rows: dict[str, list] = {}
        with _connect(self.db) as con:
            names = "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            for (table,) in con.execute(names).fetchall():
                cursor = con.execute(f'SELECT * FROM "{table}"')  # nosec B608 — from the schema
                rows[table] = sorted(repr(row) for row in cursor.fetchall())
        return {"files": self.hashes(), "rows": rows}

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the write lock, as a run that is writing does: saves fail."""
        con = sqlite3.connect(self.db)
        try:
            con.execute("BEGIN IMMEDIATE")
            yield
        finally:
            con.rollback()
            con.close()

    def backup(self) -> Path:
        """Copy the library aside; no server may be running on it."""
        target = self.root.with_name(self.root.name + ".pristine")
        shutil.copytree(self.root, target)
        return target

    def restore(self, pristine: Path) -> None:
        """Put the copy back; no server may be running on the library."""
        shutil.rmtree(self.root)
        shutil.copytree(pristine, self.root)


@contextmanager
def _connect(db: Path) -> Iterator[sqlite3.Connection]:
    con = sqlite3.connect(db, timeout=10)
    try:
        yield con
    finally:
        con.close()


def empty_library(tmp: Path) -> Library:
    """A library nobody has run on yet."""
    lib = Library(tmp / "lib", tmp / "home")
    lib.photos.mkdir(parents=True)
    lib.home.mkdir()
    with ProgressDB(lib.db):
        pass
    return lib


def seed(tmp: Path, *, faces: bool = True) -> Library:
    """Build the library under *tmp* from :data:`PHOTOS`."""
    lib = empty_library(tmp)
    with ProgressDB(lib.db) as db:
        for name, spec in PHOTOS.items():
            path = lib.photos / name
            if spec.get("media_type") == "video":
                shutil.copyfile(CLIP, path)
            else:
                write_picture(path, name)
            lat, lon = spec.get("gps", (None, None))
            status = spec.get("status", "ok")
            db.mark_done(
                path,
                ImageResult(
                    file_path=str(path),
                    file_name=name,
                    tags=spec["tags"],
                    scene_summary=f"A picture of {name.split('.')[0]}.",
                    scene_category=spec.get("scene_category"),
                    cleanup_class=spec.get("cleanup_class"),
                    nearest_city=spec.get("nearest_city"),
                    nearest_country=spec.get("nearest_country"),
                    gps_lat=lat,
                    gps_lon=lon,
                    image_date=spec.get("image_date"),
                    has_text=spec.get("has_text", False),
                    media_type=spec.get("media_type", "image"),
                    duration_sec=1.0 if spec.get("media_type") == "video" else None,
                    processing_status=status,
                    error_message=spec.get("error"),
                ),
            )
            if "score" in spec:
                score = spec["score"]
                db.save_judge_result(
                    JudgeResult(
                        file_path=str(path),
                        file_name=name,
                        scores=JudgeScores(
                            score=score,
                            verdict=f"Verdict for {name}",
                            reason=f"Reason for {name}",
                        ),
                        weighted_score=score,
                        core_score=score,
                        visible_score=score,
                    )
                )
        if faces:
            _seed_faces(lib, db)
    return lib


def _seed_faces(lib: Library, db: ProgressDB) -> None:
    """Synthetic identities: Alice (trusted), one unnamed cluster, two loose faces."""
    for name in ("group1.jpg", "group2.jpg"):
        picture = Image.new("RGB", (400, 300), (200, 200, 200))
        draw = ImageDraw.Draw(picture)
        for index, x in enumerate((20, 150, 280)):
            shade = (60 + 70 * index, 120, 200 - 60 * index)
            draw.ellipse([x, 60, x + 100, 180], fill=shade)
        picture.save(lib.photos / name, quality=92)
    lib.persons["alice"] = db.create_person("Alice", True, "manual", True)
    lib.persons["auto"] = db.create_person()
    layout = [
        ("a1", "group1.jpg", 20, "alice"),
        ("a2", "group2.jpg", 20, "alice"),
        ("b1", "group1.jpg", 150, "auto"),
        ("b2", "group2.jpg", 150, "auto"),
        ("loose1", "group1.jpg", 280, None),
        ("loose2", "group2.jpg", 280, None),
    ]
    for key, name, x, person in layout:
        face = db.insert_face(
            lib.path(name),
            FaceDetection(lib.path(name), x, 60, 100, 120, 0.9 - 0.01 * len(lib.faces)),
        )
        lib.faces[key] = face
        if person:
            db.set_person_id(face, lib.persons[person])


def add_events(lib: Library) -> None:
    """Group the dated photos with the real ``events detect``."""
    with isolated_env():
        result = run_cli("events", "detect", "--db", str(lib.db), home=lib.home)
    assert result.returncode == 0, result.stderr


def add_duplicates(lib: Library) -> list[str]:
    """Add a photo and two smaller copies, then run the real ``dedup scan``."""
    names = ["dup-large.jpg", "dup-medium.jpg", "dup-small.jpg"]
    with ProgressDB(lib.db) as db:
        for name, size in zip(names, ((640, 480), (480, 360), (320, 240))):
            write_picture(lib.photos / name, "duplicate", size)
            db.mark_done(
                lib.photos / name,
                ImageResult(file_path=lib.path(name), file_name=name, tags=["copy"]),
            )
    with isolated_env():
        result = run_cli("dedup", "scan", "--db", str(lib.db), home=lib.home)
    assert result.returncode == 0, result.stderr
    return names


def path_without_osascript() -> str:
    """``PATH`` without the directories that hold ``osascript``.

    The app runs Apple Photos scripts only when it finds the tool, so this keeps
    a dashboard on a Mac away from the real Photos library.
    """
    parts = os.environ.get("PATH", "").split(os.pathsep)
    return os.pathsep.join(p for p in parts if p and not (Path(p) / "osascript").exists())


@contextmanager
def isolated_env(**extra: str) -> Iterator[None]:
    """The environment every pyimgtag child of the browser workflows runs in."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", path_without_osascript())
        mp.setenv("PYIMGTAG_MAP_TILES", NO_TILES)
        mp.delenv("PYIMGTAG_SEARCH_MODEL_DIR", raising=False)
        mp.delenv("PYIMGTAG_ALLOW_REMOTE_HOST", raising=False)
        for key, value in extra.items():
            mp.setenv(key, value)
        yield


@contextmanager
def serve(lib: Library, **env: str) -> Iterator[str]:
    """Run the real dashboard on *lib*; yield its base URL."""
    with isolated_env(**env), dashboard(lib.db, lib.home) as base:
        yield base


@contextmanager
def tile_server() -> Iterator[tuple[str, list[str]]]:
    """A local map tile host; yield its URL template and the paths asked of it."""
    buffer = io.BytesIO()
    Image.new("RGB", (256, 256), (170, 210, 230)).save(buffer, "PNG")
    tile = buffer.getvalue()
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server API
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(tile)))
            self.end_headers()
            self.wfile.write(tile)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/{{z}}/{{x}}/{{y}}.png", asked
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def wait_until(condition: Callable[[], object], what: str, timeout: float = 30.0) -> None:
    """Poll *condition* until it is true, for state the browser cannot show."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def healthy(base: str) -> bool:
    try:
        return requests.get(f"{base}/health", timeout=1).status_code == 200
    except requests.RequestException:
        return False


def stop_process(proc: subprocess.Popen) -> None:
    """End a child this suite started."""
    if proc.poll() is None and proc.pid > 1:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)


def serves(base: str, lib: Library) -> bool:
    """True when the server at *base* answers for *lib*, not for another library."""
    try:
        served = requests.get(f"{base}/health", timeout=1).json()["db"]
    except (requests.RequestException, ValueError, KeyError):
        return False
    return Path(served).resolve() == lib.db.resolve()


@dataclass
class Cli:
    """A running ``python -m pyimgtag`` child and what it printed."""

    process: subprocess.Popen
    log: Path

    def output(self) -> str:
        return self.log.read_text("utf-8", errors="replace")


@contextmanager
def cli(*args: str, home: Path, env: dict[str, str] | None = None) -> Iterator[Cli]:
    """Start ``python -m pyimgtag *args``; stop it when the block ends."""
    log = home / f"cli-{time.monotonic_ns()}.log"
    with isolated_env(), open(log, "w", encoding="utf-8") as out:
        proc = subprocess.Popen(  # nosec B603 — fixed interpreter and module
            [sys.executable, "-m", "pyimgtag", *args],
            env=child_env(home, env),
            cwd=home,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        yield Cli(proc, log)
    finally:
        stop_process(proc)


@contextmanager
def cli_server(
    lib: Library, *command: str, port: int | None = None, env: dict[str, str] | None = None
) -> Iterator[str]:
    """Serve *lib* with ``pyimgtag review`` or ``pyimgtag faces ui``; yield the URL.

    A free port can be taken before the child binds it, so a child that ends
    during startup is started again on another, unless the caller chose one.
    """
    attempts = 1 if port else 3
    for attempt in range(attempts):
        chosen = port or free_port()
        base = f"http://127.0.0.1:{chosen}"
        args = (*command, "--db", str(lib.db), "--port", str(chosen), "--no-browser")
        with cli(*args, home=lib.home, env=env) as child:
            wait_until(
                lambda: child.process.poll() is not None or serves(base, lib),
                f"pyimgtag {' '.join(command)} to answer",
                60,
            )
            if child.process.poll() is None:
                yield base
                return
            assert attempt < attempts - 1, child.output()


@dataclass
class Model:
    """The controls of :func:`gated_ollama`."""

    url: str
    permits: threading.Semaphore
    asked: list[str]

    def answer(self, count: int = 1) -> None:
        """Let *count* model requests, waiting or still to come, be answered."""
        self.permits.release(count)


@contextmanager
def gated_ollama() -> Iterator[Model]:
    """A fake Ollama on loopback that holds each reply until the test allows it."""
    permits = threading.Semaphore(0)
    asked: list[str] = []
    reply = json.dumps({"tags": ["synthetic"], "summary": "A test picture."})

    class Handler(BaseHTTPRequestHandler):
        def _send(self, payload: object) -> None:
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 — http.server API
            self._send({"models": [{"name": "gemma4:e4b"}, {"name": "gemma4:latest"}]})

        def do_POST(self) -> None:  # noqa: N802 — http.server API
            self.rfile.read(int(self.headers["Content-Length"]))
            asked.append(self.path)
            if permits.acquire(timeout=60):
                self._send({"message": {"content": reply}})

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Model(f"http://127.0.0.1:{server.server_address[1]}", permits, asked)
    finally:
        permits.release(1000)
        server.shutdown()
        server.server_close()
        thread.join(5)
