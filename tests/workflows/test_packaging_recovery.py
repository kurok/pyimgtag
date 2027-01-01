"""A ``watch`` that is stopped, and started again on a folder that changed meanwhile.

The long run, many cycles with the memory watched, is
``scripts/workflows/reliability.py watch``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e_support import run_cli
from tests.workflows.library_seed import Album, FakeModel, images, save_photo, serve


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        yield served


def test_a_restarted_watch_does_each_picture_once(tmp_path: Path, model: FakeModel) -> None:
    album = Album(tmp_path)
    for number in (1, 2, 3):
        save_photo(album.photos / f"{number}.jpg", number)
    # A file is tagged in the second cycle that sees it unchanged.
    command = album.tag_args(model, "--interval", "0.1", "--max-cycles", "3", command="watch")

    first = run_cli(*command, home=album.home)
    assert first.returncode == 0, first.stderr
    assert model.calls == {1: 1, 2: 1, 3: 1}

    save_photo(album.photos / "1.jpg", 1, scale=1.5)
    (album.photos / "2.jpg").unlink()
    save_photo(album.photos / "4.jpg", 4)
    second = run_cli(*command, home=album.home)

    assert second.returncode == 0, second.stderr
    assert model.calls == {1: 2, 2: 1, 3: 1, 4: 1}
    assert {name: row["status"] for name, row in images(album.db).items()} == {
        "1.jpg": "ok",
        "2.jpg": "ok",
        "3.jpg": "ok",
        "4.jpg": "ok",
    }
