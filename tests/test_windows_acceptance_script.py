"""The verdict of the Windows acceptance script (#541), checked on any system."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ux" / "windows_acceptance.py"
_SPEC = importlib.util.spec_from_file_location("windows_acceptance", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)


@pytest.mark.parametrize(
    ("statuses", "windows", "code"),
    [
        (["passed"], True, 0),
        (["passed", "failed"], False, 1),
        (["passed", "skipped"], False, 0),
        (["passed", "skipped"], True, 1),
    ],
)
def test_a_skipped_check_fails_the_run_on_windows(
    statuses: list[str], windows: bool, code: int
) -> None:
    checks = [{"status": status} for status in statuses]
    assert script.exit_code(checks, windows=windows) == code


def test_the_message_of_a_timeout_is_read_after_the_wait() -> None:
    log: list[str] = []
    with pytest.raises(AssertionError, match="written while waiting"):
        script.wait_for(
            lambda: log.append("written while waiting"), lambda: f"log: {log}", seconds=0
        )
