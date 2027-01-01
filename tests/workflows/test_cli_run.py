"""CLI-02: ``run`` on a mixed library, and what is left after it was stopped.

The real CLI runs in a child process against a fake Ollama server, so every
case here is ``simulated`` in the sense of the workflow markers: the files, the
database and the process are real, the model is not.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess  # nosec B404 — types only
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from pyimgtag.main import main
from tests.e2e_support import child_env
from tests.terminal import python_in_terminal
from tests.workflows.library_seed import (
    OBIDOS,
    Album,
    FakeModel,
    expect,
    hashes,
    images,
    read_keywords,
    rows,
    save_photo,
    serve,
    sha256,
    start_cli,
    time_limit,
)

needs_exiftool = pytest.mark.skipif(shutil.which("exiftool") is None, reason="needs exiftool")
needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="needs ffmpeg and ffprobe",
)
#: Columns that differ between two runs of the same library.
VOLATILE = {"processed_at", "file_path"}


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        yield served


@pytest.fixture
def album(tmp_path: Path) -> Album:
    """Five dated photos, ``1.jpg`` to ``5.jpg``."""
    made = Album(tmp_path)
    for number in range(1, 6):
        save_photo(made.photos / f"{number}.jpg", number, date=f"2026:05:0{number} 10:00:00")
    return made


def mixed_library(album: Album) -> None:
    """GPS, undated, nested, non-ASCII, PNG, a clip, and a file of another kind."""
    save_photo(album.photos / "castle.jpg", 1, date="2026:05:01 10:00:00", gps=OBIDOS)
    save_photo(album.photos / "2026" / "undated.jpg", 2)
    save_photo(album.photos / "2026" / "Praça.jpg", 3, date="2026:05:03 10:00:00")
    save_photo(album.photos / "drawing.png", 4)
    (album.photos / "notes.txt").write_text("not a photo", encoding="utf-8")
    frame = save_photo(album.home / "frame.png", 5)
    subprocess.run(  # nosec B603 B607 — fixed tool, test file
        ["ffmpeg", "-v", "error", "-loop", "1", "-i", str(frame), "-t", "2", "-r", "5"]
        + ["-pix_fmt", "yuv420p", str(album.photos / "clip.mp4")],
        check=True,
        stdin=subprocess.DEVNULL,
    )


def stable(album: Album) -> dict[str, dict]:
    """The stored rows without what changes from run to run."""
    return {
        name: {key: value for key, value in row.items() if key not in VOLATILE}
        for name, row in images(album.db).items()
    }


def summary(result: subprocess.CompletedProcess[str]) -> dict[str, int]:
    """The counters that ``run`` prints at its end, without those that are 0."""
    table = result.stderr.partition("--- Summary ---\n")[2].partition("---")[0]
    found = re.findall(r"^  (\S.*?):\s+(\d+)$", table, re.MULTILINE)
    assert len(found) > 8, result.stderr
    return {label: int(count) for label, count in found if int(count)}


# --- results ---------------------------------------------------------------


@needs_exiftool
@needs_ffmpeg
@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
def test_a_mixed_library_gives_the_same_facts_everywhere(tmp_path: Path, model: FakeModel) -> None:
    album = Album(tmp_path)
    mixed_library(album)
    model.tags = {1: ["Castles", "sunset", "nonsense"], 3: ["fortress"], 5: ["sunset"]}
    vocabulary = tmp_path / "vocabulary.json"
    vocabulary.write_text(
        json.dumps(
            {
                "strict": True,
                "tags": [{"castle": {"synonyms": ["fortress", "castles"]}}, "sunset"],
            }
        ),
        encoding="utf-8",
    )
    template = tmp_path / "prompt.txt"
    template.write_text("My own question.\n{context}{vocabulary}{fields}", encoding="utf-8")
    out, table = tmp_path / "out.json", tmp_path / "out.csv"
    options = ["--include-video", "--write-exif", "--vocabulary", str(vocabulary)]
    options += ["--prompt-template", str(template)]

    # Half of the library was tagged earlier.
    first = album.tag(model, *options, "--limit", "2")
    assert first.returncode == 0, first.stderr
    assert sum(model.calls.values()) == 2
    assert summary(first) == {"Scanned": 5, "Processed": 2, "Metadata written": 2}
    result = album.tag(
        model, *options, "--resume-from-db", "--output-json", str(out), "--output-csv", str(table)
    )

    assert result.returncode == 0, result.stderr
    # exiftool writes every file but the clip, which gets a sidecar.
    assert summary(result) == {
        "Scanned": 5,
        "Processed": 5,
        "Resumed (DB)": 2,
        "Metadata written": 4,
        "Sidecars written": 1,
    }
    again = album.tag(model, *options)
    assert again.returncode == 0, again.stderr
    assert summary(again) == {"Scanned": 5, "Skipped (cached)": 5}
    # Three frames of the clip, one request for everything else.
    assert model.calls == {1: 1, 2: 1, 3: 1, 4: 1, 5: 3}
    assert all(prompt.startswith("My own question.") for prompt in model.prompts)
    stored = images(album.db)
    assert sorted(stored) == ["Praça.jpg", "castle.jpg", "clip.mp4", "drawing.png", "undated.jpg"]
    assert {row["status"] for row in stored.values()} == {"ok"}
    expected = {
        "castle.jpg": ["castle", "sunset"],
        "Praça.jpg": ["castle"],
        "clip.mp4": ["sunset"],
    }
    assert {name: json.loads(stored[name]["tags"]) for name in expected} == expected
    castle = stored["castle.jpg"]
    assert (castle["nearest_city"], castle["nearest_country_code"]) == ("Óbidos", "pt")
    assert (castle["gps_lat"], castle["gps_lon"]) == pytest.approx(OBIDOS, abs=1e-3)
    assert castle["image_date"].startswith("2026-05-01")
    assert stored["undated.jpg"]["image_date"] is None
    assert stored["clip.mp4"]["media_type"] == "video"
    assert stored["clip.mp4"]["duration_sec"] == pytest.approx(2, abs=0.5)

    listed = {item["file_name"]: item for item in json.loads(out.read_text(encoding="utf-8"))}
    with open(table, encoding="utf-8", newline="") as handle:
        printed = {line["file_name"]: line for line in csv.DictReader(handle)}
    exported = tmp_path / "export.json"
    expect(album.cli("export", "--format", "json", "-o", str(exported)))
    dumped = json.loads(exported.read_text(encoding="utf-8"))
    assert sorted(listed) == sorted(printed) == sorted(stored)
    assert len(dumped) == len(stored)
    for name, row in stored.items():
        tags = json.loads(row["tags"])
        assert listed[name]["tags"] == tags
        assert [tag for tag in printed[name]["tags"].split(";") if tag] == tags
        for column in ("scene_summary", "nearest_city", "image_date", "cleanup_class"):
            assert listed[name][column] == row[column], (name, column)
            assert printed[name][column] == (row[column] or ""), (name, column)
    status = json.loads(album.cli("status", "--format", "json").stdout)
    assert status == {"total": 5, "ok": 5, "error": 0, "pending": 0}

    for name in ("castle.jpg", "2026/Praça.jpg"):
        assert read_keywords(album.photos / name) == expected[Path(name).name]


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
def test_serial_parallel_and_dry_run_agree(tmp_path: Path, album: Album, model: FakeModel) -> None:
    before = hashes(album.photos)
    found = {}
    for name, options in {"serial": [], "parallel": ["-j", "4"], "dry": ["--dry-run"]}.items():
        model.calls.clear()
        album.db = tmp_path / f"{name}.db"
        out = tmp_path / f"{name}.json"
        result = album.tag(model, *options, "--output-json", str(out))
        assert result.returncode == 0, result.stderr
        assert model.calls == dict.fromkeys(range(1, 6), 1)
        assert summary(result) == {"Scanned": 5, "Processed": 5}
        found[name] = json.loads(out.read_text(encoding="utf-8"))
        if name == "dry":
            assert not album.db.exists()
        else:
            found[f"{name} rows"] = stable(album)
    assert found["serial"] == found["parallel"] == found["dry"]
    assert found["serial rows"] == found["parallel rows"]
    assert hashes(album.photos) == before


# --- stop, resume, run again -----------------------------------------------


def _interrupt(process: subprocess.Popen[str]) -> None:
    assert process.pid > 1
    process.send_signal(signal.SIGINT)


def _kill(process: subprocess.Popen[str]) -> None:
    assert process.pid > 1
    process.kill()


STOPS = [
    pytest.param(
        _interrupt,
        "1",
        id="ctrl-c",
        marks=pytest.mark.skipif(
            sys.platform == "win32", reason="Ctrl-C cannot be sent to one child process there"
        ),
    ),
    pytest.param(
        _interrupt,
        "3",
        id="ctrl-c-parallel",
        marks=pytest.mark.skipif(
            sys.platform == "win32", reason="Ctrl-C cannot be sent to one child process there"
        ),
    ),
    pytest.param(_kill, "1", id="killed"),
]


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.parametrize(("stop", "jobs"), STOPS)
def test_a_stopped_run_continues_where_it_was(
    album: Album, model: FakeModel, stop, jobs: str
) -> None:
    before = hashes(album.photos)
    model.hold = 3
    process = start_cli(*album.tag_args(model, "-j", jobs), home=album.home)
    try:
        reached = model.reached.wait(60)
        assert reached, "the run never reached photo 3"
        stop(process)
        if stop is _interrupt:
            assert process.stderr is not None
            with time_limit(process):
                while "Interrupted." not in (line := process.stderr.readline()):
                    assert line, "the run ended without saying why"
            model.release.set()  # with -j, calls in flight still finish
        _out, err = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    model.hold = None
    assert process.returncode != 0
    if stop is _interrupt:
        assert process.returncode == 1
        assert "Traceback" not in err
    assert rows(album.db, "PRAGMA integrity_check") == [{"integrity_check": "ok"}]
    done = set(images(album.db))
    if jobs == "1":
        assert done == {"1.jpg", "2.jpg"}
    else:
        assert {"1.jpg", "2.jpg", "3.jpg"} <= done
    first = dict(model.calls)

    resumed = album.tag(model)

    assert resumed.returncode == 0, resumed.stderr
    stored = images(album.db)
    assert sorted(stored) == [f"{n}.jpg" for n in range(1, 6)]
    assert {row["status"] for row in stored.values()} == {"ok"}
    # A stored answer is never asked for again, and with -j none was dropped.
    for number in range(1, 6):
        again = 0 if f"{number}.jpg" in done else 1
        assert model.calls[number] == first.get(number, 0) + again
    assert model.calls == (
        {1: 1, 2: 1, 3: 2, 4: 1, 5: 1} if jobs == "1" else dict.fromkeys(range(1, 6), 1)
    )
    assert hashes(album.photos) == before

    calls = dict(model.calls)
    expect(album.tag(model))
    assert model.calls == calls

    save_photo(album.photos / "2.jpg", 2, scale=1.5)
    model.tags[2] = ["harbour"]
    expect(album.tag(model))
    assert model.calls == {**calls, 2: calls[2] + 1}
    assert json.loads(images(album.db)["2.jpg"]["tags"]) == ["harbour"]


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_a_busy_server_is_asked_again_and_a_failed_photo_next_time(
    album: Album, model: FakeModel
) -> None:
    model.busy, model.broken = {2}, {4}
    result = album.tag(model)
    assert result.returncode == 0, result.stderr
    assert model.calls[2] == 2
    assert summary(result) == {"Scanned": 5, "Processed": 5, "Model failures": 1}
    stored = images(album.db)
    assert stored["4.jpg"]["status"] == "error" and stored["4.jpg"]["error_message"]
    assert json.loads(album.cli("status", "--format", "json").stdout)["error"] == 1

    model.broken.clear()
    calls = dict(model.calls)
    repeated = album.tag(model)
    assert repeated.returncode == 0, repeated.stderr
    assert summary(repeated) == {"Scanned": 5, "Processed": 1, "Skipped (cached)": 4}
    assert model.calls == {**calls, 4: calls[4] + 1}
    assert images(album.db)["4.jpg"]["status"] == "ok"


# --- metadata --------------------------------------------------------------


WRITES = [
    pytest.param(["--write-exif"], id="embedded"),
    pytest.param(["--write-exif", "-j", "3"], id="embedded-parallel"),
    pytest.param(["--sidecar-only"], id="sidecar"),
    pytest.param(["--sidecar-only", "-j", "3"], id="sidecar-parallel"),
]


@needs_exiftool
@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.parametrize("options", WRITES)
def test_writing_metadata_does_not_make_a_photo_look_new(
    album: Album, model: FakeModel, options: list[str]
) -> None:
    first = album.tag(model, *options)
    assert first.returncode == 0, first.stderr
    assert model.calls == dict.fromkeys(range(1, 6), 1)
    suffix = "xmp" if "--sidecar-only" in options else "jpg"
    for number in range(1, 6):
        written = read_keywords(album.photos / f"{number}.{suffix}")
        assert written == [f"photo-{number}", "castle"]

    model.calls.clear()
    for again in (options, [], [*options, "--resume-from-db"], []):
        result = album.tag(model, *again)
        assert result.returncode == 0, result.stderr
        assert not model.calls, again


PLACE = {
    "gps_lat": 38.7,
    "gps_lon": -9.1,
    "nearest_city": "Lisboa",
    "nearest_region": "Lisboa",
    "nearest_country": "Portugal",
    "nearest_country_code": "pt",
    "image_date": "2026-04-01 09:00:00",
}
RESUMES = [
    pytest.param([], id="serial"),
    pytest.param(["-j", "3"], id="parallel"),
    pytest.param(["--resume-threaded"], id="threaded"),
]


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.parametrize("options", RESUMES)
def test_a_resume_keeps_the_stored_facts_the_file_does_not_have(
    tmp_path: Path, model: FakeModel, options: list[str]
) -> None:
    album = Album(tmp_path)
    save_photo(album.photos / "plain.jpg", 1)
    save_photo(album.photos / "castle.jpg", 2, gps=OBIDOS)
    expect(album.tag(model))
    connection = sqlite3.connect(album.db)
    with connection:
        connection.execute(
            f"UPDATE processed_images SET {', '.join(f'{key} = ?' for key in PLACE)} "  # nosec B608
            "WHERE file_path LIKE '%plain.jpg'",
            tuple(PLACE.values()),
        )
    connection.close()
    before = stable(album)
    assert {key: before["plain.jpg"][key] for key in PLACE} == PLACE
    assert before["castle.jpg"]["nearest_city"] == "Óbidos"

    # No cached answer and no network: looking the castle up again fails.
    shutil.rmtree(album.cache)
    result = album.tag(model, "--resume-from-db", *options)

    assert result.returncode == 0, result.stderr
    assert re.search(r"Geocode failures:\s+1", result.stderr)
    assert stable(album) == before
    assert model.calls == {1: 1, 2: 1}


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_a_photo_is_not_done_before_its_metadata_is_written(
    album: Album, model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C while exiftool works, simulated in this process."""

    def stopped(path: str, **_options: object) -> str | None:
        if Path(path).name == "2.jpg":
            raise KeyboardInterrupt
        return None

    monkeypatch.setattr("pyimgtag.exif_writer.write_exif_description", stopped)
    code = main(album.tag_args(model, "--write-exif"))
    assert code == 1
    assert list(images(album.db)) == ["1.jpg"]


@needs_exiftool
@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a user that folder permissions apply to",
)
def test_a_failed_metadata_write_is_reported_and_can_be_repeated(
    album: Album, model: FakeModel
) -> None:
    before = hashes(album.photos)
    album.photos.chmod(0o555)
    try:
        refused = album.tag(model, "--write-exif")
    finally:
        album.photos.chmod(0o755)
    assert refused.returncode == 4
    assert "EXIF write failed" in refused.stderr
    assert summary(refused) == {"Scanned": 5, "Processed": 5, "Write failures": 5}
    assert hashes(album.photos) == before

    repeated = album.tag(model, "--write-exif", "--resume-from-db")
    assert repeated.returncode == 0, repeated.stderr
    assert summary(repeated) == {
        "Scanned": 5,
        "Processed": 5,
        "Resumed (DB)": 5,
        "Metadata written": 5,
    }
    assert read_keywords(album.photos / "1.jpg") == ["photo-1", "castle"]
    assert model.calls == dict.fromkeys(range(1, 6), 1)


# --- output and database failures ------------------------------------------


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.parametrize("flag", ["--output-json", "--output-csv"])
def test_an_unusable_output_path_is_refused_before_any_work(
    album: Album, model: FakeModel, flag: str
) -> None:
    for target in (album.home / "missing" / "out", album.photos):
        result = album.tag(model, flag, str(target))
        assert result.returncode == 1
        assert f"Error: cannot write {target}" in result.stderr
        assert "Traceback" not in result.stderr
    assert not model.calls


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_a_full_disk_stops_the_run_with_a_message_and_keeps_what_is_stored(
    album: Album,
    model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SQLite's answer to a full disk is raised in this process for photo 3."""
    from pyimgtag.progress_db import ProgressDB

    store = ProgressDB.mark_done

    def full(self: ProgressDB, path: Path, result: object) -> None:
        if path.name == "3.jpg":
            error = sqlite3.OperationalError("database or disk is full")
            error.sqlite_errorcode = sqlite3.SQLITE_FULL
            raise error
        store(self, path, result)  # type: ignore[arg-type]

    with monkeypatch.context() as patched:
        patched.setattr(ProgressDB, "mark_done", full)
        code = main(album.tag_args(model))
    assert code == 1
    assert "Error: database or disk is full" in capsys.readouterr().err
    assert list(images(album.db)) == ["1.jpg", "2.jpg"]

    expect(album.tag(model))
    assert model.calls == {1: 1, 2: 1, 3: 2, 4: 1, 5: 1}


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a user that folder permissions apply to",
)
def test_a_folder_that_cannot_be_read_is_named(album: Album, model: FakeModel) -> None:
    locked = save_photo(album.photos / "private" / "6.jpg", 6).parent
    digest = sha256(locked / "6.jpg")
    locked.chmod(0)
    try:
        result = album.tag(model)
    finally:
        locked.chmod(0o755)
    assert result.returncode == 0
    assert f"Cannot read folder {locked}" in result.stderr
    assert len(images(album.db)) == 5
    assert sha256(locked / "6.jpg") == digest


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full, a disk without space")
def test_a_failed_json_file_does_not_cost_the_csv_file(album: Album, model: FakeModel) -> None:
    table = album.home / "out.csv"
    result = album.tag(model, "--output-json", "/dev/full", "--output-csv", str(table))
    assert result.returncode == 1
    assert "Failed to write JSON to /dev/full" in result.stderr
    with open(table, encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 5


_PHOTOS_RUN = """
import sys
from tests.no_apple_photos import refuse_apple_photos
refuse_apple_photos()
import pyimgtag.applescript_writer as writer
import pyimgtag.commands.run as run
from pyimgtag.main import main

writer._OSASCRIPT = sys.argv.pop(1)
writer._IS_MACOS = True
writer.is_applescript_available = lambda: True
run.get_platform_name = lambda: "Darwin"
sys.exit(main(sys.argv[1:]))
"""

_PHOTOS_APP = """\
import pathlib, re, sys, time
home = pathlib.Path(__file__).parent
name = re.search(r"[123][.]jpg", sys.argv[-1]).group()
(home / "begun").touch()
time.sleep(1)
with open(home / "tagged", "a") as handle:
    handle.write(name + "\\n")
"""


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.skipif(sys.platform == "win32", reason="Photos and terminals are not on Windows")
@pytest.mark.parametrize("jobs", ["1", "3"])
def test_a_photo_stored_as_done_has_its_tags_in_photos_after_ctrl_c(
    album: Album, model: FakeModel, jobs: str
) -> None:
    """A stand-in gets the scripts for Photos; Ctrl-C comes while it works."""
    library = album.home / "Test.photoslibrary"
    for number in range(1, 4):
        save_photo(library / "originals" / f"{number}.jpg", number)
    photos_app = album.home / "photos-app"
    photos_app.write_text(f"#!{sys.executable}\n{_PHOTOS_APP}", encoding="utf-8")
    photos_app.chmod(0o755)
    script = album.home / "run.py"
    script.write_text(_PHOTOS_RUN, encoding="utf-8")
    command = [
        *(str(script), str(photos_app), "run", "--photos-library", str(library)),
        *("--ollama-url", model.url, "--db", str(album.db), "--cache-dir", str(album.cache)),
        *("--no-web", "-j", jobs, "--write-back"),
    ]
    env = child_env(album.home, {"BROWSER": "true"})
    env["PYTHONPATH"] += os.pathsep + str(Path(__file__).parents[2])
    tagged = album.home / "tagged"

    _code, shown = python_in_terminal(*command, env=env, begun=album.home / "begun", presses=1)

    stored = set(images(album.db))
    assert "Write-back failed" not in shown
    assert stored <= set(tagged.read_text(encoding="utf-8").split()), shown
    code, shown = python_in_terminal(*command, env=env, begun=album.home / "begun")
    assert code == 0, shown
    assert set(images(album.db)) == {"1.jpg", "2.jpg", "3.jpg"}
    assert set(tagged.read_text(encoding="utf-8").split()) == {"1.jpg", "2.jpg", "3.jpg"}
