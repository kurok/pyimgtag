"""The suite must not query the developer's own Apple Photos library."""

from __future__ import annotations

import subprocess  # nosec B404
import sys

import pytest


@pytest.mark.parametrize("command", ["/usr/bin/osascript", "osascript"])
def test_osascript_cannot_start(command: str) -> None:
    # The script is harmless, in case the guard is missing: it asks no app.
    with pytest.raises(FileNotFoundError, match="the tests may not run this command"):
        subprocess.run([command, "-e", "return 1"], capture_output=True, check=False)


def test_other_commands_still_start() -> None:
    assert subprocess.run([sys.executable, "-c", "pass"], check=False).returncode == 0
