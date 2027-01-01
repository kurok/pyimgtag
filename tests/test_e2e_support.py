"""The helpers of the end-to-end tests themselves."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="install with: pip install 'pyimgtag[review]'")
pytest.importorskip("uvicorn", reason="install with: pip install 'pyimgtag[review]'")

# ruff: noqa: E402
from pyimgtag.progress_db import ProgressDB
from tests import e2e_support


def test_dashboard_is_not_the_one_of_another_test_on_the_same_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two xdist workers can be given the same free port; the second must move on."""
    homes = [tmp_path / name for name in ("theirs", "mine")]
    for home in homes:
        home.mkdir()
        ProgressDB(home / "library.db").close()
    theirs, mine = (home / "library.db" for home in homes)
    free_port = e2e_support.free_port

    with e2e_support.dashboard(theirs, homes[0]) as other:
        ports = [int(other.rsplit(":", 1)[1])]
        monkeypatch.setattr(e2e_support, "free_port", lambda: ports.pop() if ports else free_port())
        with e2e_support.dashboard(mine, homes[1]) as base:
            assert base != other
            assert e2e_support.serves(base, mine)
            assert not e2e_support.serves(base, theirs)
