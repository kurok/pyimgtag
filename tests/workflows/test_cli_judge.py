"""CLI-31: ``judge`` on photos and a clip, and ratings that must survive a bad model."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 — types and a fixed tool
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.workflows.library_seed import (
    Album,
    FakeModel,
    hashes,
    images,
    rows,
    save_photo,
    serve,
)


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        served.scores = {1: 4, 2: 9, 3: 7}
        yield served


@pytest.fixture
def album(tmp_path: Path) -> Album:
    made = Album(tmp_path)
    for number in (1, 2, 3):
        save_photo(made.photos / f"{number}.jpg", number)
    return made


def judge(
    album: Album, model: FakeModel, *args: str, expect: int = 0
) -> subprocess.CompletedProcess[str]:
    source = ("--input-dir", str(album.photos), "--ollama-url", model.url, "--no-web")
    result = album.cli("judge", *source, *args)
    assert result.returncode == expect, result.stderr
    return result


def stored(album: Album) -> dict[str, tuple[int, str]]:
    """File name -> what the database holds for it."""
    found = rows(album.db, "SELECT file_path, score, reason FROM judge_scores")
    return {Path(row["file_path"]).name: (row["score"], row["reason"]) for row in found}


@pytest.mark.workflow("CLI-31", case="success", kind="simulated")
def test_scores_are_ranked_stored_and_exported(album: Album, model: FakeModel) -> None:
    before = hashes(album.photos)
    found = {}
    for name, options in {"serial": [], "parallel": ["-j", "3"]}.items():
        album.db, out = album.home / f"{name}.db", album.home / f"{name}.json"
        result = judge(album, model, "--output-json", str(out), *options)
        found[name] = json.loads(out.read_text(encoding="utf-8"))
        assert [(item["file_name"], item["score"]) for item in found[name]] == [
            ("2.jpg", 9),
            ("3.jpg", 7),
            ("1.jpg", 4),
        ]
        assert stored(album) == {
            f"{n}.jpg": (score, f"reason {n}") for n, score in model.scores.items()
        }
        assert "Judged 3 photo(s)" in result.stderr
    assert found["serial"] == found["parallel"]
    assert model.judged == {1: 2, 2: 2, 3: 2}

    # A threshold hides photos and still stores their scores.
    album.db, out = album.home / "best.db", album.home / "best.json"
    judge(album, model, "--min-score", "7", "--sort-by", "name", "--output-json", str(out))
    names = [item["file_name"] for item in json.loads(out.read_text(encoding="utf-8"))]
    assert names == ["2.jpg", "3.jpg"]
    assert len(stored(album)) == 3
    assert hashes(album.photos) == before


@pytest.mark.workflow("CLI-31", case="success", kind="simulated")
def test_skip_judged_asks_only_for_new_photos(album: Album, model: FakeModel) -> None:
    judge(album, model)
    save_photo(album.photos / "4.jpg", 4)
    result = judge(album, model, "--skip-judged")
    assert model.judged == {1: 1, 2: 1, 3: 1, 4: 1}
    assert "Skipped (judged): 3" in result.stderr
    assert sorted(stored(album)) == ["1.jpg", "2.jpg", "3.jpg", "4.jpg"]


@pytest.mark.workflow("CLI-31", case="success", kind="simulated")
@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="needs ffmpeg and ffprobe",
)
def test_a_clip_is_scored_by_one_frame(album: Album, model: FakeModel) -> None:
    frame = save_photo(album.home / "frame.png", 5)
    subprocess.run(  # nosec B603 B607 — fixed tool, test file
        ["ffmpeg", "-v", "error", "-loop", "1", "-i", str(frame), "-t", "2", "-r", "5"]
        + ["-pix_fmt", "yuv420p", str(album.photos / "clip.mp4")],
        check=True,
        stdin=subprocess.DEVNULL,
    )
    (album.photos / "broken.mp4").write_bytes(b"not a clip")
    model.scores[5] = 8
    result = judge(album, model, "--include-video")
    assert model.judged == {1: 1, 2: 1, 3: 1, 5: 1}
    assert stored(album)["clip.mp4"] == (8, "reason 5")
    assert "broken.mp4: judge failed (clip could not be decoded)" in result.stderr
    assert "broken.mp4" not in stored(album)


@pytest.mark.workflow("CLI-31", case="safety", kind="simulated")
def test_a_failing_model_does_not_touch_a_rating(album: Album, model: FakeModel) -> None:
    judge(album, model)
    before = rows(album.db, "SELECT * FROM judge_scores ORDER BY file_path")

    model.scores = {1: "nine", 2: None, 3: True}
    unusable = judge(album, model, expect=3)
    assert unusable.stderr.count("judge failed") == 3
    assert rows(album.db, "SELECT * FROM judge_scores ORDER BY file_path") == before

    model.scores, model.broken = {}, {1, 2, 3}
    judge(album, model, expect=3)
    assert rows(album.db, "SELECT * FROM judge_scores ORDER BY file_path") == before

    # One bad answer does not stop the others.
    model.scores, model.broken = {1: "nine", 2: 6, 3: 6}, set()
    judge(album, model)
    assert stored(album) == {
        "1.jpg": (4, "reason 1"),
        "2.jpg": (6, "reason 2"),
        "3.jpg": (6, "reason 3"),
    }


@pytest.mark.workflow("CLI-31", case="safety", kind="simulated")
def test_an_invalid_score_does_not_replace_a_rating(album: Album, model: FakeModel) -> None:
    judge(album, model)
    before = rows(album.db, "SELECT * FROM judge_scores ORDER BY file_path")
    for scores in ({1: 0, 2: 11, 3: -5}, {1: 1000, 2: 0.2, 3: "12"}):
        model.scores = dict(scores)
        refused = judge(album, model, expect=3)
        assert refused.stderr.count("judge failed") == 3
        assert rows(album.db, "SELECT * FROM judge_scores ORDER BY file_path") == before


@pytest.mark.workflow("CLI-31", case="safety", kind="real")
def test_judge_without_a_server_or_an_output_folder_does_nothing(
    album: Album, model: FakeModel
) -> None:
    refused = judge(album, model, "--output-json", str(album.home / "no" / "x.json"), expect=1)
    assert "Error: cannot write" in refused.stderr
    assert not model.judged
    judge(album, model)
    before = stored(album)
    model.url = "http://127.0.0.1:9"
    refused = judge(album, model, expect=1)
    assert "ollama serve" in refused.stderr
    assert stored(album) == before
    assert images(album.db) == {}
