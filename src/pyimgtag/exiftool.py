"""One way to invoke exiftool, for every module that needs to.

Arguments do not go on the command line. On Windows the C runtime converts
the command line to the active code page before exiftool's Perl runtime reads
argv, and every character that code page cannot represent becomes a literal
``?``. That destroyed metadata values (#366) and it destroys file paths the
same way -- a photo under ``~/Fotos/\u00d3bidos`` becomes a file that does not
exist, and the caller sees a non-zero exit it has no way to attribute.

An argument file is read as UTF-8 while ``-charset UTF8`` is in force, so both
arrive intact. Arriving intact is not sufficient for a path: ``-charset
filename=utf8`` is a separate setting deciding how exiftool *opens* what it
was handed, and without it a correctly received path is still resolved through
the Windows ANSI API and still not found. Both are set here, because either
alone leaves half the problem.
"""

from __future__ import annotations

import contextlib
import shutil
import signal
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path

from pyimgtag import child_process

#: Seconds that exiftool gets to clean up after its time limit.
_STOP_SECONDS = 5


def is_available() -> bool:
    """True when exiftool is on PATH."""
    return shutil.which("exiftool") is not None


class TimedOut(subprocess.TimeoutExpired):
    """exiftool was stopped at its time limit.

    Attributes:
        cleaned_up: It ended when it was asked to, and removed its files.
        unfinished: What to do with the files it may have left, else empty.
    """

    cleaned_up = False
    unfinished = ""


def _execute(command: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    # Without "with": that waits for the end of the program, however long it takes.
    process = subprocess.Popen(  # noqa: S603  # nosec B603
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **child_process.own_group(),
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stopped = TimedOut(command, timeout)
        stopped.cleaned_up = _stop(process)
        raise stopped from None
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _stop(process: subprocess.Popen[bytes]) -> bool:
    """End *process* and, where it only launches the real exiftool, that one too.

    Ctrl-C is the one signal on which exiftool removes its files. On Windows
    Ctrl-Break takes its place: that can be sent to one group, launcher and all.
    A program that hangs in the file system may outlive even a kill, so the wait
    for it ends too.

    Returns:
        True when it ended by itself and has removed its files.
    """
    group = child_process.group_of(process)
    if sys.platform == "win32":
        child_process.send_signal(process, group, signal.CTRL_BREAK_EVENT)
    else:
        child_process.send_signal(process, group, signal.SIGINT)
    if _has_ended(process):
        return sys.platform != "win32"  # Ctrl-Break ends exiftool on the spot
    if sys.platform == "win32":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(  # noqa: S603  # nosec B603 B607
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],  # noqa: S607
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=_STOP_SECONDS,
            )
        process.kill()
    else:
        child_process.send_signal(process, group, signal.SIGKILL)
    if not _has_ended(process) and sys.platform != "win32":
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
    return False


def _has_ended(process: subprocess.Popen[bytes]) -> bool:
    """Wait a moment until nobody has the output of *process* open any more."""
    try:
        process.communicate(timeout=_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return True


def _unfinished(args: list[str], new_file: Path | None) -> str:
    """Say what to do with the files that a killed exiftool may have left.

    They are never deleted here. Another exiftool may be writing one of them, or
    this one may still run. And when it cannot rename its temporary file,
    exiftool deletes the photo first: then that file is the photo.
    """
    if new_file is not None:
        return f"{new_file} may be incomplete: delete it when no exiftool is running"
    return ". ".join(
        f"It may have left {arg}_exiftool_tmp: when no exiftool is running, delete that file, "
        f"or, if {Path(arg).name} is missing, give it that name"
        for arg in args[1:]
        if not arg.startswith("-")
    )


def run(args: list[str], *, timeout: int = 30, text: bool = True) -> subprocess.CompletedProcess:
    """Invoke exiftool with *args*, handing the arguments over in a UTF-8 file.

    ``args[0]`` is the executable; everything after it is what exiftool would
    otherwise have been given on the command line.

    Values do not go on the command line any more. On Windows the C runtime
    converts the command line to the active code page before Perl reads argv,
    and every character that code page cannot represent becomes a literal
    ``?`` -- in the written file, unrecoverably. A geocoded ``\u00d3bidos``
    was stored as ``?bidos``. An argument file is read as UTF-8 while
    ``-charset UTF8`` is in force, so the bytes arrive intact on every
    platform, and file paths travel the same way for the same reason.

    One argument per line is literal in an argument file, so a value containing
    a newline -- a model-written description, typically -- would be read as a
    second argument and then as a filename, leaving the tag truncated while
    exiftool still reports files updated. Those values are spilled to their own
    file and passed as ``-TAG<=FILE``, which exiftool reads whole.

    stdout and stderr come back decoded as UTF-8 rather than by locale, for the
    same reason the input is written as UTF-8 -- unless *text* is False, which
    returns them as bytes. ``exiftool -b`` writes binary on stdout (an embedded
    JPEG thumbnail, say), and decoding that as text corrupts it silently: the
    call succeeds, the unit tests that mock it still pass, and the thumbnail is
    rubbish.

    Ctrl-C does not reach exiftool and is raised when it has ended, so at the
    latest when *timeout* is over. A write cut short would leave its temporary
    file next to the photo, and exiftool refuses every later write while that
    file exists. For the same reason a program that is too slow is asked to stop
    before it is killed.

    Raises:
        TimedOut: It was stopped after *timeout* seconds.
    """
    with tempfile.TemporaryDirectory(prefix="pyimgtag-exiftool-") as tmpdir:
        tmp = Path(tmpdir)
        lines: list[str] = []

        for index, arg in enumerate(args[1:]):
            if arg.startswith("-"):
                tag, sep, value = arg.partition("=")
                # Plain assignments with embedded newlines or CRs are spilled
                # to a UTF-8 file (-TAG<=FILE). List operators (+= / -=) are
                # never rewritten to <=, so flatten embedded CR/LF in their
                # values so they cannot split lines in args.txt.
                if sep and ("\n" in value or "\r" in value):
                    if not tag.endswith(("+", "-", "<")):
                        value_file = tmp / f"value{index}"
                        value_file.write_text(value, encoding="utf-8", newline="")
                        lines.append(f"{tag}<={value_file}")
                    else:
                        clean = value.replace("\r", " ").replace("\n", " ")
                        lines.append(f"{tag}={clean}")
                else:
                    lines.append(arg)
            else:
                # ExifTool's -@ argfile parser treats lines starting with '#'
                # as comments; prefix relative '#...' paths with './'.
                lines.append(f"./{arg}" if arg.startswith("#") else arg)

        argfile = tmp / "args.txt"
        argfile.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")

        new_file = Path(args[args.index("-o") + 1]) if "-o" in args[:-1] else None
        if new_file is not None and new_file.exists():
            new_file = None
        command = [
            args[0],
            # How to decode the argument file's contents...
            "-charset",
            "UTF8",
            # ...and how to treat the file names inside it. A separate
            # setting with a separate default: on Windows exiftool
            # otherwise takes file names to be in the system code page and
            # opens them through the ANSI API, so a path it received
            # perfectly well still resolves to a file that is not there.
            # UTF8 switches it to the wide-character calls.
            "-charset",
            "filename=utf8",
            "-@",
            str(argfile),
        ]
        longest = timeout + _STOP_SECONDS * (3 if sys.platform == "win32" else 2)
        with child_process.ctrl_c_waits("exiftool", longest):
            try:
                proc = _execute(command, timeout)
            except TimedOut as exc:
                if not exc.cleaned_up:
                    exc.unfinished = _unfinished(args, new_file)
                raise

    if not text:
        return proc

    return subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )
