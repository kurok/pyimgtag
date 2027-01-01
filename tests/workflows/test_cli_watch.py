"""CLI-03: a real ``watch`` process over a folder that changes while it runs.

The service part of the row (install, start at login, uninstall) needs a guest
of its own and is not covered here.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import signal
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.e2e_support import run_cli
from tests.workflows.library_seed import (
    Album,
    FakeModel,
    hashes,
    images,
    picture,
    save_photo,
    serve,
    start_cli,
    time_limit,
)


class Watch:
    """A running ``watch``; :meth:`until` follows it cycle by cycle."""

    def __init__(self, album: Album, model: FakeModel, *args: str) -> None:
        options = ("--interval", "0.2", *args)
        command = album.tag_args(model, *options, command="watch")
        self.process = start_cli(*command, home=album.home)
        self.log: list[str] = []

    def until(self, pattern: str, lines: int = 400) -> str:
        """Read the log up to the next line that matches *pattern*."""
        assert self.process.stderr is not None
        with time_limit(self.process):
            for _ in range(lines):
                line = self.process.stderr.readline()
                self.log.append(line)
                if re.search(pattern, line):
                    return line
                if not line:
                    break
        raise AssertionError(f"no line like {pattern!r} in:\n{''.join(self.log[-30:])}")

    def cycles(self, count: int) -> None:
        for _ in range(count):
            self.until(r"\] cycle \d+:")

    def stop(self) -> int:
        """Ask it to end; where signals do not reach one child, kill it."""
        if self.process.poll() is None:
            assert self.process.pid > 1
            if sys.platform == "win32":
                self.process.kill()
            else:
                self.process.send_signal(signal.SIGTERM)
        _out, err = self.process.communicate(timeout=60)
        self.log.append(err)
        return self.process.returncode


@contextmanager
def watching(album: Album, model: FakeModel, *args: str) -> Iterator[Watch]:
    watch = Watch(album, model, *args)
    try:
        yield watch
    finally:
        if watch.process.poll() is None:
            watch.process.kill()
        watch.process.communicate(timeout=60)


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        yield served


@pytest.fixture
def album(tmp_path: Path) -> Album:
    made = Album(tmp_path)
    for number in (1, 2):
        save_photo(made.photos / f"{number}.jpg", number)
    return made


def lock_file(album: Album) -> Path:
    return album.db.with_name(album.db.name + ".watch.lock")


@pytest.mark.workflow("CLI-03", case="success", kind="simulated")
def test_watch_tags_new_and_changed_files_once(album: Album, model: FakeModel) -> None:
    with watching(album, model) as watch:
        watch.until("new 2 · tagged 2")
        save_photo(album.photos / "later" / "3.jpg", 3)
        watch.until("new 1 · tagged 1")
        save_photo(album.photos / "1.jpg", 1, scale=1.5)
        watch.until("new 1 · tagged 1")
        watch.cycles(4)
        assert lock_file(album).exists()
        code = watch.stop()
    assert model.calls == {1: 2, 2: 1, 3: 1}
    assert {name: row["status"] for name, row in images(album.db).items()} == {
        "1.jpg": "ok",
        "2.jpg": "ok",
        "3.jpg": "ok",
    }
    if sys.platform != "win32":
        assert code == 0
        assert not lock_file(album).exists()


@pytest.mark.workflow("CLI-03", case="safety", kind="simulated")
@pytest.mark.skipif(shutil.which("exiftool") is None, reason="needs exiftool")
def test_watch_does_not_tag_its_own_writes(album: Album, model: FakeModel) -> None:
    with watching(album, model, "--write-exif") as watch:
        watch.until("new 2 · tagged 2")
        written = hashes(album.photos)
        watch.cycles(6)
        watch.stop()
    assert model.calls == {1: 1, 2: 1}
    assert hashes(album.photos) == written


@pytest.mark.workflow("CLI-03", case="safety", kind="simulated")
def test_watch_waits_for_a_copy_to_end(album: Album, model: FakeModel) -> None:
    buffer = io.BytesIO()
    picture(3, scale=3).save(buffer, format="JPEG", quality=95)
    data = buffer.getvalue()
    size = len(data) // 5 + 1
    target = album.photos / "3.jpg"
    with watching(album, model) as watch:
        watch.until("new 2 · tagged 2")
        for start in range(0, 3 * size, size):
            with open(target, "ab") as copy:
                copy.write(data[start : start + size])
            watch.cycles(1)
        assert 3 not in model.calls
        # The copy stalls: the half file may be tried, but never as a photo.
        watch.cycles(4)
        assert 3 not in model.calls
        with open(target, "ab") as copy:
            copy.write(data[3 * size :])
        watch.until("new 1 · tagged 1 · errors 0")
        watch.cycles(3)
        watch.stop()
    assert model.calls == {1: 1, 2: 1, 3: 1}
    assert images(album.db)["3.jpg"]["status"] == "ok"


@pytest.mark.workflow("CLI-03", case="safety", kind="real")
def test_a_second_watch_is_refused_and_a_killed_one_is_replaced(
    album: Album, model: FakeModel
) -> None:
    again = album.tag_args(model, "--interval", "0.2", "--max-cycles", "3", command="watch")
    with watching(album, model) as watch:
        watch.until("tagged 2")
        refused = run_cli(*again, home=album.home)
        assert refused.returncode == 1
        # Not the pid of Popen: in a virtual environment on Windows that is a
        # launcher, and the watch is its child.
        holder = lock_file(album).read_text(encoding="utf-8")
        assert holder.isdecimal()
        assert f"another pyimgtag watch (pid {holder})" in refused.stderr
        watch.cycles(2)  # the first one goes on
        watch.process.kill()
        # Ends when nobody has the pipes open any more, so also not the child.
        watch.process.communicate(timeout=60)
    assert lock_file(album).exists()

    replaced = run_cli(*again, home=album.home)
    assert replaced.returncode == 0, replaced.stderr
    assert not lock_file(album).exists()
    assert model.calls == {1: 1, 2: 1}


@pytest.mark.workflow("CLI-03", case="safety", kind="real")
def test_a_stale_lock_is_recovered_when_its_pid_is_in_use_again(
    album: Album, model: FakeModel
) -> None:
    """After a restart the number in the lock often belongs to another program."""
    lock_file(album).write_text(str(os.getpid()), encoding="utf-8")
    command = album.tag_args(model, "--interval", "0.2", "--max-cycles", "3", command="watch")
    result = run_cli(*command, home=album.home)
    assert result.returncode == 0, result.stderr
    assert model.calls == {1: 1, 2: 1}
    assert not lock_file(album).exists()
