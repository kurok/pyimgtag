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

from pyimgtag import applescript_writer, child_process, exif_writer, exiftool, heic_converter, video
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
ends = time.monotonic() + float(lines[0].partition("=")[2])
while time.monotonic() < ends:
    time.sleep(0.05)
try:
    os.rename(temporary, photo)
except OSError:
    # As exiftool does it: the photo goes, then the same rename is tried again.
    os.unlink(photo)
    os.rename(temporary, photo)
open(photo + ".ended", "w").close()
"""


@pytest.fixture(params=["direct", "wrapped"])
def any_writer(request: pytest.FixtureRequest, slow_writer: Path, tmp_path: Path) -> Path:
    """The slow writer, also behind a shell script that does not ``exec`` it."""
    if request.param == "direct":
        return slow_writer
    wrapper = tmp_path / "wrapper" / "exiftool"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/sh\n"{slow_writer}" "$@"\nexit $?\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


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
def test_a_write_that_takes_too_long_never_costs_the_photo(
    any_writer: Path, tmp_path: Path, option: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exiftool, "_STOP_SECONDS", 1)
    photo, left = tmp_path / "a.jpg", tmp_path / "a.jpg_exiftool_tmp"
    photo.write_text("before", encoding="utf-8")

    with pytest.raises(subprocess.TimeoutExpired) as stopped:
        exiftool.run([str(any_writer), "-wait=5", option, str(photo)], timeout=2)

    time.sleep(3)  # longer than the writer would need
    assert photo.read_text(encoding="utf-8") == "before"
    assert not (tmp_path / "a.jpg.ended").exists(), "the writer went on"
    if option == "-polite":
        assert not left.exists()
        assert stopped.value.unfinished == ""
    else:
        assert left.exists()
        assert f"{left}: when no exiftool is running, delete" in stopped.value.unfinished


@posix_only
def test_a_read_that_takes_too_long_leaves_the_write_of_another_program_alone(
    slow_writer: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read begins first, so the temporary file appears while it waits."""
    monkeypatch.setattr(exiftool, "_STOP_SECONDS", 1)
    photo = tmp_path / "a.jpg"
    photo.write_text("before", encoding="utf-8")
    reader, reading = tmp_path / "reader", tmp_path / "reading"
    reader.write_text(
        f"#!{sys.executable}\nimport signal, time\nopen({str(reading)!r}, 'w').close()\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    reader.chmod(0o755)

    def write() -> None:
        while not reading.exists():
            time.sleep(0.01)
        exiftool.run([str(slow_writer), "-wait=5", str(photo)])

    other = threading.Thread(target=write)
    other.start()
    with pytest.raises(subprocess.TimeoutExpired):
        exiftool.run([str(reader), "-json", str(photo)], timeout=2)
    other.join(30)

    assert photo.read_text(encoding="utf-8") == "written"


@posix_only
def test_a_program_that_cannot_be_ended_is_not_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hung drive can keep it alive after a kill."""
    monkeypatch.setattr(exiftool, "_STOP_SECONDS", 0.3)
    monkeypatch.setattr(child_process, "send_signal", lambda *_args: None)
    begun = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        exiftool._execute([sys.executable, "-c", "import time; time.sleep(8)"], 0.5)
    assert time.monotonic() - begun < 5


def test_the_error_of_a_write_names_the_file_that_was_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stopped(command: list[str], timeout: float) -> None:
        raise exiftool.TimedOut(command, timeout)

    monkeypatch.setattr(exiftool, "_execute", stopped)
    error = exif_writer._write(["exiftool", "-XMP:Title=x", "/photos/a.jpg"])
    assert error is not None
    assert error.startswith("exiftool timed out after 30 seconds. ")
    assert "/photos/a.jpg_exiftool_tmp" in error and "if a.jpg is missing" in error
    error = exif_writer._write(["exiftool", "-o", "/photos/a.xmp", "/photos/a.jpg"])
    assert error is not None
    assert f"{Path('/photos/a.xmp')} may be incomplete" in error


class _Child:
    """Looks like a process, and keeps what is sent to it."""

    def __init__(self, pid: object) -> None:
        self.pid = pid
        self.sent: list[int] = []

    def send_signal(self, number: int) -> None:
        self.sent.append(number)


@posix_only
@pytest.mark.parametrize(
    ("pid", "its_group", "our_group", "to_group"),
    [
        pytest.param(4321, 4321, 99, True, id="its-own-group"),
        pytest.param(4321, 4000, 99, False, id="in-another-group"),
        pytest.param(4321, 4321, 4321, False, id="our-group"),
        pytest.param(4321, None, 99, False, id="gone"),
        *(
            pytest.param(pid, pid, 99, False, id=f"{type(pid).__name__}-{pid}")
            for pid in (1, 0, -1, -4321, True, None, "4321", 4321.0)
        ),
    ],
)
def test_only_the_group_of_the_process_gets_a_signal(
    pid: object,
    its_group: object,
    our_group: int,
    to_group: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def getpgid(_pid: object) -> object:
        if its_group is None:
            raise ProcessLookupError
        return its_group

    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "getpgid", getpgid)
    monkeypatch.setattr(os, "getpgrp", lambda: our_group)
    monkeypatch.setattr(os, "killpg", lambda *signalled: sent.append(signalled))
    child = _Child(pid)

    child_process.send_signal(child, child_process.group_of(child), signal.SIGINT)

    assert sent == ([(4321, signal.SIGINT)] if to_group else [])
    assert child.sent == ([] if to_group else [signal.SIGINT])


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


def test_ctrl_c_is_raised_after_the_block(capsys: pytest.CaptureFixture[str]) -> None:
    steps = []
    with pytest.raises(KeyboardInterrupt), child_process.ctrl_c_waits("exiftool", 35):
        _press()
        _press()
        steps.append("went on")
    assert steps == ["went on"]
    assert capsys.readouterr().err == "\nWaiting for exiftool to finish, up to 35 s.\n"
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_the_handler_of_the_program_gets_every_press() -> None:
    presses = []
    previous = signal.signal(signal.SIGINT, lambda number, _frame: presses.append(number))
    try:
        with child_process.ctrl_c_waits("exiftool", 35):
            _press()
            _press()
            assert presses == []
        assert presses == [signal.SIGINT, signal.SIGINT]
    finally:
        signal.signal(signal.SIGINT, previous)


def test_off_the_main_thread_nothing_changes() -> None:
    seen = []

    def work() -> None:
        with child_process.ctrl_c_waits("exiftool", 35):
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
