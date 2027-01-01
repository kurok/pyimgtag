"""A ``watch`` that is stopped, and started again on a folder that changed meanwhile.

The long run, many cycles with the memory watched, is
``scripts/workflows/reliability.py watch``.
"""

from __future__ import annotations

import subprocess  # nosec B404 — the tests run this interpreter on a fixed script
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e_support import child_env, own_interpreter, run_cli
from tests.workflows.library_seed import Album, FakeModel, images, save_photo, serve


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        yield served


def test_a_restarted_watch_does_each_picture_once(tmp_path: Path, model: FakeModel) -> None:
    album = Album(tmp_path)
    for number in (1, 2, 3):
        save_photo(album.photos / f"{number}.jpg", number)
    # A file is tagged in the second cycle that sees it unchanged.
    command = album.tag_args(model, "--interval", "0.1", "--max-cycles", "3", command="watch")

    first = run_cli(*command, home=album.home)
    assert first.returncode == 0, first.stderr
    assert model.calls == {1: 1, 2: 1, 3: 1}

    save_photo(album.photos / "1.jpg", 1, scale=1.5)
    (album.photos / "2.jpg").unlink()
    save_photo(album.photos / "4.jpg", 4)
    second = run_cli(*command, home=album.home)

    assert second.returncode == 0, second.stderr
    assert model.calls == {1: 2, 2: 1, 3: 1, 4: 1}
    assert {name: row["status"] for name, row in images(album.db).items()} == {
        "1.jpg": "ok",
        "2.jpg": "ok",
        "3.jpg": "ok",
        "4.jpg": "ok",
    }


def test_the_started_process_is_the_interpreter_that_runs(tmp_path: Path) -> None:
    """What ``kill()`` ends and ``wait()`` waits for has to be the program itself."""
    env = child_env(tmp_path)
    process = subprocess.Popen(  # nosec B603 — this interpreter and a fixed script
        [own_interpreter(env), "-c", "import os, sys, pyimgtag; print(os.getpid(), sys.prefix)"],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    out, _ = process.communicate(timeout=60)
    assert out.strip().split(" ", 1) == [str(process.pid), sys.prefix]


def test_on_windows_a_virtual_environment_is_entered_without_its_launcher(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", "venv-python.exe")
    monkeypatch.setattr(sys, "_base_executable", "base-python.exe")
    env: dict[str, str] = {}
    assert own_interpreter(env) == "base-python.exe"
    assert env == {"__PYVENV_LAUNCHER__": "venv-python.exe"}
