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


def _execute(command: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    with subprocess.Popen(  # noqa: S603  # nosec B603
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **child_process.own_group(),
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop(process)
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _stop(process: subprocess.Popen[bytes]) -> None:
    """End *process* and, where it only launches the real exiftool, that one too.

    Ctrl-C is the one signal on which exiftool removes its files. On Windows
    Ctrl-Break takes its place: that can be sent to one group, launcher and all.
    """
    if process.pid > 1:
        with contextlib.suppress(OSError, ValueError):
            if sys.platform == "win32":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                process.send_signal(signal.SIGINT)
    try:
        process.communicate(timeout=_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(  # noqa: S603  # nosec B603 B607
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],  # noqa: S607
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=_STOP_SECONDS,
                )
        process.kill()
        process.wait()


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

        made = [Path(f"{arg}_exiftool_tmp") for arg in args[1:] if not arg.startswith("-")]
        if "-o" in args[:-1]:
            made.append(Path(args[args.index("-o") + 1]))  # written in place
        made = [path for path in made if not path.exists()]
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
        with child_process.ctrl_c_waits():
            try:
                proc = _execute(command, timeout)
            except subprocess.TimeoutExpired:
                for path in made:
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)
                raise

    if not text:
        return proc

    return subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )
