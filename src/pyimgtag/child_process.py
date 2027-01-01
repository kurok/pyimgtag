"""Keeps Ctrl-C away from the programs that pyimgtag starts.

A terminal sends Ctrl-C to its whole foreground group, so also to exiftool or
osascript in the middle of a write. Python does not wait either: on a
``KeyboardInterrupt`` ``subprocess`` kills the program after a quarter of a
second. Both leave a write half done.
"""

from __future__ import annotations

import signal
import subprocess  # nosec B404 — only for a constant
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType
from typing import Any


def own_group() -> dict[str, Any]:
    """Return the ``subprocess`` options that start a program in its own process group.

    Such a program must not read from the terminal, so give it another stdin.
    """
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"process_group": 0}


@contextmanager
def ctrl_c_waits() -> Iterator[None]:
    """Hand every Ctrl-C to its usual handler only when the block has ended.

    For a write with a time limit. Does nothing off the main thread, which never
    gets a Ctrl-C.
    """
    previous = signal.getsignal(signal.SIGINT)
    if threading.current_thread() is not threading.main_thread() or not callable(previous):
        yield
        return
    pressed: list[tuple[int, FrameType | None]] = []
    signal.signal(signal.SIGINT, lambda number, frame: pressed.append((number, frame)))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        for press in pressed:
            previous(*press)
