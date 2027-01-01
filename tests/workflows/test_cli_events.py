"""CLI-23 to 27: ``events detect``, ``list``, ``show``, ``name`` and ``rename``.

Every command is the real CLI in a child process with its own home directory,
against a seeded database. Naming talks to a fake Ollama on loopback, so those
tests cover the simulated contract only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import fake_ollama
from tests.workflows.library import add_photo, build_library, cli, copy_of, snapshot


@pytest.fixture(scope="module")
def detected(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    """The shared library after ``events detect``. Tests that write copy it."""
    root = tmp_path_factory.mktemp("events")
    db, paths = build_library(root)
    result = cli(root, db, "events", "detect")
    assert result.returncode == 0, result.stderr
    return db, paths


def events(db: Path) -> list[dict]:
    """Every stored event with its member file names, oldest first."""
    with ProgressDB(db) as progress:
        found = [progress.get_event(e["id"]) for e in progress.list_events()]
    for event in found:
        event["members"] = [Path(path).name for path in event["members"]]
    return sorted(found, key=lambda e: e["started_at"])


def members(db: Path) -> list[list[str]]:
    return [event["members"] for event in events(db)]


def timeline(tmp_path: Path, **photos: dict) -> Path:
    """A database of photos named by keyword, each with the given fields."""
    db = tmp_path / "timeline.db"
    with ProgressDB(db) as progress:
        for name, fields in photos.items():
            add_photo(progress, tmp_path / f"{name}.jpg", **fields)
    return db


def at(when: str, lat: float | None = None, lon: float | None = None) -> dict:
    return {"image_date": when, "gps_lat": lat, "gps_lon": lon}


# --- CLI-23 events detect ----------------------------------------------------


@pytest.mark.workflow("CLI-23", case="success", kind="real")
def test_detect_splits_on_time_gaps_and_distance(tmp_path: Path) -> None:
    db = timeline(
        tmp_path,
        a=at("2024-05-01 10:00:00"),
        b=at("2024-05-01 16:00:00"),  # exactly the six hour gap: same event
        c=at("2024-05-01 22:00:01"),  # one second more: a new one
        d=at("2024-07-01 10:00:00", 0.0, 0.0),
        e=at("2024-07-01 11:00:00", 0.0, 0.44),  # 49 km: same event
        f=at("2024-07-01 12:00:00", 0.0, 0.90),  # 51 km further: a new one
    )

    defaults = cli(tmp_path, db, "events", "detect")
    by_default = members(db)
    wider = cli(tmp_path, db, "events", "detect", "--gap-hours", "7", "--distance-km", "60")

    assert (defaults.returncode, wider.returncode) == (0, 0), defaults.stderr + wider.stderr
    assert by_default == [["a.jpg", "b.jpg"], ["c.jpg"], ["d.jpg", "e.jpg"], ["f.jpg"]]
    assert members(db) == [["a.jpg", "b.jpg", "c.jpg"], ["d.jpg", "e.jpg", "f.jpg"]]


@pytest.mark.workflow("CLI-23", case="success", kind="real")
def test_detect_links_trips_also_across_the_antimeridian(detected) -> None:
    db, _ = detected

    trips = {tuple(event["members"]): event["trip_id"] for event in events(db)}

    assert trips == {
        ("unknown-place.jpg",): None,
        ("fiji-west.jpg",): 1,
        ("fiji-east.jpg",): 1,
        ("obidos-1.jpg", "obidos-2.jpg", "obidos-clip.mp4"): None,
        ("lisbon-1.jpg",): None,
        ("lisbon-2.jpg",): None,
    }


@pytest.mark.workflow("CLI-23", case="success", kind="real")
def test_detect_keeps_event_ids_when_photos_arrive(detected, tmp_path: Path) -> None:
    db = copy_of(detected[0], tmp_path)
    before = {event["members"][0]: event["id"] for event in events(db)}
    with ProgressDB(db) as progress:
        add_photo(progress, tmp_path / "late.jpg", **at("2024-06-01 11:30:00", 39.3606, -9.157))
        add_photo(progress, tmp_path / "new.jpg", **at("2025-01-01 00:00:00"))

    result = cli(tmp_path, db, "events", "detect")

    assert result.returncode == 0, result.stderr
    assert "1 new, 6 updated, 0 removed." in result.stderr
    after = {event["members"][0]: event["id"] for event in events(db)}
    assert after == {**before, "new.jpg": max(before.values()) + 1}
    grown = next(e for e in events(db) if e["id"] == before["obidos-1.jpg"])
    assert "late.jpg" in grown["members"]


@pytest.mark.workflow("CLI-23", case="success", kind="real")
def test_detect_can_read_the_dates_again_from_the_files(tmp_path: Path) -> None:
    db = tmp_path / "library.db"
    taken = Image.Exif()
    taken.get_ifd(0x8769)[0x9003] = "2019:08:20 15:30:00"  # DateTimeOriginal
    with ProgressDB(db) as progress:
        for name in ("dated.jpg", "copied.jpg"):
            Image.new("RGB", (16, 16)).save(tmp_path / name, exif=taken) if name == (
                "dated.jpg"
            ) else Image.new("RGB", (16, 16)).save(tmp_path / name)
            add_photo(progress, tmp_path / name, image_date="2024-01-01 09:00:00")
        gone = add_photo(progress, tmp_path / "gone.jpg", image_date="2024-01-01 09:00:00")
    Path(gone).unlink()

    stored = cli(tmp_path, db, "events", "detect")
    one_day = members(db)
    refreshed = cli(tmp_path, db, "events", "detect", "--refresh-dates")

    assert (stored.returncode, refreshed.returncode) == (0, 0), refreshed.stderr
    assert one_day == [["copied.jpg", "dated.jpg", "gone.jpg"]]
    assert "2 changed, 1 now undated." in refreshed.stderr
    assert "1 missing and 0 unreadable file(s) kept their stored date." in refreshed.stderr
    assert members(db) == [["dated.jpg"], ["gone.jpg"]]
    assert events(db)[0]["started_at"] == "2019-08-20T15:30:00"


@pytest.mark.workflow("CLI-23", case="safety", kind="real")
def test_undated_photos_stay_out_and_missing_gps_alone_splits_nothing(tmp_path: Path) -> None:
    db = timeline(
        tmp_path,
        a=at("2024-05-01 10:00:00", 38.72, -9.14),
        b=at("2024-05-01 10:10:00"),
        c=at("2024-05-01 10:20:00", 38.73, -9.15),
        d={"gps_lat": 38.72, "gps_lon": -9.14},
    )

    result = cli(tmp_path, db, "events", "detect")

    assert result.returncode == 0, result.stderr
    assert "1 photo(s) have no capture date" in result.stderr
    assert members(db) == [["a.jpg", "b.jpg", "c.jpg"]]


@pytest.mark.workflow("CLI-23", case="safety", kind="real")
@pytest.mark.parametrize("value", ["nan", "-1"])
@pytest.mark.parametrize("option", ["--gap-hours", "--distance-km"])
def test_detect_refuses_a_threshold_that_is_not_one(
    detected, tmp_path: Path, option: str, value: str
) -> None:
    db = copy_of(detected[0], tmp_path)
    before = snapshot(db)

    result = cli(tmp_path, db, "events", "detect", f"{option}={value}")

    assert result.returncode == 2
    assert "expected a number of 0 or more" in result.stderr
    assert snapshot(db) == before


# --- CLI-24 events list ------------------------------------------------------


@pytest.mark.workflow("CLI-24", case="success", kind="real")
def test_list_counts_events_and_unassigned_photos(detected, tmp_path: Path) -> None:
    db, paths = detected

    document = cli(tmp_path, db, "events", "list", "--format", "json")
    table = cli(tmp_path, db, "events", "list")
    newest = cli(tmp_path, db, "events", "list", "--limit", "2", "--format", "json")
    unassigned = cli(tmp_path, db, "events", "list", "--unassigned", "--format", "json")

    assert {r.returncode for r in (document, table, newest, unassigned)} == {0}
    listed = json.loads(document.stdout)
    assert [(e["name"], e["photo_count"]) for e in listed] == [
        ("Lisboa — June 2024", 1),
        ("Lisboa — June 2024", 1),
        ("Óbidos — June 2024", 3),
        ("Taveuni — January 2023", 1),
        ("Savusavu — January 2023", 1),
        ("3 March 2022", 1),
    ]
    assert json.loads(newest.stdout) == listed[:2]
    assert json.loads(unassigned.stdout) == [paths["undated.jpg"]]
    # Two events share a name, so the table tells them apart by date.
    assert "Lisboa — June 2024 " in table.stdout
    assert "Lisboa — June 2024 (2024-06-15)" in table.stdout
    assert "6 event(s)." in table.stderr


@pytest.mark.workflow("CLI-24", case="safety", kind="real")
def test_list_of_an_empty_library_is_still_an_answer(tmp_path: Path) -> None:
    db = tmp_path / "empty.db"
    with ProgressDB(db):
        pass

    table = cli(tmp_path, db, "events", "list")
    document = cli(tmp_path, db, "events", "list", "--format", "json")
    unassigned = cli(tmp_path, db, "events", "list", "--unassigned", "--format", "json")
    detect = cli(tmp_path, db, "events", "detect")
    missing = cli(tmp_path, tmp_path / "typo.db", "events", "list")

    assert {r.returncode for r in (table, document, unassigned, detect)} == {0}
    assert table.stdout == ""
    assert "No events yet." in table.stderr
    assert json.loads(document.stdout) == []
    assert json.loads(unassigned.stdout) == []
    assert "No processed photos to cluster." in detect.stderr
    assert missing.returncode == 1
    assert not (tmp_path / "typo.db").exists()


# --- CLI-25 events show ------------------------------------------------------


@pytest.mark.workflow("CLI-25", case="success", kind="real")
def test_show_lists_the_seeded_members_and_dates(detected, tmp_path: Path) -> None:
    db, paths = detected
    obidos = next(e for e in events(db) if "obidos-1.jpg" in e["members"])

    document = cli(tmp_path, db, "events", "show", str(obidos["id"]), "--format", "json")
    table = cli(tmp_path, db, "events", "show", str(obidos["id"]))

    assert (document.returncode, table.returncode) == (0, 0), document.stderr + table.stderr
    shown = json.loads(document.stdout)
    expected = [paths[n] for n in ("obidos-1.jpg", "obidos-2.jpg", "obidos-clip.mp4")]
    assert shown["members"] == expected
    assert (shown["started_at"], shown["ended_at"], shown["place"]) == (
        "2024-06-01T10:00:00",
        "2024-06-01T11:00:00",
        "Óbidos",
    )
    assert table.stdout.splitlines() == [
        f"Óbidos — June 2024  (id {obidos['id']})",
        "  2024-06-01T10:00:00 .. 2024-06-01T11:00:00",
        "  Óbidos",
        "  3 photo(s)",
        *[f"    {path}" for path in expected],
    ]


@pytest.mark.workflow("CLI-25", case="safety", kind="real")
@pytest.mark.parametrize("event_id", ["999", "99999999999999999999"])
def test_show_of_an_unknown_id_says_so(detected, tmp_path: Path, event_id: str) -> None:
    result = cli(tmp_path, detected[0], "events", "show", event_id)

    assert result.returncode == 1
    assert result.stderr.strip() == f"Error: no event with id {event_id}."
    assert result.stdout == ""


# --- CLI-26 events name ------------------------------------------------------


def names(db: Path) -> dict[int, tuple[str, str]]:
    return {event["id"]: (event["name"], event["named_by"]) for event in events(db)}


@pytest.mark.workflow("CLI-26", case="success", kind="simulated")
def test_name_asks_the_local_model_with_text_only(detected, tmp_path: Path) -> None:
    db = copy_of(detected[0], tmp_path)
    received: list[dict] = []

    with fake_ollama(tag_reply='"A Day Out"\n', received=received) as url:
        result = cli(tmp_path, db, "events", "name", "--ollama-url", url)

    assert result.returncode == 0, result.stderr
    assert "6 event(s) named by the model; 0 kept their generated name." in result.stderr
    assert set(names(db).values()) == {("A Day Out", "model")}
    # Metadata only: one plain text message each, no picture in it.
    assert len(received) == 6
    for request in received:
        assert [set(message) for message in request["messages"]] == [{"role", "content"}]
        assert len(json.dumps(request)) < 2000
    prompts = [request["messages"][0]["content"] for request in received]
    obidos = next(prompt for prompt in prompts if "Óbidos" in prompt)
    for fact in ("Photos: 3", "Places: Leiria, Portugal, Óbidos", "castle", "People: Ana"):
        assert fact in obidos


@pytest.mark.workflow("CLI-26", case="success", kind="simulated")
def test_name_with_fallback_only_asks_nothing(detected, tmp_path: Path) -> None:
    db = copy_of(detected[0], tmp_path)
    before = snapshot(db)
    received: list[dict] = []

    with fake_ollama(received=received) as url:
        result = cli(tmp_path, db, "events", "name", "--fallback-only", "--ollama-url", url)

    assert result.returncode == 0, result.stderr
    assert "0 event(s) named by the model; 6 kept their generated name." in result.stderr
    assert received == []
    assert snapshot(db) == before


@pytest.mark.workflow("CLI-26", case="safety", kind="simulated")
def test_a_name_given_by_hand_survives_failed_and_repeated_naming(detected, tmp_path: Path) -> None:
    db = copy_of(detected[0], tmp_path)
    generated = names(db)
    chosen = min(generated)
    renamed = cli(tmp_path, db, "events", "rename", str(chosen), "Our week")
    assert renamed.returncode == 0, renamed.stderr

    with fake_ollama(chat_status=500) as url:
        failed = cli(tmp_path, db, "events", "name", "--ollama-url", url)
    after_failure = names(db)
    with fake_ollama(tag_reply="Model name") as url:
        retried = cli(tmp_path, db, "events", "name", "--ollama-url", url)
        again = cli(tmp_path, db, "events", "name", "--ollama-url", url)
    redetected = cli(tmp_path, db, "events", "detect")

    assert {r.returncode for r in (failed, retried, again, redetected)} == {0}
    assert "0 event(s) named by the model; 5 kept their generated name." in failed.stderr
    assert after_failure == {**generated, chosen: ("Our week", "user")}
    assert "5 event(s) named by the model" in retried.stderr
    assert "Every event already has a name." in again.stderr
    final = names(db)
    assert final[chosen] == ("Our week", "user")
    assert {value for key, value in final.items() if key != chosen} == {("Model name", "model")}


# --- CLI-27 events rename ----------------------------------------------------


@pytest.mark.workflow("CLI-27", case="success", kind="real")
def test_rename_survives_detection(detected, tmp_path: Path) -> None:
    db = copy_of(detected[0], tmp_path)
    obidos = next(e for e in events(db) if "obidos-1.jpg" in e["members"])["id"]

    renamed = cli(tmp_path, db, "events", "rename", str(obidos), "  Castle day  ")
    with ProgressDB(db) as progress:
        add_photo(progress, tmp_path / "late.jpg", **at("2024-06-01 11:30:00", 39.3606, -9.157))
    detect = cli(tmp_path, db, "events", "detect")
    shown = cli(tmp_path, db, "events", "show", str(obidos), "--format", "json")

    assert (renamed.returncode, detect.returncode, shown.returncode) == (0, 0, 0)
    assert json.loads(shown.stdout)["name"] == "Castle day"
    assert len(json.loads(shown.stdout)["members"]) == 4


@pytest.mark.workflow("CLI-27", case="safety", kind="real")
@pytest.mark.parametrize(
    ("event_id", "name", "code"),
    [("999", "Nowhere", 1), ("99999999999999999999", "Nowhere", 1), ("1", "   ", 2)],
    ids=["unknown", "too-large", "blank-name"],
)
def test_a_refused_rename_changes_no_rows(
    detected, tmp_path: Path, event_id: str, name: str, code: int
) -> None:
    db = copy_of(detected[0], tmp_path)
    before = snapshot(db)

    result = cli(tmp_path, db, "events", "rename", event_id, name)

    assert result.returncode == code
    assert result.stderr.startswith("Error: ")
    assert "Traceback" not in result.stderr
    assert snapshot(db) == before
