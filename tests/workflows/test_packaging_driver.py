"""``scripts/workflows/reliability.py`` removes only what it made itself.

Docker and uv are stood in for: nothing is built or started here.
"""

from __future__ import annotations

import importlib.util
import subprocess  # nosec B404 — only the stand-in's result type
import sys
from pathlib import Path

import pytest

# The driver runs on a Mac or Linux computer with Docker.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the driver needs a POSIX host")

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "workflows" / "reliability.py"


@pytest.fixture
def driver(monkeypatch):
    spec = importlib.util.spec_from_file_location("reliability_driver", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.commands = []
    monkeypatch.setattr(module, "sh", lambda *command, **_kwargs: module.commands.append(command))
    return module


@pytest.mark.parametrize("name", ["dist", "wheelhouse"])
def test_build_leaves_a_folder_it_did_not_make(driver, tmp_path, name):
    theirs = tmp_path / "pkg" / name / "thesis.txt"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("keep")

    with pytest.raises(SystemExit, match="not made by this script"):
        driver.Lab(tmp_path, "t").build(keep_wheels=False)

    assert theirs.read_text() == "keep"


def test_build_replaces_the_folders_it_made(driver, tmp_path):
    lab = driver.Lab(tmp_path, "t")
    lab.build(keep_wheels=False)
    stale = [lab.dist / "old.whl", lab.wheelhouse / "old.whl"]
    for path in stale:
        path.write_text("")

    lab.build(keep_wheels=False)

    assert not any(path.exists() for path in stale)


def _run(driver, monkeypatch, tmp_path, volume_exists: bool) -> list[list[str]]:
    """Run the limits step with a Docker that has, or lacks, the volume."""
    docker: list[list[str]] = []

    def run(command, **_kwargs):
        docker.append(list(command))
        missing = command[1:3] == ["volume", "inspect"] and not volume_exists
        return subprocess.CompletedProcess(command, int(missing))

    monkeypatch.setattr(driver.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", ["reliability.py", "--lab", str(tmp_path), "limits"])
    assert driver.main() == 0
    return docker


def test_limits_refuses_a_volume_that_is_there_already(driver, monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="exists already"):
        _run(driver, monkeypatch, tmp_path, volume_exists=True)

    assert not any(command[:3] == ["docker", "volume", "rm"] for command in driver.commands)
    assert driver.commands == []


def test_limits_removes_the_volume_it_made(driver, monkeypatch, tmp_path):
    docker = _run(driver, monkeypatch, tmp_path, volume_exists=False)

    assert ("docker", "volume", "create", "pyimgtag-reliability-libraries") in driver.commands
    assert ["docker", "volume", "rm", "pyimgtag-reliability-libraries"] in docker
    assert (tmp_path / "results").stat().st_mode & 0o002 == 0
