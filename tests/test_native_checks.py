"""The checks in scripts/native must never run on a Mac that somebody uses.

They change an Apple Photos library. These tests only look at the guard: they
start no scenario and no program.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

NATIVE = Path(__file__).resolve().parents[1] / "scripts" / "native"


@pytest.fixture
def guest(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("native_guest", NATIVE / "guest.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))  # guest.py adds the checkout
    monkeypatch.setitem(sys.modules, "native_guest", module)
    spec.loader.exec_module(module)

    def no_program(*args: object, **_options: object) -> None:
        raise AssertionError(f"started {args}")

    monkeypatch.setattr(subprocess, "run", no_program)
    return module


@pytest.mark.parametrize(
    ("platform", "model"), [("darwin", "Mac17,6"), ("darwin", ""), ("linux", "VirtualMac2,1")]
)
def test_nothing_is_started_outside_a_virtual_mac(
    guest: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, model: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(guest, "_sysctl", lambda _name: model)
    for start in (
        guest.require_guest,
        lambda: guest.osascript("return 1"),
        guest.photos_items,
        lambda: guest.cli(["status"], tmp_path),
    ):
        with pytest.raises(SystemExit) as stopped:
            start()
        assert stopped.value.code == 2


def test_a_virtual_mac_is_accepted(guest: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(guest, "_sysctl", lambda _name: "VirtualMac2,1")
    guest.require_guest()


def test_a_photo_of_somebody_else_stops_the_checks(
    guest: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = guest.Item("1", "native-1.jpg", (), "", "")
    monkeypatch.setattr(guest, "photos_items", lambda: {ours.name: ours})
    guest.require_disposable_library()
    other = guest.Item("2", "IMG_0001.jpg", (), "", "")
    monkeypatch.setattr(guest, "photos_items", lambda: {ours.name: ours, other.name: other})
    with pytest.raises(SystemExit, match="1 photo"):
        guest.require_disposable_library()
