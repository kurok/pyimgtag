"""Keep the tests away from the Apple Photos library of the Mac they run on.

pyimgtag talks to Photos through ``osascript``. A test that forgets to replace
that call would start the developer's Photos app and query their own library.
Here the call fails as it does on Linux, where ``osascript`` does not exist.
"""

from __future__ import annotations

import errno
import os
import sys


def _refuse_osascript(event: str, args: tuple[object, ...]) -> None:
    if event != "subprocess.Popen":
        return
    command = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
    names = {os.path.basename(str(part)) for part in (args[0], *command[:1])}
    if "osascript" in names:
        raise FileNotFoundError(errno.ENOENT, "the tests may not run this command", "osascript")


def refuse_osascript() -> None:
    """Refuse ``osascript`` in this process. An audit hook cannot be removed again."""
    sys.addaudithook(_refuse_osascript)
