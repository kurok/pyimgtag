"""What is in the package, and what a command says without its extra.

The modules of every optional extra are blocked in the child process, which
stands in for a plain ``pip install pyimgtag``. The real installs, each extra
from cached wheels without network, are ``scripts/workflows/reliability.py
packages``.
"""

from __future__ import annotations

import subprocess  # nosec B404 — the tests run the package's own entry points
import sys
import tomllib
from pathlib import Path

import pytest
from PIL import Image

from tests.e2e_support import child_env

_ROOT = Path(__file__).resolve().parent.parent.parent
_PACKAGE = _ROOT / "src" / "pyimgtag"

#: Import names that only an extra installs. anyio and mcp_types come with [mcp].
_EXTRA_MODULES = (
    "fastapi uvicorn jinja2 pydantic mcp mcp_types anyio onnxruntime tokenizers yaml"
    " face_recognition face_recognition_models sklearn send2trash rawpy pillow_heif"
    " photoscript osxphotos Quartz Vision"
).split()
_WITHOUT_EXTRAS = f"""
import runpy, sys

sys.modules.update(dict.fromkeys({_EXTRA_MODULES}, None))
module, sys.argv = sys.argv[1], sys.argv[1:]
runpy.run_module(module, run_name="__main__", alter_sys=True)
"""


def _minimal(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    module = "pyimgtag.webapp" if args == ("webapp",) else "pyimgtag"
    arguments = [] if args == ("webapp",) else list(args)
    return subprocess.run(  # nosec B603 — this interpreter and a fixed script
        [sys.executable, "-c", _WITHOUT_EXTRAS, module, *arguments],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=child_env(tmp_path, {"PYIMGTAG_DB": str(tmp_path / "progress.db")}),
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("args", "extra"),
    [
        (("review", "--no-browser"), "review"),
        (("faces", "ui", "--no-browser"), "review"),
        (("webapp",), "review"),
        (("mcp",), "mcp"),
        (("index", "--input-dir", "."), "search"),
        (("faces", "scan", "--input-dir", "."), "face"),
    ],
    ids=["review", "faces-ui", "webapp", "mcp", "index", "faces-scan"],
)
def test_a_command_without_its_extra_names_the_extra(tmp_path, args, extra):
    Image.new("RGB", (32, 24), "red").save(tmp_path / "a.jpg")

    result = _minimal(tmp_path, *args)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert f"[{extra}]" in output
    assert "Traceback" not in output


def test_every_file_of_the_package_that_is_not_code_goes_into_the_wheel():
    """A template or asset outside these patterns works from a checkout only."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text("utf-8"))
    packaged: set[Path] = set()
    for package, patterns in project["tool"]["setuptools"]["package-data"].items():
        folder = _ROOT / "src" / Path(*package.split("."))
        for pattern in patterns:
            packaged.update(folder.glob(pattern))
    data = {
        path
        for path in _PACKAGE.rglob("*")
        if path.is_file()
        and path.suffix not in (".py", ".pyc")
        and "__pycache__" not in path.parts
        and not path.name.startswith(".")
    }
    assert data
    assert data - packaged == set()
