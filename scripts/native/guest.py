"""What the native checks share: the guard, Apple Photos and the bookkeeping.

These checks change an Apple Photos library and use the Trash, so they run in a
disposable macOS guest and nowhere else. :func:`require_guest` stops them on any
other machine. docs/testing/LOCAL-TESTING.md says how to prepare the guest.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import platform
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

LIBRARY = Path.home() / "Pictures" / "Photos Library.photoslibrary"
#: Every photo that the checks import has a name that begins like this.
PREFIX = "native-"


def _sysctl(name: str) -> str:
    done = subprocess.run(
        ["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, check=False
    )
    return done.stdout.strip()


@functools.cache
def require_guest() -> None:
    """Stop unless this is a virtual Mac. Everything that reaches macOS asks first."""
    model = _sysctl("hw.model") if sys.platform == "darwin" else sys.platform
    if not model.startswith("VirtualMac"):
        print(
            f"Stopped: this is {model}, not a virtual Mac. Run it in the Tart guest only.",
            file=sys.stderr,
        )
        sys.exit(2)


def require_disposable_library() -> None:
    """Stop when the library has a photo that these checks did not import."""
    foreign = [item.name for item in photos_items().values() if not item.name.startswith(PREFIX)]
    if foreign:
        sys.exit(f"Stopped: the Photos library has {len(foreign)} photo(s) of somebody else.")


def osascript(*lines: str, timeout: float = 60) -> str:
    """Run an AppleScript; raise with its message when it fails."""
    require_guest()
    done = subprocess.run(
        ["/usr/bin/osascript", "-"],
        input="\n".join(lines),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if done.returncode:
        raise RuntimeError(done.stderr.strip())
    return done.stdout.rstrip("\n")


def photos(*lines: str, timeout: float = 60) -> str:
    return osascript('tell application "Photos"', *lines, "end tell", timeout=timeout)


def _quoted(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


@dataclass(frozen=True)
class Item:
    """One photo as Photos shows it."""

    uuid: str
    name: str
    keywords: tuple[str, ...]
    description: str
    title: str

    @property
    def original(self) -> Path:
        """The file in the library. Photos keeps the name in its database only."""
        (path,) = (LIBRARY / "originals" / self.uuid[0]).glob(f"{self.uuid}.*")
        return path


def photos_items() -> dict[str, Item]:
    """Return original file name -> photo, for the whole library."""
    found = photos(
        "set fields to ASCII character 31",
        "set rows to {}",
        "repeat with m in (get media items)",
        "set k to keywords of m",
        "if k is missing value then set k to {}",
        "set AppleScript's text item delimiters to ASCII character 29",
        "set k to k as text",
        "set d to description of m",
        'if d is missing value then set d to ""',
        "set t to name of m",
        'if t is missing value then set t to ""',
        "set end of rows to (id of m) & fields & (filename of m) & fields & k & fields"
        " & d & fields & t",
        "end repeat",
        "set AppleScript's text item delimiters to ASCII character 30",
        "return rows as text",
        timeout=120,
    )
    items = {}
    for row in filter(None, found.split("\x1e")):
        identifier, name, keywords, description, title = row.split("\x1f")
        words = tuple(sorted(filter(None, keywords.split("\x1d"))))
        items[name] = Item(identifier.split("/")[0], name, words, description, title)
    return items


def import_photos(paths: Iterable[Path]) -> dict[str, Item]:
    """Copy *paths* into the library; return the new photos by file name."""
    paths = list(paths)
    files = ", ".join(f"POSIX file {_quoted(path)}" for path in paths)
    photos(f"import {{{files}}} skip check duplicates yes", timeout=120)
    items = photos_items()
    return {path.name: items[path.name] for path in paths}


def albums() -> dict[str, list[str]]:
    """Return album name -> sorted file names, for the albums at the top level."""
    found = photos(
        "set rows to {}",
        "repeat with a in (get albums)",
        "set AppleScript's text item delimiters to ASCII character 29",
        "set members to (filename of media items of a) as text",
        "set end of rows to (name of a) & (ASCII character 31) & members",
        "end repeat",
        "set AppleScript's text item delimiters to ASCII character 30",
        "return rows as text",
    )
    rows = (row.split("\x1f") for row in filter(None, found.split("\x1e")))
    return {name: sorted(filter(None, members.split("\x1d"))) for name, members in rows}


def quit_photos() -> None:
    osascript(
        'tell application "Photos" to quit',
        "repeat 60 times",
        'if application "Photos" is not running then return',
        "delay 0.5",
        "end repeat",
        'error "Photos did not quit"',
    )


def forget_explanation() -> None:
    """Make Photos explain the Recently Deleted album again after a delete."""
    require_guest()
    subprocess.run(
        ["/usr/bin/defaults", "delete", "com.apple.Photos", "RecentlyDeletedItemsConfirmed"],
        capture_output=True,
        check=False,
    )


def originals() -> dict[str, str]:
    """Return original file -> SHA-256, for every original in the library."""
    files = sorted(p for p in (LIBRARY / "originals").rglob("*") if p.is_file())
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


class Blocked(Exception):
    """The guest does not have what a check needs; the message names it."""


@dataclass
class Checks:
    """Collects what one scenario found."""

    found: list[dict[str, object]] = field(default_factory=list)

    def __call__(self, claim: str, holds: object, shown: object = "") -> None:
        entry: dict[str, object] = {"claim": claim, "holds": bool(holds)}
        if not holds:
            entry["shown"] = str(shown)[-2000:]
        self.found.append(entry)
        print(f"  {'ok  ' if holds else 'FAIL'} {claim}", flush=True)
        if not holds:
            print(f"       {entry['shown']}", flush=True)


@dataclass(frozen=True)
class Scenario:
    name: str
    rows: tuple[str, ...]
    run: Callable[[Path, Checks], None]
    about: str


def cli(
    args: list[str],
    home: Path,
    python: str = sys.executable,
    *,
    cwd: Path | None = None,
    **env: str,
) -> subprocess.CompletedProcess[str]:
    """Run ``pyimgtag *args`` to its end with *home* as the home directory."""
    require_guest()
    from tests.e2e_support import child_env

    return subprocess.run(
        [python, "-m", "pyimgtag", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=child_env(home, {"BROWSER": "true", **env}),
        cwd=cwd,
        timeout=600,
        check=False,
    )


def versions() -> dict[str, str]:
    """Return what a result has to be read with."""
    info = "/System/Applications/Photos.app/Contents/Info"
    photos_version = subprocess.run(
        ["/usr/bin/defaults", "read", info, "CFBundleShortVersionString"],
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "macos": platform.mac_ver()[0],
        "photos": photos_version.stdout.strip(),
        "python": platform.python_version(),
        "model": _sysctl("hw.model"),
        "source": os.environ.get("PYIMGTAG_SOURCE", "unknown"),
    }
