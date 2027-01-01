"""Keep the tests away from the Apple Photos library of the Mac they run on.

pyimgtag talks to Photos by starting ``osascript`` with a list of arguments, or
through the optional ``photoscript`` package. A test that forgets to replace
such a call would start the developer's Photos app, and read or change their own
library. Here ``osascript`` fails as it does on Linux, where it does not exist,
and ``photoscript`` looks as if it were not installed.
"""

from __future__ import annotations

import errno
import os
import sys


def _refuse_osascript(event: str, args: tuple[object, ...]) -> None:
    if event != "subprocess.Popen":
        return
    command = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
    programs = [part for part in (args[0], *command[:1]) if isinstance(part, (str, bytes))]
    if any(os.path.basename(os.fsdecode(part)) == "osascript" for part in programs):
        raise FileNotFoundError(errno.ENOENT, "the tests may not run this command", "osascript")


def refuse_apple_photos() -> None:
    """Refuse both ways to Photos in this process. An audit hook cannot be removed again."""
    sys.addaudithook(_refuse_osascript)
    sys.modules["photoscript"] = None  # type: ignore[assignment]
    os.environ.pop("PYIMGTAG_USE_PHOTOSCRIPT", None)
