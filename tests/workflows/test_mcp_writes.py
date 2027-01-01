"""CLI-41 and MCP-11 to MCP-14: registration and the four opt-in write tools."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")
from mcp import ClientSession  # noqa: E402

from tests.e2e_support import dashboard, run_cli  # noqa: E402
from tests.workflows.mcp_support import (  # noqa: E402
    NO_TABS,
    READ_TOOLS,
    WRITE_TOOLS,
    answer,
    ask,
    seed,
    serve,
    snapshot,
    with_session,
)


@pytest.fixture
def library(tmp_path: Path) -> dict[str, Any]:
    return seed(tmp_path)


WRITES = ["--enable-writes"]


def cli(library: dict, *args: str) -> Any:
    done = run_cli(
        *args, "--db", str(library["db"]), "--format", "json", home=library["root"], env=NO_TABS
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def cli_row(library: dict, name: str) -> dict:
    (row,) = [r for r in cli(library, "query") if r["file_path"] == library["paths"][name]]
    return row


def needs_dashboard() -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")


def web_row(library: dict, name: str) -> dict:
    """The record the dashboard API serves for one photo."""
    import requests

    needs_dashboard()
    with dashboard(library["db"], library["root"]) as base:
        got = requests.get(
            f"{base}/review/api/images", params={"file": library["paths"][name]}, timeout=30
        )
        got.raise_for_status()
        (item,) = got.json()["items"]
    return item


def files_below(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def attempts(library: dict, out: Path) -> list[tuple[str, dict]]:
    """One valid call of every write tool."""
    castle = library["paths"]["castle"]
    return [
        ("set_tags", {"path": castle, "tags": ["changed"]}),
        ("set_cleanup_class", {"path": castle, "cleanup_class": "delete"}),
        (
            "rename_person",
            {"person_id": library["people"]["Bo Nilsson"], "label": "Changed"},
        ),
        ("export_photos", {"paths": [castle], "dest_subdir": out.name}),
    ]


@pytest.mark.workflow("CLI-41", case="success", kind="real")
def test_writes_are_registered_only_when_asked_for(library: dict) -> None:
    db, home = library["db"], library["root"]
    assert serve(db, home)[0] == READ_TOOLS
    assert serve(db, home, env={"PYIMGTAG_MCP_ENABLE_WRITES": "0"})[0] == READ_TOOLS
    assert serve(db, home, env={"PYIMGTAG_MCP_ENABLE_WRITES": ""})[0] == READ_TOOLS
    assert serve(db, home, flags=WRITES)[0] == READ_TOOLS | WRITE_TOOLS
    assert serve(db, home, env={"PYIMGTAG_MCP_ENABLE_WRITES": "1"})[0] == READ_TOOLS | WRITE_TOOLS


@pytest.mark.workflow("CLI-41", case="safety", kind="real")
@pytest.mark.workflow("MCP-11", case="safety", kind="real")
@pytest.mark.workflow("MCP-12", case="safety", kind="real")
@pytest.mark.workflow("MCP-13", case="safety", kind="real")
@pytest.mark.workflow("MCP-14", case="safety", kind="real")
def test_without_the_opt_in_no_write_tool_can_be_called(library: dict, tmp_path: Path) -> None:
    root = tmp_path / "export"
    root.mkdir()
    before = snapshot(library["db"])
    # An export root alone must not enable anything.
    names, results = serve(
        library["db"],
        library["root"],
        attempts(library, root / "x"),
        flags=["--export-root", str(root)],
    )
    assert not names & WRITE_TOOLS
    assert [r.is_error for r in results] == [True] * 4
    assert snapshot(library["db"]) == before
    assert files_below(root) == []


@pytest.mark.workflow("CLI-41", case="safety", kind="real")
@pytest.mark.workflow("MCP-14", case="safety", kind="real")
def test_without_an_export_root_every_export_is_refused(library: dict) -> None:
    before = files_below(library["root"] / "photos")
    got = ask(
        library["db"],
        library["root"],
        ("export_photos", {"paths": [library["paths"]["castle"]]}),
        flags=WRITES,
    )[0]
    assert got["error"] == "no export root configured"
    assert files_below(library["root"] / "photos") == before


@pytest.mark.workflow("MCP-11", case="success", kind="real")
def test_set_tags_shows_in_the_cli_and_the_dashboard(library: dict) -> None:
    got = ask(
        library["db"],
        library["root"],
        (
            "set_tags",
            {"path": library["paths"]["castle"], "tags": [" Fort ", "fort", "Évora", ""]},
        ),
        flags=WRITES,
    )[0]
    assert got == {"ok": True, "path": library["paths"]["castle"], "tags": ["fort", "évora"]}
    assert cli_row(library, "castle")["tags_list"] == ["fort", "évora"]
    assert web_row(library, "castle")["tags"] == ["fort", "évora"]
    counts = {r["tag"]: r["count"] for r in cli(library, "tags", "list")}
    assert (counts["fort"], counts["évora"], counts["castle"]) == (1, 1, 1)


@pytest.mark.workflow("MCP-11", case="safety", kind="real")
def test_set_tags_invalid_input_keeps_the_tags(library: dict) -> None:
    castle = library["paths"]["castle"]
    before = snapshot(library["db"])
    _, results = serve(
        library["db"],
        library["root"],
        [
            ("set_tags", {"path": castle, "tags": "fort"}),
            ("set_tags", {"path": castle, "tags": [1, 2]}),
            ("set_tags", {"path": castle, "tags": None}),
            ("set_tags", {"path": castle, "tags": ["", "   "]}),
            ("set_tags", {"path": "/no/such/photo.jpg", "tags": ["fort"]}),
            ("set_tags", {"path": library["paths"]["judged"], "tags": ["fort"]}),
        ],
        flags=WRITES,
    )
    assert [r.is_error for r in results[:3]] == [True] * 3
    assert [answer(r).get("error") for r in results[3:]] == [
        "no usable tags",
        "not found",
        "not found",
    ]
    assert snapshot(library["db"]) == before


@pytest.mark.workflow("MCP-11", case="success", kind="real")
def test_set_tags_with_an_empty_list_clears_them(library: dict) -> None:
    got = ask(
        library["db"],
        library["root"],
        ("set_tags", {"path": library["paths"]["castle"], "tags": []}),
        flags=WRITES,
    )[0]
    assert got["tags"] == []
    assert cli_row(library, "castle")["tags_list"] == []


@pytest.mark.workflow("MCP-12", case="success", kind="real")
def test_set_cleanup_class_updates_and_clears(library: dict) -> None:
    castle = library["paths"]["castle"]
    db, home = library["db"], library["root"]
    got = ask(
        db, home, ("set_cleanup_class", {"path": castle, "cleanup_class": " Delete "}), flags=WRITES
    )[0]
    assert got == {"ok": True, "path": castle, "cleanup_class": "delete"}
    assert cli_row(library, "castle")["cleanup_class"] == "delete"
    assert web_row(library, "castle")["cleanup_class"] == "delete"
    assert [r["file_path"] for r in cli(library, "query", "--cleanup", "delete")] == [castle]

    cleared = ask(
        db, home, ("set_cleanup_class", {"path": castle, "cleanup_class": None}), flags=WRITES
    )[0]
    assert cleared["cleanup_class"] is None
    assert cli_row(library, "castle")["cleanup_class"] is None
    assert web_row(library, "castle")["cleanup_class"] is None


@pytest.mark.workflow("MCP-12", case="safety", kind="real")
def test_set_cleanup_class_rejects_unknown_labels(library: dict) -> None:
    beach = library["paths"]["beach"]
    before = snapshot(library["db"])
    _, results = serve(
        library["db"],
        library["root"],
        [
            ("set_cleanup_class", {"path": beach, "cleanup_class": "trash"}),
            ("set_cleanup_class", {"path": beach, "cleanup_class": 3}),
            ("set_cleanup_class", {"path": "/no/such.jpg", "cleanup_class": "keep"}),
        ],
        flags=WRITES,
    )
    assert answer(results[0])["error"] == "invalid cleanup_class"
    assert results[1].is_error
    assert answer(results[2])["error"] == "not found"
    assert snapshot(library["db"]) == before


def person(library: dict, person_id: int) -> dict:
    (found,) = [p for p in cli(library, "faces", "review") if p["person_id"] == person_id]
    return found


@pytest.mark.workflow("MCP-13", case="success", kind="real")
def test_rename_person_renames_and_confirms_one_cluster(library: dict) -> None:
    target = library["people"][""]
    others = {i: person(library, i) for i in library["people"].values() if i != target}
    assert not person(library, target)["confirmed"]
    got = ask(
        library["db"],
        library["root"],
        ("rename_person", {"person_id": target, "label": "  Carla  "}),
        flags=WRITES,
    )[0]
    assert got == {"ok": True, "person_id": target, "label": "Carla"}
    renamed = person(library, target)
    assert (renamed["label"], renamed["confirmed"]) == ("Carla", True)
    assert {i: person(library, i) for i in others} == others
    listed = ask(library["db"], library["root"], ("list_people", {}))[0]
    assert "Carla" in [p["label"] for p in listed["people"]]
    import requests

    needs_dashboard()
    with dashboard(library["db"], library["root"]) as base:
        people = requests.get(f"{base}/faces/api/persons", timeout=30).json()
    assert [p["label"] for p in people if p["id"] == target] == ["Carla"]


@pytest.mark.workflow("MCP-13", case="safety", kind="real")
def test_rename_person_rejects_unknown_ids(library: dict) -> None:
    before = snapshot(library["db"])
    _, results = serve(
        library["db"],
        library["root"],
        [
            ("rename_person", {"person_id": 99999, "label": "Nobody"}),
            ("rename_person", {"person_id": -1, "label": "Nobody"}),
            ("rename_person", {"person_id": 2**70, "label": "Nobody"}),
            ("rename_person", {"person_id": "Bo", "label": "Nobody"}),
        ],
        flags=WRITES,
    )
    assert [answer(r)["error"] for r in results[:3]] == ["not found"] * 3
    assert results[3].is_error
    assert snapshot(library["db"]) == before


@pytest.mark.workflow("MCP-14", case="success", kind="real")
def test_export_photos_copies_below_the_root_without_overwriting(
    library: dict, tmp_path: Path
) -> None:
    root = tmp_path / "export"
    (root / "trip").mkdir(parents=True)
    (root / "trip" / "castle.jpg").write_bytes(b"already here")
    castle, judged = library["paths"]["castle"], library["paths"]["judged"]
    before = snapshot(library["db"])
    got = ask(
        library["db"],
        library["root"],
        ("export_photos", {"paths": [castle, castle, judged], "dest_subdir": "trip"}),
        flags=[*WRITES, "--export-root", str(root)],
    )[0]
    trip = root.resolve() / "trip"
    assert (got["ok"], got["errors"]) == (True, [])
    assert [e["exported_to"] for e in got["exported"]] == [
        str(trip / name) for name in ("castle_1.jpg", "castle_2.jpg", "judged.jpg")
    ]
    assert (trip / "castle.jpg").read_bytes() == b"already here"
    assert (trip / "castle_1.jpg").read_bytes() == Path(castle).read_bytes()
    assert (trip / "castle_2.jpg").read_bytes() == Path(castle).read_bytes()
    assert (trip / "judged.jpg").read_bytes() == Path(judged).read_bytes()
    assert snapshot(library["db"]) == before


@pytest.mark.workflow("MCP-14", case="safety", kind="real")
@pytest.mark.workflow("CLI-41", case="safety", kind="real")
def test_export_photos_stays_inside_the_root(library: dict, tmp_path: Path) -> None:
    root = tmp_path / "export"
    root.mkdir()
    castle = library["paths"]["castle"]
    stranger = tmp_path / "stranger.txt"
    stranger.write_text("private", encoding="utf-8")
    (root / "file").write_bytes(b"x")
    bad_dirs = ["..", "../outside", "a/../../outside", str(tmp_path / "outside"), "file", "a\0b"]
    bad_paths = [str(stranger), str(root / ".." / "stranger.txt"), "../stranger.txt"]
    sources = files_below(library["root"] / "photos")
    answers = ask(
        library["db"],
        library["root"],
        *[("export_photos", {"paths": [castle], "dest_subdir": d}) for d in bad_dirs],
        ("export_photos", {"paths": bad_paths}),
        flags=[*WRITES, "--export-root", str(root)],
    )
    for subdir, got in zip(bad_dirs, answers):
        assert got.get("error"), (subdir, got)
        assert "exported" not in got
    assert answers[-1]["exported"] == []
    assert [e["error"] for e in answers[-1]["errors"]] == ["not found"] * 3
    assert files_below(root) == ["file"]
    assert not (tmp_path / "outside").exists()
    assert files_below(library["root"] / "photos") == sources


def _symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create symlinks here: {exc}")


@pytest.mark.workflow("MCP-14", case="safety", kind="real")
def test_export_photos_does_not_follow_symlinks_out_of_the_root(
    library: dict, tmp_path: Path
) -> None:
    root, outside = tmp_path / "export", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "victim.jpg").write_bytes(b"victim")
    _symlink(root / "door", outside)
    _symlink(root / "castle.jpg", outside / "victim.jpg")
    _symlink(root / "beach.jpg", outside / "not-there-yet.jpg")
    paths = library["paths"]
    through, beside = ask(
        library["db"],
        library["root"],
        ("export_photos", {"paths": [paths["castle"]], "dest_subdir": "door"}),
        ("export_photos", {"paths": [paths["castle"], paths["beach"]]}),
        flags=[*WRITES, "--export-root", str(root)],
    )
    assert through["error"] == "destination outside export root"
    real = root.resolve()
    assert [e["exported_to"] for e in beside["exported"]] == [
        str(real / "castle_1.jpg"),
        str(real / "beach_1.jpg"),
    ]
    assert files_below(outside) == ["victim.jpg"]
    assert (outside / "victim.jpg").read_bytes() == b"victim"


def _refuse_updates(db: Path) -> None:
    """Make SQLite itself fail every update, as a full disk would."""
    conn = sqlite3.connect(db)
    with conn:
        for table in ("processed_images", "persons"):
            conn.execute(
                f"CREATE TRIGGER refuse_{table} BEFORE UPDATE ON {table} "  # nosec B608
                "BEGIN SELECT RAISE(ABORT, 'write refused'); END"
            )
    conn.close()


@pytest.mark.workflow("MCP-11", case="safety", kind="real")
@pytest.mark.workflow("MCP-12", case="safety", kind="real")
@pytest.mark.workflow("MCP-13", case="safety", kind="real")
def test_a_failed_write_changes_nothing_and_releases_the_database(library: dict) -> None:
    """The server stays up, and other processes can still write to the library."""
    _refuse_updates(library["db"])
    before = snapshot(library["db"])
    castle = library["paths"]["castle"]
    writes = attempts(library, library["root"] / "unused")[:3]

    async def run(session: ClientSession) -> None:
        for name, arguments in writes:
            assert (await session.call_tool(name, arguments)).is_error, name
            other = sqlite3.connect(library["db"], timeout=1)
            try:
                other.execute("BEGIN IMMEDIATE")  # fails while the server holds the lock
                other.rollback()
            finally:
                other.close()
        got = answer(await session.call_tool("get_photo", {"path": castle}))
        assert got["tags"] == ["castle", "óbidos"]

    with_session(library["db"], library["root"], run, flags=WRITES)
    assert snapshot(library["db"]) == before


@pytest.mark.workflow("MCP-14", case="safety", kind="real")
def test_export_of_a_missing_file_is_reported(library: dict, tmp_path: Path) -> None:
    root = tmp_path / "export"
    castle, beach = library["paths"]["castle"], library["paths"]["beach"]
    Path(castle).unlink()
    got = ask(
        library["db"],
        library["root"],
        ("export_photos", {"paths": [castle, beach]}),
        flags=[*WRITES, "--export-root", str(root)],
    )[0]
    assert got["ok"] is False
    assert [(e["error"], e["path"]) for e in got["errors"]] == [("copy failed", castle)]
    assert [e["path"] for e in got["exported"]] == [beach]
    assert files_below(root) == ["beach.jpg"]
