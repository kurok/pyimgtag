"""Paging of query results: a stable order, ``query --offset`` and the web API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyimgtag.db.image_db import ImageDB
from pyimgtag.main import main
from pyimgtag.models import ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB

# Stored in this order, which is not the order of the paths.
NAMES = ["g.jpg", "c.jpg", "f.jpg", "a.jpg", "e.jpg", "b.jpg", "d.jpg"]
BY_PATH = sorted(NAMES)


def _seed(tmp_path: Path) -> Path:
    """Photos in two groups that are equal in every sort key, and some without one.

    ``a``, ``b``, ``c`` share one time and score, ``d`` and ``e`` share a later
    time and higher score, ``f`` and ``g`` have no capture date and no score.
    """
    path = tmp_path / "paging.db"
    values = {name: ("2024-01-01T00:00:00", 5) for name in ("a.jpg", "b.jpg", "c.jpg")}
    values.update({name: ("2024-02-02T00:00:00", 8) for name in ("d.jpg", "e.jpg")})
    with ProgressDB(path) as db:
        for name in NAMES:
            image = tmp_path / name
            image.write_bytes(b"\x00")
            taken, score = values.get(name, (None, None))
            db.mark_done(image, ImageResult(file_path=str(image), file_name=name, image_date=taken))
            # Processing times are all equal except for f and g.
            processed = taken or "2024-03-03T00:00:00"
            with db._conn:
                db._conn.execute(
                    "UPDATE processed_images SET processed_at = ? WHERE file_path = ?",
                    (processed, str(image)),
                )
            if score is not None:
                db.save_judge_result(
                    JudgeResult(
                        file_path=str(image),
                        file_name=name,
                        scores=JudgeScores(score=score),
                        weighted_score=score,
                    )
                )
    return path


EXPECTED = {
    "path_asc": "abcdefg",
    "path_desc": "gfedcba",
    "newest": "fgdeabc",
    "oldest": "abcdefg",
    "judge_desc": "deabcfg",
    "judge_asc": "abcdefg",
    "shot_desc": "deabcfg",
    "shot_asc": "abcdefg",
}


def test_every_sort_order_is_covered() -> None:
    assert set(EXPECTED) == set(ImageDB._QUERY_SORTS)


@pytest.mark.parametrize("sort", sorted(EXPECTED))
def test_pages_over_equal_values_neither_repeat_nor_drop(tmp_path: Path, sort: str) -> None:
    expected = [f"{letter}.jpg" for letter in EXPECTED[sort]]
    with ProgressDB(_seed(tmp_path)) as db:
        for size in (1, 2, 3):
            seen = [
                row["file_name"]
                for start in range(0, len(NAMES) + size, size)
                for row in db.query_images(sort=sort, limit=size, offset=start)
            ]
            assert seen == expected, f"page size {size}"


def _names(output: str) -> list[str]:
    return [Path(line).name for line in output.splitlines() if line]


def test_query_offset_continues_where_limit_stopped(tmp_path: Path, capsys) -> None:
    db = str(_seed(tmp_path))

    pages = []
    for start in ("0", "3", "6"):
        assert (
            main(["query", "--db", db, "--format", "paths", "--limit", "3", "--offset", start]) == 0
        )
        pages.append(_names(capsys.readouterr().out))

    assert pages == [BY_PATH[:3], BY_PATH[3:6], BY_PATH[6:]]
    assert main(["query", "--db", db, "--format", "paths", "--offset", "5"]) == 0
    assert _names(capsys.readouterr().out) == BY_PATH[5:]


def test_query_offset_past_the_end_is_not_a_failed_match(tmp_path: Path, capsys) -> None:
    db = str(_seed(tmp_path))

    assert main(["query", "--db", db, "--format", "json", "--offset", "7"]) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == []
    assert captured.err == "No images at offset 7: the filters match fewer.\n"


def test_query_offset_with_no_match_still_says_so(tmp_path: Path, capsys) -> None:
    db = str(_seed(tmp_path))

    assert main(["query", "--db", db, "--country", "Atlantis", "--offset", "7"]) == 0

    err = capsys.readouterr().err
    assert "No images matched the given filters." in err
    assert "The library has no country names yet." in err


@pytest.mark.parametrize("value", ["-1", "x"])
def test_query_refuses_a_bad_offset(value: str, capsys) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["query", "--offset", value])

    assert stop.value.code == 2
    assert "argument --offset: expected a whole number of 0 or more" in capsys.readouterr().err


def test_the_api_takes_an_offset_and_still_answers_with_a_list(tmp_path: Path) -> None:
    fastapi = pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.webapp.routes_query import build_query_router

    with ProgressDB(_seed(tmp_path)) as db:
        app = fastapi.FastAPI()
        app.include_router(build_query_router(db))
        with TestClient(app) as client:

            def names(query: str) -> list[str]:
                return [row["file_name"] for row in client.get(f"/api/images?{query}").json()]

            assert names("limit=3") == BY_PATH[:3]
            assert names("limit=3&offset=3") == BY_PATH[3:6]
            assert names("limit=10000&offset=5") == BY_PATH[5:]
            assert names("offset=7") == []
            assert names(f"offset={(1 << 63) - 1}") == []
            for bad in ("-1", str(1 << 63), "x"):
                assert client.get(f"/api/images?offset={bad}").status_code == 422, bad


@pytest.mark.parametrize("sort", sorted(EXPECTED))
def test_a_cursor_finds_its_place_in_every_order(tmp_path: Path, sort: str) -> None:
    """Also when the row it was taken from has left the results or the library."""
    expected = [f"{letter}.jpg" for letter in EXPECTED[sort]]
    path = _seed(tmp_path)
    with ProgressDB(path) as db:
        rows = db.query_images(sort=sort, with_sort_key=True)
        assert [row["file_name"] for row in rows] == expected

        def position(row: dict, **filters: str) -> tuple[int, int]:
            return db.query_position(row["file_path"], row["sort_key"], sort, **filters)

        for index, row in enumerate(rows):
            assert position(row) == (index + 1, len(NAMES)), row["file_name"]

        for index, row in enumerate(rows):
            with db._conn:
                db._conn.execute(
                    "UPDATE processed_images SET cleanup_class = 'review' WHERE file_path != ?",
                    (row["file_path"],),
                )
                db._conn.execute(
                    "UPDATE processed_images SET cleanup_class = 'keep' WHERE file_path = ?",
                    (row["file_path"],),
                )
            assert position(row, cleanup_class="review") == (index, len(NAMES) - 1)

        for row in rows[:3]:
            with db._conn:
                db._conn.execute(
                    "DELETE FROM processed_images WHERE file_path = ?", (row["file_path"],)
                )
            assert position(row) == (0, len(db.query_images()))


@pytest.mark.parametrize("sort", ["newest", "oldest"])
def test_a_cursor_finds_its_place_among_rows_without_a_time(tmp_path: Path, sort: str) -> None:
    """Such rows come last when the newest is first, and first when the oldest is."""
    with ProgressDB(_seed(tmp_path)) as db:
        with db._conn:
            db._conn.execute(
                "UPDATE processed_images SET processed_at = NULL WHERE file_path >= ?",
                (str(tmp_path / "e.jpg"),),
            )
        rows = db.query_images(sort=sort, with_sort_key=True)
        assert [row["sort_key"] for row in rows].count(None) == 3
        for index, row in enumerate(rows):
            found = db.query_position(row["file_path"], row["sort_key"], sort)
            assert found == (index + 1, len(NAMES)), row["file_name"]


def test_rows_carry_no_sort_key_unless_it_is_asked_for(tmp_path: Path) -> None:
    with ProgressDB(_seed(tmp_path)) as db:
        assert "sort_key" not in db.query_images(sort="newest", limit=1)[0]


def test_the_api_says_where_a_cursor_stands(tmp_path: Path) -> None:
    fastapi = pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.webapp.routes_query import build_query_router

    with ProgressDB(_seed(tmp_path)) as db:
        app = fastapi.FastAPI()
        app.include_router(build_query_router(db))
        with TestClient(app) as client:
            for sort in EXPECTED:
                rows = client.get(f"/api/images?sort={sort}").json()
                for index, row in enumerate(rows):
                    params = {"sort": sort, "after_path": row["file_path"]}
                    if row["sort_key"] is not None:
                        params["after_key"] = str(row["sort_key"])
                    answer = client.get("/api/position", params=params)
                    assert answer.json() == {"offset": index + 1, "total": len(NAMES)}, sort

            # The filters are those of /api/images.
            last = str(tmp_path / "g.jpg")
            answer = client.get("/api/position", params={"after_path": last, "day": "2024-02-02"})
            assert answer.json() == {"offset": 2, "total": 2}
            assert client.get("/api/position").status_code == 422
            bad = {"sort": "judge_desc", "after_path": last, "after_key": "high"}
            assert client.get("/api/position", params=bad).status_code == 400
