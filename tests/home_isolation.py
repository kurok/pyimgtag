"""Give every test process its own home directory, and no web browser.

pyimgtag keeps its database, thumbnails and models in ``~/.cache/pyimgtag``, and
it computes some of these paths when it is imported. ``tests/conftest.py``
therefore calls :func:`isolate_home` before any test module is loaded, in the
main process and again in every xdist worker. Child processes inherit the
variables.

Several commands open the default browser unless told not to. ``BROWSER`` makes
``webbrowser.open`` start a Python that does nothing instead, in the tests and
in every program they start. Playwright does not read it.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

#: Holds the temporary homes. The main process sets it and removes the directory.
_BASE = "PYIMGTAG_TEST_HOMES"


def isolate_home() -> None:
    """Point the home directory at a new, empty one."""
    if "pyimgtag" in sys.modules:
        raise RuntimeError("pyimgtag was imported before the tests moved the home directory")
    # Playwright keeps its browsers below the real home. Tell it where.
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_playwright_browsers()))
    if _BASE not in os.environ:
        # Full path: Windows may offer a short one (RUNNER~1), and "~" has a meaning here.
        os.environ[_BASE] = os.path.realpath(tempfile.mkdtemp(prefix="pyimgtag-tests-"))
        atexit.register(shutil.rmtree, os.environ[_BASE], ignore_errors=True)
    home = tempfile.mkdtemp(prefix="home-", dir=os.environ[_BASE])
    os.environ["HOME"] = os.environ["USERPROFILE"] = home
    os.environ["PYIMGTAG_NO_UPDATE_CHECK"] = "1"
    # A database named in the developer's shell is as off limits as the default one.
    os.environ.pop("PYIMGTAG_DB", None)
    os.environ["BROWSER"] = _no_browser()


def _no_browser() -> str:
    """A ``BROWSER`` value that works on every platform and shows nothing.

    The command has to succeed, or ``webbrowser`` goes on to the next one. It is
    split like a POSIX shell line, hence the forward slashes, and must hold
    neither ``;`` nor ``:`` besides a drive letter, which separate choices.
    """
    return f'"{Path(sys.executable).as_posix()}" -I -S -c pass %s'


def _playwright_browsers() -> Path:
    """Return Playwright's default browser directory for this platform."""
    home = Path.home()
    if sys.platform == "darwin":
        cache = home / "Library/Caches"
    elif sys.platform == "win32":
        cache = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    return cache / "ms-playwright"
