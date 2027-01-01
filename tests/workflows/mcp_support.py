"""A real MCP client session against ``pyimgtag mcp``, and a seeded library."""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from PIL import Image

from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import child_env

T = TypeVar("T")

#: For child processes: nothing may open a tab in the developer's browser.
NO_TABS = {"BROWSER": "true"}

READ_TOOLS = {
    "query_photos",
    "get_event",
    "get_photo",
    "get_thumbnail",
    "list_tags",
    "list_people",
    "list_events",
    "judge_ranking",
    "library_stats",
    "search_photos",
}
WRITE_TOOLS = {"set_tags", "set_cleanup_class", "rename_person", "export_photos"}


def with_session(
    db: Path,
    home: Path,
    work: Callable[[ClientSession], Awaitable[T]],
    *,
    flags: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> T:
    """Start the server, run *work* with a connected client session, stop it."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "pyimgtag", "mcp", "--db", str(db), *flags],
        env=child_env(home, {**NO_TABS, **(env or {})}),
    )

    async def _run() -> T:
        with anyio.fail_after(120):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await work(session)

    return anyio.run(_run)


def serve(
    db: Path,
    home: Path,
    calls: Sequence[tuple[str, dict]] = (),
    **kwargs: Any,
) -> tuple[set[str], list[Any]]:
    """Start the server, list its tools, make *calls* in order over one session.

    Returns the tool names and the raw result of every call.
    """

    async def _work(session: ClientSession) -> tuple[set[str], list[Any]]:
        names = {tool.name for tool in (await session.list_tools()).tools}
        return names, [await session.call_tool(n, a) for n, a in calls]

    return with_session(db, home, _work, **kwargs)


def answer(result: Any) -> dict:
    """The JSON a successful tool call returned."""
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def ask(db: Path, home: Path, *calls: tuple[str, dict], **kwargs: Any) -> list[dict]:
    """:func:`serve`, decoded."""
    return [answer(result) for result in serve(db, home, calls, **kwargs)[1]]


def snapshot(db: Path) -> list[str]:
    """Every row of the database, as SQL."""
    conn = sqlite3.connect(db)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def _photo(path: Path, size: tuple[int, int] = (640, 480), colour: str = "teal") -> str:
    Image.new("RGB", size, colour).save(path, "JPEG")
    return str(path)


def seed(root: Path) -> dict[str, Any]:
    """A small library with real JPEG files, judge scores, an event and people.

    ``judged`` has a judge score and no tagging row; ``broken`` failed to process.
    """
    photos = root / "photos"
    photos.mkdir(parents=True)
    db_path = root / "library.db"
    rows: dict[str, dict] = {
        "castle": {
            "tags": ["castle", "óbidos"],
            "scene_summary": "A castle on a hill",
            "scene_category": "outdoor_travel",
            "nearest_city": "Óbidos",
            "nearest_country": "Portugal",
            "image_date": "2025-06-01T10:00:00",
        },
        "beach": {
            "tags": ["beach", "sunset"],
            "scene_category": "outdoor_leisure",
            "cleanup_class": "review",
            "nearest_city": "Porto",
            "nearest_country": "Portugal",
            "image_date": "2025-06-01T11:00:00",
        },
        "keep": {
            "tags": ["castle", "sign"],
            "has_text": True,
            "nearest_city": "München",
            "nearest_country": "Deutschland",
            "image_date": "2024-03-05T09:00:00",
        },
        "untagged": {},
        "broken": {"processing_status": "error", "error_message": "unreadable"},
    }
    paths = {name: _photo(photos / f"{name}.jpg") for name in [*rows, "judged"]}
    with ProgressDB(db_path) as db:
        for name, fields in rows.items():
            path = Path(paths[name])
            db.mark_done(path, ImageResult(file_path=str(path), file_name=path.name, **fields))
        for name, score in {"castle": 9, "beach": 4, "judged": 7}.items():
            db.save_judge_result(
                JudgeResult(
                    file_path=paths[name],
                    file_name=f"{name}.jpg",
                    scores=JudgeScores(score=score, verdict="ok", reason=f"{name} reason"),
                    weighted_score=score,
                    core_score=score,
                    visible_score=score,
                )
            )
        db.reconcile_events(
            [
                {
                    "members": [paths["castle"], paths["beach"], paths["untagged"]],
                    "started_at": "2025-06-01T10:00:00",
                    "ended_at": "2025-06-01T11:00:00",
                    "place": "Óbidos",
                    "trip": None,
                    "fallback_name": "Óbidos, June 2025",
                }
            ]
        )
        people: dict[str, int] = {}
        for label, faces in (("Alice Marques", 2), ("Bo Nilsson", 1), ("", 1)):
            person = db.create_person(label=label)
            ids = [
                db.insert_face(paths["castle"], FaceDetection(image_path=paths["castle"]))
                for _ in range(faces)
            ]
            db.set_person_id_many(ids, person)
            people[label] = person
        (event,) = db.list_events()
    return {"db": db_path, "root": root, "paths": paths, "people": people, "event": event["id"]}
