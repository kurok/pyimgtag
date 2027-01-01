"""Give every test process its own home directory.

pyimgtag keeps its database, thumbnails and models in ``~/.cache/pyimgtag``, and
it computes some of these paths when it is imported. ``tests/conftest.py``
therefore calls :func:`isolate_home` before any test module is loaded, in the
main process and again in every xdist worker. Child processes inherit the
variables.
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
