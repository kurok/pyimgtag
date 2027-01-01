"""Press Ctrl-C the way a terminal does.

A terminal sends the signal to every process of its foreground group, so also to
the programs that pyimgtag has started. ``os.kill`` on one process does not show
what happens to those.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 — runs the interpreter of the tests
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

#: Makes the new terminal the controlling one, then becomes the real program.
_ATTACH = (
    "import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); "
    "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])"
)


def python_in_terminal(
    *args: str, env: Mapping[str, str], begun: Path, presses: int = 0, limit: float = 90
) -> tuple[int, str]:
    """Run ``python *args`` in a terminal of its own; return exit code and output.

    Ctrl-C is pressed *presses* times after the file *begun* appeared.
    """
    import pty  # not on Windows

    terminal, inside = pty.openpty()
    process = subprocess.Popen(  # nosec B603
        [sys.executable, "-c", _ATTACH, *args],
        stdin=inside,
        stdout=inside,
        stderr=inside,
        env=dict(env),
        start_new_session=True,
    )
    os.close(inside)
    timer = threading.Timer(limit, process.kill)
    timer.start()
    output = b""
    try:
        while presses and not begun.exists() and process.poll() is None:
            time.sleep(0.01)
        for _ in range(presses):
            os.write(terminal, b"\x03")
            time.sleep(0.2)
        while True:
            try:
                part = os.read(terminal, 4096)
            except OSError:  # Linux says it like this when the other side is closed
                break
            if not part:
                break
            output += part
        return process.wait(), output.decode("utf-8", "replace")
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        os.close(terminal)
