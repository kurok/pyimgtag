"""MCP-01 to MCP-09: the ten read tools of the real stdio server.

``search_photos`` (MCP-10) is in test_mcp_search.py. Every answer is compared
with the real CLI or with the database the server reads.
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")
from PIL import Image  # noqa: E402

from pyimgtag.progress_db import ProgressDB  # noqa: E402
from tests.e2e_support import run_cli  # noqa: E402
from tests.workflows.mcp_support import (  # noqa: E402
    NO_TABS,
    READ_TOOLS,
    ask,
    seed,
    serve,
    snapshot,
)


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return seed(tmp_path_factory.mktemp("mcp-reads"))


def cli_json(library: dict, *args: str) -> Any:
    done = run_cli(
        *args, "--db", str(library["db"]), "--format", "json", home=library["root"], env=NO_TABS
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def summary_of(row: dict) -> dict:
    """The MCP record that a ``query --format json`` row must turn into."""
    return {
        "path": row["file_path"],
        "file_name": row["file_name"],
        "tags": row["tags_list"],
        "scene_summary": row["scene_summary"],
        "scene_category": row["scene_category"],
        "cleanup_class": row["cleanup_class"],
        "city": row["nearest_city"],
        "country": row["nearest_country"],
        "date": row["image_date"],
        "judge_score": row["judge_score"],
    }


def name_of(path: str) -> str:
    return Path(path).stem


#: (MCP arguments, the same filter for ``pyimgtag query``, expected photos)
FILTERS = [
    ({}, [], ["beach", "broken", "castle", "keep", "untagged"]),
    ({"tag": "CAST"}, ["--tag", "CAST"], ["castle", "keep"]),
    ({"city": "Munich"}, ["--city", "Munich"], ["keep"]),
    ({"country": "portugal"}, ["--country", "portugal"], ["beach", "castle"]),
    ({"status": "error"}, ["--status", "error"], ["broken"]),
    ({"cleanup_class": "review"}, ["--cleanup", "review"], ["beach"]),
    (
        {"scene_category": "outdoor_travel"},
        ["--scene-category", "outdoor_travel"],
        ["castle"],
    ),
    ({"has_text": True}, ["--has-text"], ["keep"]),
]


@pytest.mark.workflow("MCP-01", case="success", kind="real")
def test_query_photos_filters_and_pages_like_the_cli(library: dict) -> None:
    calls = [("query_photos", arguments) for arguments, _, _ in FILTERS]
    event = library["event"]
    calls += [("query_photos", {"event_id": event})]
    calls += [("query_photos", {"limit": 2, "offset": offset}) for offset in (0, 2, 4)]
    answers = ask(library["db"], library["root"], *calls)

    for (arguments, flags, expected), got in zip(FILTERS, answers):
        rows = cli_json(library, "query", *flags)
        assert got["photos"] == [summary_of(row) for row in rows], arguments
        assert [name_of(p["path"]) for p in got["photos"]] == expected, arguments
        assert got["count"] == len(expected)
    by_event, *pages = answers[len(FILTERS) :]
    assert by_event["photos"] == [
        summary_of(row) for row in cli_json(library, "query", "--event", str(event))
    ]
    everything = [summary_of(row) for row in cli_json(library, "query")]
    assert [p for page in pages for p in page["photos"]] == everything
    assert [page["count"] for page in pages] == [2, 2, 1]
    assert pages[0]["photos"] == [summary_of(r) for r in cli_json(library, "query", "--limit", "2")]

    # Filters that "query" has no flag for, worked out from its rows.
    judged, unjudged, ranged, backwards, best = ask(
        library["db"],
        library["root"],
        ("query_photos", {"judged": True}),
        ("query_photos", {"judged": False}),
        ("query_photos", {"min_score": 5, "max_score": 9}),
        ("query_photos", {"sort": "path_desc"}),
        ("query_photos", {"sort": "judge_desc", "judged": True}),
    )
    scored = [p for p in everything if p["judge_score"] is not None]
    assert judged["photos"] == scored
    assert [name_of(p["path"]) for p in scored] == ["beach", "castle"]
    assert unjudged["photos"] == [p for p in everything if p["judge_score"] is None]
    assert ranged["photos"] == [p for p in scored if 5 <= p["judge_score"] <= 9]
    assert [name_of(p["path"]) for p in ranged["photos"]] == ["castle"]
    assert backwards["photos"] == everything[::-1]
    assert best["photos"] == sorted(scored, key=lambda p: -p["judge_score"])


@pytest.mark.workflow("MCP-01", case="safety", kind="real")
def test_query_photos_invalid_and_empty_requests(library: dict) -> None:
    before = snapshot(library["db"])
    _, results = serve(
        library["db"],
        library["root"],
        [
            ("query_photos", {"tag": "no-such-tag"}),
            ("query_photos", {"min_score": 9, "max_score": 2}),
            ("query_photos", {"tags_any": []}),
            ("query_photos", {"event_id": 99999}),
            ("query_photos", {"event_id": 10**30}),
            ("query_photos", {"limit": 0}),
            ("query_photos", {"limit": 10**12, "offset": -5}),
            ("query_photos", {"limit": "many"}),
            ("query_photos", {"tag": "' OR 1=1 --"}),
        ],
    )
    refused = results.pop(7)
    assert refused.is_error
    none, reversed_scores, no_tags, unknown, huge, one, wide, injected = [
        json.loads(r.content[0].text) for r in results
    ]
    for empty in (none, reversed_scores, no_tags, injected):
        assert (empty["count"], empty["photos"]) == (0, [])
    assert unknown["error"] == huge["error"] == "no such event"
    assert (one["limit"], one["count"]) == (1, 1)
    assert (wide["limit"], wide["offset"], wide["count"]) == (500, 0, 5)
    assert snapshot(library["db"]) == before


@pytest.mark.workflow("MCP-02", case="success", kind="real")
def test_get_event_matches_events_show_and_pages_members(library: dict) -> None:
    event = library["event"]
    whole, first, last = ask(
        library["db"],
        library["root"],
        ("get_event", {"event_id": event}),
        ("get_event", {"event_id": event, "limit": 2}),
        ("get_event", {"event_id": event, "limit": 2, "offset": 2}),
    )
    shown = cli_json(library, "events", "show", str(event))
    assert whole == shown
    assert sorted(map(name_of, whole["members"])) == ["beach", "castle", "untagged"]
    assert (first["members"], first["truncated"]) == (shown["members"][:2], True)
    assert (last["members"], last["truncated"]) == (shown["members"][2:], False)
    assert first["member_count"] == last["member_count"] == 3


@pytest.mark.workflow("MCP-02", case="safety", kind="real")
def test_get_event_unknown_ids(library: dict) -> None:
    ids = [0, -1, 99999, 2**70]
    answers = ask(library["db"], library["root"], *[("get_event", {"event_id": i}) for i in ids])
    for event_id, got in zip(ids, answers):
        assert got["error"] == "no such event", event_id
        assert "members" not in got


@pytest.mark.workflow("MCP-03", case="success", kind="real")
def test_get_photo_matches_the_stored_row(library: dict) -> None:
    castle, broken = ask(
        library["db"],
        library["root"],
        ("get_photo", {"path": library["paths"]["castle"]}),
        ("get_photo", {"path": library["paths"]["broken"]}),
    )
    with ProgressDB(library["db"]) as db:
        row = db.get_image(library["paths"]["castle"])
    assert row is not None
    assert castle == {
        **summary_of({**row, "tags_list": row["tags"]}),
        "status": "ok",
        "region": None,
        "emotional_tone": None,
        "event_hint": None,
        "significance": None,
        "processed_at": row["processed_at"],
        "error_message": None,
        "judge_verdict": "ok",
        "judge_reason": "castle reason",
    }
    assert (castle["judge_score"], castle["tags"]) == (9, ["castle", "óbidos"])
    assert (broken["status"], broken["error_message"]) == ("error", "unreadable")


@pytest.mark.workflow("MCP-03", case="success", kind="real")
def test_a_path_from_judge_ranking_is_known_to_get_photo(library: dict) -> None:
    """A photo that was judged and never tagged is still in the library."""
    ranking = ask(library["db"], library["root"], ("judge_ranking", {}))[0]
    (judged,) = [p["path"] for p in ranking["photos"] if name_of(p["path"]) == "judged"]
    got = ask(library["db"], library["root"], ("get_photo", {"path": judged}))[0]
    assert "error" not in got, got
    assert (got["path"], got["file_name"]) == (judged, "judged.jpg")
    assert (got["judge_score"], got["judge_reason"]) == (7, "judged reason")
    assert (got["tags"], got["status"]) == ([], None)


@pytest.mark.workflow("MCP-03", case="safety", kind="real")
def test_get_photo_refuses_unknown_paths(library: dict, tmp_path: Path) -> None:
    stranger = tmp_path / "stranger.jpg"
    Image.new("RGB", (8, 8)).save(stranger)
    castle = Path(library["paths"]["castle"])
    unknown = [
        str(stranger),
        str(castle.parent / ".." / "photos" / castle.name),
        "castle.jpg",
        "",
    ]
    for path, got in zip(
        unknown, ask(library["db"], library["root"], *[("get_photo", {"path": p}) for p in unknown])
    ):
        assert got["error"] == "not found", path
        assert "tags" not in got


@pytest.mark.workflow("MCP-04", case="success", kind="real")
def test_get_thumbnail_is_a_jpeg_of_the_requested_size(library: dict) -> None:
    sizes = [128, 300, 1, 9999]
    path = library["paths"]["castle"]
    _, results = serve(
        library["db"],
        library["root"],
        [("get_thumbnail", {"path": path, "size": size}) for size in sizes]
        + [("get_thumbnail", {"path": path})],
    )
    widths = []
    for result in results:
        (content,) = result.content
        assert (content.type, content.mime_type) == ("image", "image/jpeg")
        with Image.open(io.BytesIO(base64.b64decode(content.data))) as image:
            assert image.format == "JPEG"
            # The 640x480 source keeps its shape.
            assert image.height == round(image.width * 3 / 4)
            widths.append(image.width)
    assert widths == [128, 300, 16, 512, 256]


@pytest.mark.workflow("MCP-04", case="safety", kind="real")
def test_get_thumbnail_returns_no_image_for_an_unknown_file(library: dict, tmp_path: Path) -> None:
    stranger = tmp_path / "stranger.jpg"
    Image.new("RGB", (64, 64), "red").save(stranger)
    own = tmp_path / "own"
    own.mkdir()
    local = seed(own)
    gone = local["paths"]["beach"]
    Path(gone).unlink()
    Path(local["paths"]["keep"]).write_bytes(b"not an image")
    _, results = serve(
        local["db"],
        own,
        [
            ("get_thumbnail", {"path": str(stranger)}),
            ("get_thumbnail", {"path": gone}),
            ("get_thumbnail", {"path": local["paths"]["keep"]}),
        ],
    )
    errors = []
    for result in results:
        assert [content.type for content in result.content] == ["text"]
        errors.append(json.loads(result.content[0].text)["error"])
    assert errors == ["not found", "thumbnail unavailable", "thumbnail unavailable"]


@pytest.mark.workflow("MCP-05", case="success", kind="real")
def test_list_tags_matches_tags_list(library: dict) -> None:
    got = ask(library["db"], library["root"], ("list_tags", {}))[0]
    rows = cli_json(library, "tags", "list")
    assert got["tags"] == [{"tag": r["tag"], "count": r["count"]} for r in rows]
    assert got["total"] == len(rows) == 5
    assert got["tags"][0] == {"tag": "castle", "count": 2}


@pytest.mark.workflow("MCP-05", case="safety", kind="real")
def test_list_tags_bounds(library: dict) -> None:
    two, zero, huge = ask(
        library["db"],
        library["root"],
        ("list_tags", {"limit": 2}),
        ("list_tags", {"limit": -3}),
        ("list_tags", {"limit": 10**12}),
    )
    assert (two["total"], len(two["tags"])) == (5, 2)
    assert (zero["total"], len(zero["tags"])) == (5, 1)
    assert len(huge["tags"]) == 5


@pytest.mark.workflow("MCP-06", case="success", kind="real")
def test_list_people_names_and_face_totals(library: dict) -> None:
    got = ask(library["db"], library["root"], ("list_people", {}))[0]
    review = cli_json(library, "faces", "review")
    named = {p["label"]: p["face_count"] for p in review if p["label"]}
    assert named == {"Alice Marques": 2, "Bo Nilsson": 1}
    assert {p["label"]: p["face_count"] for p in got["people"]} == named
    assert [p["label"] for p in got["people"]] == ["Alice Marques", "Bo Nilsson"]
    assert {p["label"]: p["person_id"] for p in got["people"]} == {
        label: library["people"][label] for label in named
    }
    assert got["count"] == 2


@pytest.mark.workflow("MCP-07", case="success", kind="real")
def test_list_events_matches_events_list(library: dict) -> None:
    got = ask(library["db"], library["root"], ("list_events", {}))[0]
    rows = cli_json(library, "events", "list")
    assert got["events"] == rows
    assert (got["total"], got["count"]) == (1, 1)
    (event,) = rows
    assert (event["name"], event["photo_count"]) == ("Óbidos, June 2025", 3)
    assert (event["started_at"], event["ended_at"]) == (
        "2025-06-01T10:00:00",
        "2025-06-01T11:00:00",
    )


@pytest.mark.workflow("MCP-07", case="safety", kind="real")
def test_list_events_bounds(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    with ProgressDB(db_path) as db:
        db.reconcile_events(
            [
                {
                    "members": [f"/p/{day}.jpg"],
                    "started_at": f"2025-0{day}-01T10:00:00",
                    "ended_at": f"2025-0{day}-01T11:00:00",
                    "place": "Porto",
                    "trip": None,
                    "fallback_name": f"event {day}",
                }
                for day in (1, 2, 3)
            ]
        )
    answers = ask(
        db_path,
        tmp_path,
        *[("list_events", {"limit": limit}) for limit in (2, 0, -1, 10**12)],
    )
    assert [(a["total"], a["count"]) for a in answers] == [(3, 2), (3, 3), (3, 3), (3, 3)]
    assert [e["name"] for e in answers[0]["events"]] == ["event 3", "event 2"]


@pytest.mark.workflow("MCP-08", case="success", kind="real")
def test_judge_ranking_order_and_thresholds(library: dict) -> None:
    every, high, low, page, rising = ask(
        library["db"],
        library["root"],
        ("judge_ranking", {}),
        ("judge_ranking", {"min_score": 7}),
        ("judge_ranking", {"max_score": 7}),
        ("judge_ranking", {"limit": 1, "offset": 1}),
        ("judge_ranking", {"sort": "rating_asc"}),
    )

    def ranked(answer: dict) -> list[tuple[str, int]]:
        return [(name_of(p["path"]), p["score"]) for p in answer["photos"]]

    assert ranked(every) == [("castle", 9), ("judged", 7), ("beach", 4)]
    assert ranked(high) == [("castle", 9), ("judged", 7)]
    assert ranked(low) == [("judged", 7), ("beach", 4)]
    assert ranked(page) == [("judged", 7)]
    assert ranked(rising) == ranked(every)[::-1]
    assert (every["total"], high["total"], page["total"]) == (3, 2, 3)
    # The scores are the ones the CLI shows for the same rows.
    cli = {r["file_path"]: r["judge_score"] for r in cli_json(library, "query")}
    for photo in every["photos"]:
        if photo["path"] in cli:
            assert photo["score"] == cli[photo["path"]]
    with ProgressDB(library["db"]) as db:
        stored = db.query_judge_results()["items"]
    assert [(p["path"], p["reason"]) for p in every["photos"]] == [
        (item["file_path"], item["reason"]) for item in stored
    ]


@pytest.mark.workflow("MCP-08", case="safety", kind="real")
def test_judge_ranking_leaves_unscored_photos_out(library: dict, tmp_path: Path) -> None:
    got = ask(library["db"], library["root"], ("judge_ranking", {"min_score": -50}))[0]
    assert {name_of(p["path"]) for p in got["photos"]} == {"castle", "judged", "beach"}
    empty = tmp_path / "empty.db"
    ProgressDB(empty).close()
    assert ask(empty, tmp_path, ("judge_ranking", {}))[0] == {
        "total": 0,
        "count": 0,
        "photos": [],
    }


@pytest.mark.workflow("MCP-09", case="success", kind="real")
def test_library_stats_matches_insights(library: dict) -> None:
    got, top = ask(
        library["db"], library["root"], ("library_stats", {}), ("library_stats", {"top_n": 1})
    )
    assert got == cli_json(library, "insights")
    assert top == cli_json(library, "insights", "--top", "1")
    assert got["overview"]["total"] == 5


@pytest.mark.workflow("MCP-09", case="safety", kind="real")
@pytest.mark.workflow("MCP-06", case="safety", kind="real")
def test_an_empty_library_answers_with_empty_results(tmp_path: Path) -> None:
    empty = tmp_path / "empty.db"
    ProgressDB(empty).close()
    names, results = serve(
        empty,
        tmp_path,
        [("library_stats", {}), ("list_people", {}), ("list_tags", {}), ("list_events", {})],
    )
    stats, people, tags, events = [json.loads(r.content[0].text) for r in results]
    done = run_cli("insights", "--db", str(empty), "--format", "json", home=tmp_path, env=NO_TABS)
    assert stats == json.loads(done.stdout)
    assert (stats["empty"], stats["overview"]["total"]) == (True, 0)
    assert people == {"count": 0, "people": []}
    assert tags == {"total": 0, "tags": []}
    assert (events["total"], events["events"]) == (0, [])
    assert "events detect" in events["hint"]
    assert names == READ_TOOLS
