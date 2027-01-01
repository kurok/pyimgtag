"""Keeps Ctrl-C away from the programs that pyimgtag starts.

A terminal sends Ctrl-C to its whole foreground group, so also to exiftool or
osascript in the middle of a write. Python does not wait either: on a
``KeyboardInterrupt`` ``subprocess`` kills the program after a quarter of a
second. Both leave a write half done.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess  # nosec B404 — only for a constant
import sys
import threading
from collections.abc import Iterator
from types import FrameType
from typing import Any


def own_group() -> dict[str, Any]:
    """Return the ``subprocess`` options that start a program in its own process group.

    Such a program must not read from the terminal, so give it another stdin.
    """
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"process_group": 0}


def group_of(process: subprocess.Popen[Any]) -> int | None:
    """Return the group that :func:`own_group` made for *process*, or None if in doubt.

    A wrong number given to ``killpg`` reaches this program, or every program of
    the user. So the group must have the number of the process, which is a real
    one, and must not be ours. Ask before *process* is waited for: until then
    nobody else can get its number.
    """
    pid = process.pid
    if sys.platform == "win32" or type(pid) is not int or pid <= 1:
        return None
    try:
        return pid if os.getpgid(pid) == pid and pid != os.getpgrp() else None
    except OSError:
        return None


def send_signal(process: subprocess.Popen[Any], group: int | None, number: int) -> None:
    """Send *number* to *group*, the answer of :func:`group_of`, or to *process* alone."""
    with contextlib.suppress(OSError, ValueError):
        if sys.platform == "win32" or group is None:
            process.send_signal(number)
        else:
            os.killpg(group, number)


@contextlib.contextmanager
def ctrl_c_waits(program: str, seconds: float) -> Iterator[None]:
    """Hand every Ctrl-C to its usual handler only when the block has ended.

    For a write with a time limit. The first Ctrl-C says that *program* may take
    up to *seconds* more. Does nothing off the main thread, which never gets a
    Ctrl-C.
    """
    previous = signal.getsignal(signal.SIGINT)
    if threading.current_thread() is not threading.main_thread() or not callable(previous):
        yield
        return
    pressed: list[tuple[int, FrameType | None]] = []

    def hold(number: int, frame: FrameType | None) -> None:
        if not pressed:
            with contextlib.suppress(OSError, ValueError, RuntimeError):
                print(
                    f"\nWaiting for {program} to finish, up to {seconds:g} s.",
                    file=sys.stderr,
                    flush=True,
                )
        pressed.append((number, frame))

    signal.signal(signal.SIGINT, hold)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        for press in pressed:
            previous(*press)
