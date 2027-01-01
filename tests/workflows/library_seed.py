"""Disposable photo libraries and a counting stand-in for Ollama.

Every seeded photo carries its number in the picture itself, as a row of black
and white blocks that survives the resize and JPEG encoding the client does.
:class:`FakeModel` reads the number back, so it can answer with fixed tags per
photo and count the calls per photo, whatever order they arrive in.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import random
import signal
import sqlite3
import subprocess  # nosec B404 — the tests run the package's own entry point
import threading
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image

from pyimgtag.cache import DiskCache
from tests.e2e_support import child_env, own_interpreter, run_cli

MODEL = "gemma4:e4b"
#: No test may open a page in the browser of the person who runs it.
_NO_BROWSER = {"BROWSER": "true"}
_BITS = 8
_BLOCK = 40
_WIDTH = _BITS * _BLOCK
_HEIGHT = 240
#: Óbidos in Portugal, as the EXIF GPS block stores it.
OBIDOS = (39.3606, -9.1571)


def picture(number: int, *, scene: int | None = None, scale: float = 1.0) -> Image.Image:
    """Return the picture of photo *number*.

    The upper part is a coarse random pattern made from *scene* (default: the
    number), so two scenes have unrelated perceptual hashes and two photos of
    one scene have nearly the same hash.
    """
    pattern = random.Random(number if scene is None else scene)  # nosec B311 — test picture
    coarse = Image.new("RGB", (8, 6))
    coarse.putdata([tuple(pattern.randrange(256) for _ in range(3)) for _ in range(48)])
    image = coarse.resize((_WIDTH, _HEIGHT), Image.Resampling.BICUBIC)
    for bit in range(_BITS):
        colour = "white" if number >> bit & 1 else "black"
        image.paste(colour, (bit * _BLOCK, _HEIGHT - 20, (bit + 1) * _BLOCK, _HEIGHT))
    if scale != 1.0:
        image = image.resize((int(_WIDTH * scale), int(_HEIGHT * scale)))
    return image


def photo_number(image: Image.Image) -> int:
    """Read the number :func:`picture` drew."""
    strip = image.convert("L").resize((_WIDTH, _HEIGHT))
    row = _HEIGHT - 8
    return sum(
        1 << bit
        for bit in range(_BITS)
        if strip.getpixel((bit * _BLOCK + _BLOCK // 2, row)) > 127  # type: ignore[operator]
    )


def _exif(date: str | None, gps: tuple[float, float] | None) -> Image.Exif:
    exif = Image.Exif()
    if date:
        exif.get_ifd(0x8769)[0x9003] = date
    if gps:

        def dms(value: float) -> tuple[float, float, float]:
            value = abs(value)
            minutes = (value % 1) * 60
            return (float(int(value)), float(int(minutes)), round((minutes % 1) * 60, 2))

        exif.get_ifd(0x8825).update(
            {
                1: "N" if gps[0] >= 0 else "S",
                2: dms(gps[0]),
                3: "E" if gps[1] >= 0 else "W",
                4: dms(gps[1]),
            }
        )
    return exif


def save_photo(
    path: Path,
    number: int,
    *,
    date: str | None = None,
    gps: tuple[float, float] | None = None,
    scene: int | None = None,
    scale: float = 1.0,
    quality: int = 90,
) -> Path:
    """Write photo *number* to *path* in the format its extension names."""
    path.parent.mkdir(parents=True, exist_ok=True)
    options: dict[str, Any] = {"exif": _exif(date, gps)} if date or gps else {}
    if path.suffix.lower() in (".jpg", ".jpeg"):
        options["quality"] = quality
    picture(number, scene=scene, scale=scale).save(path, **options)
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def hashes(folder: Path) -> dict[str, str]:
    """Return relative path -> SHA-256 for every file below *folder*."""
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    return {p.relative_to(folder).as_posix(): sha256(p) for p in files}


def rows(db: Path, query: str, *values: object) -> list[dict[str, Any]]:
    """Run a read-only query on a database no other process is using."""
    connection = sqlite3.connect(db)
    try:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(query, values)]
    finally:
        connection.close()


def images(db: Path) -> dict[str, dict[str, Any]]:
    """Return file name -> ``processed_images`` row."""
    found = rows(db, "SELECT * FROM processed_images ORDER BY file_path")
    return {Path(row["file_path"]).name: row for row in found}


def seed_geocoder(cache_dir: Path) -> None:
    """Put the answer for :data:`OBIDOS` in the geocoding cache, so nothing is looked up."""
    DiskCache(cache_dir / "geocode_cache.json").set(
        f"{round(OBIDOS[0], 2)},{round(OBIDOS[1], 2)}",
        {
            "nearest_place": "Óbidos",
            "nearest_city": "Óbidos",
            "nearest_region": "Leiria",
            "nearest_country": "Portugal",
            "nearest_country_code": "PT",
        },
    )


class FakeModel:
    """What the fake Ollama server answers, and what it was asked.

    Attributes:
        calls: Tag requests per photo number.
        judged: Judge requests per photo number.
        prompts: The tagging prompts, in the order they arrived.
        tags: Photo number -> tags, where the default ``photo-N`` is not wanted.
        cleanup: Photo number -> cleanup class (default ``keep``).
        scores: Photo number -> the judge's ``score``, sent as it is.
        broken: Photos whose requests get an HTTP 500.
        busy: Photos whose next request gets an HTTP 503, once.
        hold: The photo whose request waits for :attr:`release`.
        reached: Set when the request for :attr:`hold` has arrived.
    """

    def __init__(self, models: tuple[str, ...] = (MODEL,)) -> None:
        self.models = models
        self.calls: Counter[int] = Counter()
        self.judged: Counter[int] = Counter()
        self.prompts: list[str] = []
        self.tags: dict[int, list[str]] = {}
        self.cleanup: dict[int, str] = {}
        self.scores: dict[int, object] = {}
        self.broken: set[int] = set()
        self.busy: set[int] = set()
        self.hold: int | None = None
        self.reached = threading.Event()
        self.release = threading.Event()
        self.url = ""
        self._lock = threading.Lock()

    def answer(self, request: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        message = request["messages"][-1]
        with Image.open(io.BytesIO(base64.b64decode(message["images"][0]))) as sent:
            number = photo_number(sent)
        judging = '"score"' in message["content"]
        with self._lock:
            (self.judged if judging else self.calls)[number] += 1
            if not judging:
                self.prompts.append(message["content"])
            busy = number in self.busy
            self.busy.discard(number)
        if number == self.hold:
            self.reached.set()
            self.release.wait(60)
        if busy:
            return 503, {"error": "server busy"}
        if number in self.broken:
            return 500, {"error": "model crashed"}
        if judging:
            reply: dict[str, Any] = {
                "score": self.scores.get(number, 5),
                "reason": f"reason {number}",
            }
        else:
            reply = {
                "tags": self.tags.get(number, [f"photo-{number}", "castle"]),
                "summary": f"Summary of photo {number}",
                "scene_category": "outdoor_travel",
                "emotional_tone": "positive",
                "cleanup_class": self.cleanup.get(number, "keep"),
                "has_text": False,
                "text_summary": None,
                "event_hint": "travel",
                "significance": "medium",
            }
        return 200, {"message": {"content": json.dumps(reply)}}


@contextmanager
def serve(model: FakeModel) -> Iterator[FakeModel]:
    """Serve *model* on a free loopback port until the block exits."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: object) -> None:
            body = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if status == 503:
                    self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # the client was interrupted and is gone

        def do_GET(self) -> None:  # noqa: N802 — http.server API
            self._send(200, {"models": [{"name": name} for name in model.models]})

        def do_POST(self) -> None:  # noqa: N802 — http.server API
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self._send(*model.answer(request))

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    model.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield model
    finally:
        model.release.set()
        server.shutdown()
        server.server_close()
        thread.join(5)


def expect(
    result: subprocess.CompletedProcess[str], code: int = 0
) -> subprocess.CompletedProcess[str]:
    """Return *result* when its exit code is *code*; keeps the call out of an ``assert``."""
    assert result.returncode == code, result.stdout + result.stderr
    return result


@contextmanager
def time_limit(process: subprocess.Popen[str], seconds: float = 60) -> Iterator[None]:
    """Kill *process* when the block takes too long, so that reading from it ends."""
    timer = threading.Timer(seconds, process.kill)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def start_cli(
    *args: str, home: Path, env: Mapping[str, str] | None = None
) -> subprocess.Popen[str]:
    """Start ``python -m pyimgtag *args`` and return the running process."""
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        # A shell starts background jobs like this, and a child inherits it.
        signal.signal(signal.SIGINT, signal.default_int_handler)
    child = child_env(home, {**_NO_BROWSER, **(env or {})})
    return subprocess.Popen(  # nosec B603 — fixed interpreter and module
        # After kill() and wait() the program is gone and its database free.
        [own_interpreter(child), "-m", "pyimgtag", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=child,
    )


class Album:
    """A photo folder with its own home, database and geocoding cache."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.photos = home / "photos"
        self.db = home / "progress.db"
        self.cache = home / "geocode"
        self.photos.mkdir(parents=True, exist_ok=True)
        seed_geocoder(self.cache)

    def tag_args(self, model: FakeModel, *args: str, command: str = "run") -> list[str]:
        """Arguments of a ``run`` or ``watch`` of this album against *model*."""
        return [
            command,
            *("--input-dir", str(self.photos), "--ollama-url", model.url),
            *("--db", str(self.db), "--cache-dir", str(self.cache), "--no-web"),
            *args,
        ]

    def tag(
        self, model: FakeModel, *args: str, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run ``pyimgtag run`` to its end."""
        return run_cli(
            *self.tag_args(model, *args), home=self.home, env={**_NO_BROWSER, **(env or {})}
        )

    def cli(
        self, command: str, *args: str, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run another subcommand on this album's database."""
        return run_cli(
            command, *args, "--db", str(self.db), home=self.home, env={**_NO_BROWSER, **(env or {})}
        )


def read_keywords(path: Path) -> list[str]:
    """The keywords exiftool finds in *path*; needs exiftool."""
    shown = subprocess.run(  # nosec B603 B607 — fixed tool, test file
        ["exiftool", "-j", "-Subject", path.name],
        cwd=path.parent,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    found = json.loads(shown.stdout)[0].get("Subject", [])
    return found if isinstance(found, list) else [found]
