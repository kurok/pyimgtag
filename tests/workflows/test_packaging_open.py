"""Opening a database that another process holds: the wait can be stopped.

The wait lasts up to a minute, because an upgrade takes that long on a large
library. SQLite's own wait runs in C, where no signal handler does, so pyimgtag
waits in short steps.
"""

from __future__ import annotations

import signal
import sqlite3
import subprocess  # nosec B404 — the tests run this interpreter on a fixed script
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from pyimgtag.db import progress_db
from pyimgtag.db.progress_db import SCHEMA_VERSION, DatabaseBusyError, ProgressDB
from tests.e2e_support import child_env
from tests.workflows.library_seed import Album, FakeModel, save_photo, serve, start_cli, time_limit

posix_signals = pytest.mark.skipif(
    sys.platform == "win32", reason="Ctrl-C cannot be sent to one child process there"
)

_CHILD = """
import sys
from pyimgtag.main import main
print("ready", flush=True)
sys.exit(main(sys.argv[1:]))
"""


def _older_database(path: Path) -> None:
    """A database that an upgrade has to lock: one version behind, with a row."""
    ProgressDB(path).close()
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO processed_images (file_path) VALUES ('/p/a.jpg')")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")
        conn.commit()


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


@pytest.fixture
def held(tmp_path: Path) -> Iterator[Path]:
    """A database in the middle of another process's write."""
    database = tmp_path / "progress.db"
    _older_database(database)
    with closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        yield database


def _stop(process: subprocess.Popen[str], number: int) -> tuple[str, float]:
    """Send *number* to our child; return its stderr and how long it took to end."""
    # Long enough to be inside the wait, and it must still be in it.
    time.sleep(1.0)
    assert process.poll() is None
    assert process.pid > 1
    sent = time.monotonic()
    process.send_signal(number)
    _out, err = process.communicate(timeout=15)
    return err, time.monotonic() - sent


@posix_signals
def test_ctrl_c_ends_the_wait_for_a_database(held: Path) -> None:
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    process = subprocess.Popen(  # nosec B603 — this interpreter and a fixed script
        [sys.executable, "-c", _CHILD, "status", "--db", str(held)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=child_env(held.parent),
    )
    try:
        assert process.stdout is not None
        with time_limit(process):
            assert process.stdout.readline() == "ready\n"
        _err, took = _stop(process, signal.SIGINT)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode != 0
    assert took < 5


@posix_signals
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM], ids=["ctrl-c", "sigterm"])
def test_watch_stops_while_it_waits_for_a_database(held: Path, number: int) -> None:
    album = Album(held.parent)
    save_photo(album.photos / "1.jpg", 1)
    with serve(FakeModel()) as model:
        process = start_cli(*album.tag_args(model, command="watch"), home=album.home)
        try:
            assert process.stderr is not None
            with time_limit(process):
                assert "watching " in process.stderr.readline()
            err, took = _stop(process, number)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    assert process.returncode == 0, err
    assert "stopped" in err and "Traceback" not in err
    assert took < 5
    assert _version(held) == SCHEMA_VERSION - 1


def test_a_requested_stop_ends_the_wait(held: Path) -> None:
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        ProgressDB(held, stop_requested=lambda: True)
    assert time.monotonic() - started < 5


def test_the_wait_ends_at_its_limit(held: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(progress_db, "_OPEN_BUSY_TIMEOUT_MS", 600)
    started = time.monotonic()
    with pytest.raises(DatabaseBusyError, match="has it locked"):
        ProgressDB(held)
    assert 0.5 <= time.monotonic() - started < 5
    assert _version(held) == SCHEMA_VERSION - 1
