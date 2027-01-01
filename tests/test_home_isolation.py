"""The suite must leave the developer's ``~/.cache/pyimgtag`` alone.

``tests/conftest.py`` moves the home directory before pyimgtag is imported. The
first test proves it from outside: a nested pytest gets a marked home and runs
tests that used to read or write the real cache.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
import urllib.request
from pathlib import Path

import pytest

from tests import home_isolation
from tests.e2e_support import child_env

ROOT = Path(__file__).resolve().parent.parent

#: One test per way into the cache: a model directory and a download, the
#: thumbnail directory (both computed at import time) and the default database.
LEAKY = (
    "tests/test_face_detection.py::TestCheckFaceRecognition",
    "tests/test_webapp_bootstrap.py",
    "tests/test_routes_review.py",
    "tests/test_home_isolation.py::test_home_is_a_temporary_directory",
)


def _snapshot(home: Path) -> dict[str, tuple[int, bytes | None]]:
    """Return modification time and content of everything below *home*."""
    return {
        str(path.relative_to(home)): (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in (home, *home.rglob("*"))
    }


@pytest.mark.parametrize("workers", ["-n0", "-n2"])
def test_a_marked_home_is_untouched_by_the_suite(tmp_path: Path, workers: str) -> None:
    home = tmp_path / "home"
    cache = home / ".cache/pyimgtag"
    for name in ("thumbs", "face_models", "search_models"):
        (cache / name).mkdir(parents=True)
    # Opening this as a database fails, so a test that only reads it is caught too.
    (cache / "progress.db").write_bytes(b"sentinel, not a database")
    for path in (home, *home.rglob("*")):
        os.utime(path, ns=(10**18, 10**18))
    before = _snapshot(home)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    env.pop("PYIMGTAG_TEST_HOMES", None)
    env.pop("PYIMGTAG_WORKFLOW_REPORT", None)
    env.update(HOME=str(home), USERPROFILE=str(home))

    result = subprocess.run(  # nosec B603
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", workers, *LEAKY],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )

    assert _snapshot(home) == before
    assert result.returncode == 0, result.stdout + result.stderr


def test_home_is_a_temporary_directory() -> None:
    from pyimgtag import _face_model_cache
    from pyimgtag.search import model_cache

    home = Path.home()
    assert home.name.startswith("home-")
    assert home.parent == Path(os.environ["PYIMGTAG_TEST_HOMES"])
    assert Path(os.environ["HOME"]) == Path(os.environ["USERPROFILE"]) == home
    for directory in (_face_model_cache._DEFAULT_CACHE_DIR, model_cache._DEFAULT_CACHE_DIR):
        assert directory.is_relative_to(home)
    child = subprocess.run(  # nosec B603
        [sys.executable, "-c", "import pathlib; print(pathlib.Path.home())"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert child.stdout.strip() == str(home)


def test_the_browser_suite_still_finds_its_browsers() -> None:
    """Playwright looks below the home directory, so its real location is kept."""
    browsers = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    assert not Path(browsers).is_relative_to(Path.home())


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("darwin", "Library/Caches/ms-playwright"),
        ("linux", ".cache/ms-playwright"),
        ("win32", "AppData/Local/ms-playwright"),
    ],
)
def test_the_browser_directory_per_platform(monkeypatch, platform: str, expected: str) -> None:
    monkeypatch.setattr("sys.platform", platform)
    for name in ("XDG_CACHE_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    assert home_isolation._playwright_browsers() == Path.home() / expected


DOWNLOADS = [
    "from pyimgtag._face_model_cache import ensure_models_cached as get",
    "from pyimgtag.search.model_cache import ensure_models as get",
]


@pytest.mark.parametrize("load", DOWNLOADS, ids=["face", "search"])
@pytest.mark.filterwarnings("ignore:pyimgtag. downloading")
def test_a_model_download_is_refused_in_process(tmp_path: Path, load: str) -> None:
    with pytest.raises(OSError, match="tests must not download"):
        urllib.request.urlretrieve("https://example.invalid/model", tmp_path / "x")
    names: dict = {}
    exec(load, names)  # noqa: S102  # nosec B102 — one of the two lines above
    with pytest.raises((OSError, RuntimeError), match="tests must not download"):
        names["get"](tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("load", DOWNLOADS, ids=["face", "search"])
def test_a_model_download_is_refused_in_a_child(tmp_path: Path, load: str) -> None:
    target = tmp_path / "models"
    result = subprocess.run(  # nosec B603
        [
            sys.executable,
            "-c",
            f"{load}\nimport pathlib, sys; get(pathlib.Path(sys.argv[1]))",
            target,
        ],
        env=child_env(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert "refused" in result.stderr.lower(), result.stderr
    assert list(target.iterdir()) == []


def test_the_temporary_home_is_a_full_path(tmp_path: Path) -> None:
    """Windows hands out short names such as RUNNER~1, which look like a ``~`` path."""
    (tmp_path / "real").mkdir()
    short = tmp_path / "RUNNER~1"
    try:
        short.symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot create symbolic links")
    env = {**os.environ, "TMPDIR": str(short), "TEMP": str(short), "TMP": str(short)}
    env.pop("PYIMGTAG_TEST_HOMES")
    env["PYIMGTAG_DB"] = str(tmp_path / "developer.db")
    code = (
        "import os; from tests.home_isolation import isolate_home; isolate_home();"
        "print(os.environ['HOME']); print(os.environ.get('PYIMGTAG_DB'))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    home, database = proc.stdout.splitlines()
    assert Path(home).is_relative_to((tmp_path / "real").resolve())
    assert database == "None"


#: Run in a grandchild: open a page, but only once it is sure that nothing real
#: would start.
_OPEN_A_PAGE = """
import sys, webbrowser
from pathlib import Path

chosen = webbrowser.get()
if not (
    type(chosen) is webbrowser.GenericBrowser
    and Path(chosen.name) == Path(sys.executable)
    and chosen.args[-3:] == ["-c", "pass", "%s"]
):
    sys.exit(f"a real browser would open: {type(chosen).__name__}")
# The command on its own first: had it failed, open() would try a real browser.
if not chosen.open("http://127.0.0.1:9/"):
    sys.exit("the stand-in command does not run")
print(webbrowser.open("http://127.0.0.1:9/"))
"""


def test_a_child_process_that_opens_a_page_starts_no_browser() -> None:
    # Without the developer's own BROWSER: the isolation alone has to do it.
    env = {key: value for key, value in os.environ.items() if key != "BROWSER"}
    code = (
        "import subprocess, sys; from tests.home_isolation import isolate_home; isolate_home();"
        "sys.exit(subprocess.run([sys.executable, '-c', sys.argv[1]]).returncode)"
    )
    proc = subprocess.run(  # nosec B603 — fixed interpreter and code
        [sys.executable, "-c", code, _OPEN_A_PAGE],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "True"
