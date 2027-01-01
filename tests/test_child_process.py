"""Ctrl-C and time limits while another program works for pyimgtag."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess  # nosec B404
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from pyimgtag import applescript_writer, child_process, exiftool, heic_converter, video
from tests.e2e_support import child_env
from tests.terminal import python_in_terminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX terminal")

#: Writes like exiftool: into a temporary file that must not exist, then renames it.
_SLOW_WRITER = """\
import os, signal, sys, time
lines = open(sys.argv[-1], encoding="utf-8").read().splitlines()
photo, temporary = lines[-1], lines[-1] + "_exiftool_tmp"
if os.path.exists(temporary):
    sys.exit("Error: Temporary file already exists: " + temporary)
with open(temporary, "w") as handle:
    handle.write("written")
def clean_up(*_):
    os.unlink(temporary)
    sys.exit(1)
signal.signal(signal.SIGINT, signal.SIG_IGN if "-stubborn" in lines else clean_up)
open(photo + ".begun", "w").close()
time.sleep(float(lines[0].partition("=")[2]))
os.replace(temporary, photo)
"""


@pytest.fixture
def slow_writer(tmp_path: Path) -> Path:
    tool = tmp_path / "bin" / "exiftool"
    tool.parent.mkdir()
    tool.write_text(f"#!{sys.executable}\n{_SLOW_WRITER}", encoding="utf-8")
    tool.chmod(0o755)
    return tool


@posix_only
@pytest.mark.parametrize("presses", [1, 2])
@pytest.mark.parametrize("path", ["serial", "parallel"])
def test_ctrl_c_lets_a_metadata_write_end(
    slow_writer: Path, tmp_path: Path, path: str, presses: int
) -> None:
    photo = tmp_path / "a.jpg"
    photo.write_text("before", encoding="utf-8")
    script = tmp_path / "write.py"
    script.write_text(
        textwrap.dedent(
            """
            import sys
            from pyimgtag import exiftool
            from pyimgtag.concurrent_pipeline import run_pipeline

            tool, photo, path, seconds = sys.argv[1:]

            def write(*_):
                done = exiftool.run([tool, "-wait=" + seconds, photo])
                print("wrote", done.returncode, done.stderr, flush=True)

            if path == "serial":
                write()
            else:
                run_pipeline([1], lambda item: item, write, jobs=2)
            """
        ),
        encoding="utf-8",
    )
    env = child_env(tmp_path)
    begun = tmp_path / "a.jpg.begun"

    code, shown = python_in_terminal(
        *(str(script), str(slow_writer), str(photo), path, "1.5"),
        env=env,
        begun=begun,
        presses=presses,
    )

    assert photo.read_text(encoding="utf-8") == "written", shown
    assert not (tmp_path / "a.jpg_exiftool_tmp").exists(), shown
    if path == "serial":
        assert code != 0 and "KeyboardInterrupt" in shown
    elif presses == 1:
        assert code == 0 and "wrote 0" in shown
    code, shown = python_in_terminal(
        str(script), str(slow_writer), str(photo), path, "0", env=env, begun=begun
    )
    assert code == 0 and "wrote 0" in shown, shown


@posix_only
@pytest.mark.parametrize("option", ["-polite", "-stubborn"])
def test_a_write_that_takes_too_long_leaves_nothing_behind(
    slow_writer: Path, tmp_path: Path, option: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exiftool, "_STOP_SECONDS", 1)
    photo = tmp_path / "a.jpg"
    photo.write_text("before", encoding="utf-8")

    with pytest.raises(subprocess.TimeoutExpired):
        exiftool.run([str(slow_writer), "-wait=60", option, str(photo)], timeout=2)

    assert (tmp_path / "a.jpg.begun").exists()
    assert photo.read_text(encoding="utf-8") == "before"
    assert not (tmp_path / "a.jpg_exiftool_tmp").exists()


def test_a_program_behind_a_launcher_is_ended_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a virtual environment on Windows, python.exe starts the real one as its child."""
    monkeypatch.setattr(exiftool, "_STOP_SECONDS", 2)
    beats = tmp_path / "beats"
    script = tmp_path / "stubborn.py"
    script.write_text(
        "import signal, sys, time\n"
        "signal.signal(getattr(signal, 'SIGBREAK', signal.SIGINT), signal.SIG_IGN)\n"
        "for _ in range(600):\n"
        "    with open(sys.argv[1], 'a') as handle:\n"
        "        handle.write('.')\n"
        "    time.sleep(0.1)\n",
        encoding="utf-8",
    )

    with pytest.raises(subprocess.TimeoutExpired):
        exiftool._execute([sys.executable, str(script), str(beats)], 3)

    time.sleep(0.5)  # the last beat may be under way
    ended = beats.stat().st_size
    time.sleep(1)
    assert beats.stat().st_size == ended > 0


@posix_only
def test_a_temporary_file_of_another_write_is_not_removed(
    slow_writer: Path, tmp_path: Path
) -> None:
    other = tmp_path / "a.jpg_exiftool_tmp"
    other.write_text("not ours", encoding="utf-8")
    result = exiftool.run([str(slow_writer), "-wait=0", str(tmp_path / "a.jpg")])
    assert result.returncode == 1
    assert other.read_text(encoding="utf-8") == "not ours"


@posix_only
def test_a_terminal_cannot_reach_the_helper_programs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parallel run waits for them after Ctrl-C and stores what they answered."""
    tool = tmp_path / "tool"
    tool.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        "print(os.getpgrp(), os.isatty(0), sys.stdin.read() if sys.argv[-1] == '-' else '')\n",
        encoding="utf-8",
    )
    tool.chmod(0o755)
    monkeypatch.setattr(applescript_writer, "_OSASCRIPT", str(tool))
    long_script = "x" * (applescript_writer._OSASCRIPT_STDIN_THRESHOLD + 1)
    answers = [
        exiftool.run([str(tool)]).stdout,
        video._run([str(tool)]).stdout,
        applescript_writer._run_osascript("short", 30)[0],
        applescript_writer._run_osascript(long_script, 30)[0],
    ]
    assert answers[3].split()[2] == long_script
    for answer in answers:
        group, terminal = answer.split()[:2]
        assert int(group) != os.getpgrp()
        assert terminal == "False"


@posix_only
def test_a_terminal_cannot_reach_the_heic_converter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "sips"
    tool.write_text(
        f"#!{sys.executable}\nimport os, sys\nopen(sys.argv[-1], 'w').write(str(os.getpgrp()))\n",
        encoding="utf-8",
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    photo = tmp_path / "a.heic"
    photo.touch()
    converted = heic_converter.convert_heic_to_jpeg(photo, tmp_path / "out")
    assert int(converted.read_text()) != os.getpgrp()


def _press() -> None:
    signal.raise_signal(signal.SIGINT)


def test_ctrl_c_is_raised_after_the_block() -> None:
    steps = []
    with pytest.raises(KeyboardInterrupt), child_process.ctrl_c_waits():
        _press()
        _press()
        steps.append("went on")
    assert steps == ["went on"]
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_the_handler_of_the_program_gets_every_press() -> None:
    presses = []
    previous = signal.signal(signal.SIGINT, lambda number, _frame: presses.append(number))
    try:
        with child_process.ctrl_c_waits():
            _press()
            _press()
            assert presses == []
        assert presses == [signal.SIGINT, signal.SIGINT]
    finally:
        signal.signal(signal.SIGINT, previous)


def test_off_the_main_thread_nothing_changes() -> None:
    seen = []

    def work() -> None:
        with child_process.ctrl_c_waits():
            seen.append(signal.getsignal(signal.SIGINT))

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(30)
    assert seen == [signal.getsignal(signal.SIGINT)]


@pytest.mark.skipif(not shutil.which("exiftool"), reason="requires exiftool on PATH")
def test_a_real_write_still_works(tmp_path: Path) -> None:
    from pyimgtag.exif_writer import write_exif_description
    from tests.workflows.library_seed import save_photo

    photo = save_photo(tmp_path / "a.jpg", 1)
    assert write_exif_description(str(photo), description="x", keywords=["castle"]) is None
    assert [p.name for p in tmp_path.iterdir()] == ["a.jpg"]
