"""Scenarios that work on the Apple Photos library of the guest."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import guest
from guest import LIBRARY, PREFIX, Checks, Item, Scenario

from pyimgtag.applescript_writer import _DELETE_HANDLERS, delete_from_photos
from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import child_env, dashboard
from tests.terminal import python_in_terminal
from tests.workflows.library_seed import Album, FakeModel, images, save_photo, serve

MINIMAL_PYTHON = "PYIMGTAG_MINIMAL_PYTHON"


class Library:
    """Photos that one scenario imports, with a home and a database of its own."""

    def __init__(self, folder: Path, scenario: str) -> None:
        guest.require_disposable_library()
        self.album = Album(folder)
        self.folder = folder
        # A new name and capture day per run: the photos of earlier runs stay
        # in the library, and on disk even after they were deleted.
        self.token = f"{int(time.time()) % 10**7:07}"
        self.prefix = f"{PREFIX}{scenario}-{self.token}"
        # A day for each second of five hours, so that runs do not share one.
        self.date = time.strftime("%Y-%m-%d", time.gmtime(int(self.token) % 18000 * 86400))

    def add(self, *numbers: int, **options: object) -> list[Item]:
        """Import the pictures with these numbers, in this order."""
        day = self.date.replace("-", ":")
        files = [
            save_photo(
                self.folder / "import" / f"{self.prefix}-{number}.jpg",
                number,
                date=f"{day} 12:00:{index:02}",
                **options,  # type: ignore[arg-type]
            )
            for index, number in enumerate(numbers)
        ]
        found = guest.import_photos(files)
        return [found[path.name] for path in files]

    def record(self, *items: Item, **fields: object) -> None:
        """Store *items* the way a finished ``run`` does."""
        with ProgressDB(self.album.db) as db:
            for item in items:
                path = item.original
                result = ImageResult(
                    file_path=str(path),
                    file_name=path.name,
                    source_type="photos_library",
                    **{"tags": ["castle"], "image_date": f"{self.date} 12:00:00", **fields},  # type: ignore[arg-type]
                )
                db.mark_done(path, result)

    def run_args(self, model: FakeModel, *args: str) -> list[str]:
        """``run`` over the photos of this scenario only, by their capture day."""
        return [
            *("run", "--photos-library", str(LIBRARY), "--date", self.date),
            *("--ollama-url", model.url, "--db", str(self.album.db)),
            *("--cache-dir", str(self.album.cache), "--no-web", *args),
        ]

    def now(self, items: list[Item]) -> list[Item]:
        found = guest.photos_items()
        return [found[item.name] for item in items]

    def others(self) -> dict[str, Item]:
        """The photos in the library that this scenario did not import."""
        items = guest.photos_items()
        return {name: item for name, item in items.items() if not name.startswith(self.prefix)}


def _keywords(item: Item, *words: str) -> None:
    words_list = ", ".join(json.dumps(word, ensure_ascii=False) for word in words)
    guest.photos(f'set keywords of media item id "{item.uuid}/L0/001" to {{{words_list}}}')


# -- run --write-back ----------------------------------------------------------


def write_back(folder: Path, check: Checks) -> None:
    library = Library(folder, "write")
    items = library.add(11, 12, 13)
    _keywords(items[0], "by hand", "score:3")
    others = library.others()
    with serve(FakeModel()) as model:
        model.tags[12] = ["Óbidos", 'say "hi"', "back\\slash"]
        done = guest.cli(library.run_args(model, "--write-back"), library.folder)
        check("overwrite: run exits 0", done.returncode == 0, done.stderr)
        found = library.now(items)
        check(
            "overwrite: every photo has the keywords of the database and no others",
            [set(item.keywords) for item in found]
            == [set(json.loads(row["tags"])) for row in _stored(library, items)],
            found,
        )
        check("overwrite: the keyword set by hand is gone", "by hand" not in found[0].keywords)
        check(
            "overwrite: title and description hold the summary",
            all(
                f"Summary of photo {number}" in item.description
                and item.title == f"Summary of photo {number}"
                for number, item in zip((11, 12, 13), found, strict=True)
            ),
            found,
        )
        check("only photos of the day were sent to the model", set(model.calls) == {11, 12, 13})

        _keywords(items[0], "by hand", "castle")
        library.album.db.unlink()
        done = guest.cli(
            library.run_args(model, "--write-back", "--write-back-mode", "append"), library.folder
        )
        found = library.now(items)
        check(
            "append: keeps the keyword set by hand and adds each new one once",
            done.returncode == 0 and found[0].keywords == ("by hand", "castle", "photo-11"),
            (done.stderr, found[0]),
        )
    check("no other photo in the library changed", library.others() == others)


def _stored(library: Library, items: list[Item]) -> list[dict]:
    rows = images(library.album.db)
    return [rows[item.original.name] for item in items]


# -- Ctrl-C --------------------------------------------------------------------


@contextlib.contextmanager
def _told_when_osascript_runs(sign: Path) -> Iterator[None]:
    """Create *sign* as soon as an osascript is running."""
    ended = threading.Event()

    def look() -> None:
        while not ended.is_set() and not sign.exists():
            if _osascripts():
                sign.touch()

    thread = threading.Thread(target=look)
    thread.start()
    try:
        yield
    finally:
        ended.set()
        thread.join()


def _osascripts() -> list[str]:
    done = subprocess.run(
        ["/usr/bin/pgrep", "-x", "osascript"], capture_output=True, text=True, check=False
    )
    return done.stdout.split()


def ctrl_c(folder: Path, check: Checks) -> None:
    for jobs, presses in (("1", 1), ("1", 2), ("2", 1)):
        case = f"jobs {jobs}, pressed {presses}x"
        home = folder / f"{jobs}-{presses}"
        home.mkdir()
        library = Library(home, "ctrl-c")
        sign = home / "begun"
        first = 20 + 10 * int(jobs) + 4 * presses
        items = library.add(first, first + 1, first + 2)
        uuids = {item.uuid: item for item in items}
        guest.quit_photos()  # so that the write waits for Photos to start
        with serve(FakeModel()) as model, _told_when_osascript_runs(sign):
            args = library.run_args(model, "--write-back", "--jobs", jobs)
            env = child_env(home, {"BROWSER": "true"})
            code, shown = python_in_terminal(
                "-m", "pyimgtag", *args, env=env, begun=sign, presses=presses
            )
            check(f"{case}: a write was under way", sign.exists(), shown)
            check(f"{case}: run ends with a code other than 0", code != 0, (code, shown))
            # A second Ctrl-C makes the terminal drop what nobody has read yet, and
            # python_in_terminal reads after the last press.
            if presses == 1:
                check(f"{case}: it says what it waits for", "Waiting for Photos" in shown, shown)
            check(f"{case}: no osascript is left behind", not _osascripts())
            rows = [
                row
                for row in (images(library.album.db) if library.album.db.exists() else {}).values()
                if Path(row["file_path"]).stem in uuids
            ]
            found = {item.uuid: item for item in library.now(items)}
            written = {uuid for uuid, item in found.items() if item.keywords}
            check(
                f"{case}: the write under way is complete",
                written
                and all(
                    len(found[uuid].keywords) == 2 and found[uuid].title and found[uuid].description
                    for uuid in written
                ),
                found,
            )
            check(
                f"{case}: a photo that the database calls done has its keywords",
                {Path(row["file_path"]).stem for row in rows} <= written,
                (rows, written),
            )
            again = guest.cli(args, home)
            check(
                f"{case}: the next run does the rest",
                again.returncode == 0 and all(len(i.keywords) == 2 for i in library.now(items)),
                again.stderr,
            )


# -- events apply --photos-albums ------------------------------------------------


def _cluster(name: str, items: list[Item], day: str) -> dict:
    return {
        "members": [str(item.original) for item in items],
        "started_at": day,
        "ended_at": day,
        "place": None,
        "trip": None,
        "fallback_name": name,
    }


def album_events(folder: Path, check: Checks) -> None:
    library = Library(folder, "albums")
    a, b, c, by_hand, d = library.add(41, 42, 43, 44, 46)
    library.record(a, b, c, d)
    trip, own = f"Óbidos “trip” {library.token}", f"Curated {library.token}"
    guest.photos(
        f"set a to make new album named {json.dumps(own)}",
        f'add {{media item id "{by_hand.uuid}/L0/001"}} to a',
    )
    before = guest.albums()
    clusters = [_cluster(trip, [a, b], "2026-06-01"), _cluster(own, [c], "2026-07-01")]
    with ProgressDB(library.album.db) as db:
        db.reconcile_events(clusters)
    command = ["events", "apply", "--photos-albums", "--db", str(library.album.db)]

    done = guest.cli([*command, "--dry-run"], folder)
    check("a dry run makes no album", done.returncode == 0 and guest.albums() == before, done)
    done = guest.cli(command, folder)
    first = {**before, trip: sorted((a.name, b.name)), own: sorted((by_hand.name, c.name))}
    check("each event has an album with its photos", guest.albums() == first, guest.albums())
    check("the command exits 0", done.returncode == 0, done.stderr)
    guest.cli(command, folder)
    check("a repeat changes nothing", guest.albums() == first, guest.albums())

    clusters.append(_cluster(trip, [c], "2026-06-03"))
    clusters.append(_cluster(trip.upper(), [d], "2026-06-05"))
    clusters[1] = _cluster(own, [b], "2026-07-01")
    clusters[0] = _cluster(trip, [a], "2026-06-01")
    with ProgressDB(library.album.db) as db:
        db.reconcile_events(clusters)
    done = guest.cli(command, folder)
    found = guest.albums()
    check(
        "a second event of the same name gets an album of its own",
        found.get(f"{trip} (2026-06-03)") == [c.name] and c.name not in found[trip],
        (found, done.stderr),
    )
    check(
        "so does one whose name differs only in case",
        found.get(f"{trip.upper()} (2026-06-05)") == [d.name] and d.name not in found[trip],
        (found, done.stderr),
    )
    check("nothing was taken out of an album", set(first[own]) <= set(found[own]), found)

    gone = folder / "not-in-photos.jpg"
    save_photo(gone, 45)
    nobody = f"Nobody {library.token}"
    with ProgressDB(library.album.db) as db:
        db.mark_done(gone, ImageResult(file_path=str(gone), file_name=gone.name))
        missing = {**_cluster(nobody, [], "2026-08-01"), "members": [str(gone)]}
        db.reconcile_events([*clusters, missing])
    done = guest.cli(command, folder)
    check(
        "an event without photos in the library makes no album and is counted",
        nobody not in guest.albums() and "1 not found in Photos" in done.stderr,
        done.stderr,
    )


# -- the web pages -------------------------------------------------------------


def _ask(base: str, path: str, body: object | None = None, timeout: float = 90) -> tuple[int, dict]:
    request = urllib.request.Request(  # noqa: S310 — the dashboard of this script
        base + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="GET" if body is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:  # noqa: S310
            return answer.status, json.load(answer)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def _job(base: str) -> dict:
    """Wait for the job of the Edit page to end."""
    for _ in range(600):
        _status, job = _ask(base, "/edit/api/status")
        if job["state"] != "running":
            return job
        time.sleep(0.5)
    raise AssertionError("the job did not end")


def _start(base: str) -> tuple[int, dict]:
    """Start the delete job for the photos that the page would show now."""
    _status, listed = _ask(base, "/edit/api/marked")
    return _ask(base, "/edit/api/run", {"confirm": True, "digest": listed["digest"]})


def _keys(what: str) -> None:
    """Press keys in Photos, which is in front, and give it time to react."""
    guest.osascript(f'tell application "System Events" to tell process "Photos" to {what}')
    time.sleep(2)


def _dialog() -> bool:
    return "true" == guest.osascript(
        'tell application "System Events" to tell process "Photos"',
        "repeat with w in windows",
        "if exists sheet 1 of w then return true",
        "end repeat",
        "end tell",
        "return false",
    )


def _refusal(item: Item) -> str:
    """Try to delete *item*; return why pyimgtag did not."""
    return str(delete_from_photos(str(item.original)))


@contextlib.contextmanager
def _modal_window() -> Iterator[None]:
    """A dialog of Photos that is a window of its own and no sheet."""
    script = 'tell application "Photos" to display dialog "native check" giving up after 60'
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    with subprocess.Popen(["/usr/bin/osascript", "-e", script], **quiet) as shown:
        try:
            time.sleep(3)
            kinds = guest.osascript(
                'tell application "System Events" to tell process "Photos" to '
                "get subrole of windows"
            )
            if "AXDialog" not in kinds:
                raise RuntimeError(f"Photos shows no dialog window: {kinds}")
            yield
        finally:
            _keys("key code 53")
            shown.wait(timeout=90)


def _focused(what: str) -> str:
    return guest.osascript(
        'tell application "System Events" to tell process "Photos" to '
        f'return {what} of (value of attribute "AXFocusedUIElement")'
    )


def _type_a_title(text: str) -> None:
    """Put the cursor into the title field of the open Info panel and type."""
    x, y = guest.osascript(
        'tell application "System Events" to tell process "Photos"',
        'set {x, y} to position of first window whose subrole is "AXFloatingWindow"',
        'return (x as text) & " " & (y as text)',
        "end tell",
    ).split()
    # A click by System Events does not move the focus. One of the mouse does.
    click = f"""
        ObjC.import("CoreGraphics");
        for (const kind of ["MouseMoved", "LeftMouseDown", "LeftMouseUp"]) {{
            const where = $.CGPointMake({x} + 42, {y} + 35);
            const event = $.CGEventCreateMouseEvent(null, $["kCGEvent" + kind], where, 0);
            $.CGEventPost($.kCGHIDEventTap, event);
            delay(0.3);
        }}"""
    subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", click], check=True)
    time.sleep(1)
    role = _focused("role")
    if role != "AXTextField":
        raise RuntimeError(f"the cursor is not in the title field but in {role}")
    _keys(f"keystroke {json.dumps(text)}")


def _names(library: Library) -> set[str]:
    return set(images(library.album.db))


def edit(folder: Path, check: Checks) -> None:
    library = Library(folder, "edit")
    marked = library.add(51, 52, 53)
    kept = library.add(54)
    library.record(*marked, cleanup_class="delete")
    library.record(*kept, cleanup_class="keep")
    all_rows = _names(library)
    with dashboard(library.album.db, folder) as base:
        _status, listed = _ask(base, "/edit/api/marked")
        check("the page counts the marked photos", listed["count"] == 3, listed)
        status, answer = _ask(base, "/edit/api/run", {"confirm": False})
        check("nothing starts without the confirmation", status == 400, answer)

        # A sheet that waits for an answer: Photos cannot delete now.
        guest.photos("activate", timeout=10)
        time.sleep(1)
        _keys('keystroke "n" using {command down, option down}')
        if not _dialog():
            raise RuntimeError("Photos did not open its dialog for a new smart album")
        _start(base)
        overlaps = [
            _start(base)[1].get("error"),
            _ask(base, "/edit/api/prune-drift", {"confirm": True})[1].get("error"),
        ]
        check(
            "a second job and a prune are refused while one runs",
            overlaps == ["job_already_running"] * 2,
            overlaps,
        )
        job = _job(base)
        check("Photos refused every delete", (job["ok"], job["failed"]) == (0, 3), job)
        check("every row is still in the database", _names(library) == all_rows, job)
        there = guest.photos_items()
        check("every photo is still in Photos", all(i.name in there for i in (*marked, *kept)))
        why = _refusal(marked[0])
        check("the reason is the dialog", "Photos shows a dialog" in why, why)
        _keys("key code 53")

        with _modal_window():
            why = _refusal(marked[0])
        check("a dialog in a window of its own stops it too", "Photos shows a dialog" in why, why)

        # The cursor is in the title field of the Info panel.
        guest.photos("activate", f'spotlight media item id "{marked[0].uuid}/L0/001"')
        time.sleep(3)
        _keys('keystroke "i" using command down')
        _type_a_title("half a title")
        why = _refusal(marked[0])
        check("a text field in use stops it", "the cursor is in a text field" in why, why)
        text = _focused("value")
        check("and keeps its text", text == "half a title", text)
        _keys("key code 53")
        _keys('keystroke "i" using command down')
        there = guest.photos_items()
        check("every photo is still in Photos", all(i.name in there for i in (*marked, *kept)))

        # Another photo is selected by the time Photos asks.
        guest.photos("activate", f'spotlight media item id "{kept[0].uuid}/L0/001"')
        time.sleep(3)
        answer = guest.osascript(
            _DELETE_HANDLERS,
            "set menuItem to my deleteMenuItem()",
            'tell application "System Events" to click menuItem',
            "delay 2",
            f'return my answerSheet("{marked[0].uuid}/L0/001")',
        )
        time.sleep(2)
        check("a question about another photo is not confirmed", answer == "false", answer)
        check("but answered with Cancel", not _dialog() and kept[0].name in guest.photos_items())

        # The marks change after the page was loaded.
        _status, listed = _ask(base, "/edit/api/marked")
        library.record(*kept, cleanup_class="delete")
        body = {"confirm": True, "digest": listed["digest"]}
        status, answer = _ask(base, "/edit/api/run", body)
        check("other marks than the page showed stop the start", status == 409, answer)
        library.record(*kept, cleanup_class="keep")

        # Photos explains Recently Deleted after the first delete, in a sheet of
        # the main window. The Info panel is a second window in front of it.
        guest.quit_photos()
        guest.forget_explanation()
        guest.photos("activate")
        time.sleep(4)
        _keys('keystroke "i" using command down')
        _start(base)
        job = _job(base)
        check("a retry deletes all three", (job["ok"], job["failed"]) == (3, 0), job)
        check("no dialog is left open", not _dialog())
        _keys('keystroke "i" using command down')
        there = guest.photos_items()
        check("they are gone from Photos", not any(item.name in there for item in marked))
        check("the other photo is still in Photos", kept[0].name in there)
        check("only its row is left", _names(library) == {kept[0].original.name}, _names(library))

        # Drift: a file of no photo, a file that is gone, and a live photo.
        extra, lost = folder / "photos/extra.jpg", folder / "photos/lost.jpg"
        with ProgressDB(library.album.db) as db:
            for number, path in ((55, extra), (56, lost)):
                save_photo(path, number)
                db.mark_done(path, ImageResult(file_path=str(path), file_name=path.name))
        lost.unlink()
        _status, drift = _ask(base, "/edit/api/drift")
        check(
            "the drift check asks Photos and tells the three apart",
            (drift["total"], drift["disk_missing"], drift["photos_missing"]) == (3, 1, 1)
            and drift["photos_probe_error"] is None,
            drift,
        )
        _ask(base, "/edit/api/prune-drift", {"confirm": True})
        job = _job(base)
        check(
            "the prune removes only the row of the lost file",
            _names(library) == {kept[0].original.name, extra.name},
            job,
        )


def edit_left_out(folder: Path, check: Checks) -> None:
    """Only the photo whose file is marked may go, not one that is like it."""
    library = Library(folder, "left-out")
    same_name, marked = library.add(57, 58)
    library.record(marked, cleanup_class="delete")
    exported = save_photo(folder / "export" / same_name.name, 59)
    other = folder / "Other.photoslibrary/originals/0" / f"{str(uuid.uuid4()).upper()}.jpeg"
    save_photo(other, 60)
    with ProgressDB(library.album.db) as db:
        for path in (exported, other):
            result = ImageResult(str(path), path.name, cleanup_class="delete")
            db.mark_done(path, result)
    before = guest.photos_items()
    with dashboard(library.album.db, folder) as base:
        _status, listed = _ask(base, "/edit/api/marked")
        check(
            "the page says before the start what it leaves out",
            (listed["count"], listed.get("left_out_sample")) == (2, [exported.name]),
            listed,
        )
        _start(base)
        job = _job(base)
    results = {event["file_name"]: event.get("error", event["status"]) for event in job["recent"]}
    check("the marked photo is deleted", results[marked.original.name] == "ok", job)
    check(
        "the file in a folder is left out",
        results[exported.name] == "not_in_photos_library" and job.get("skipped") == 1,
        job,
    )
    check(
        "the id from another library is not found",
        results[other.name] == "photo_not_in_library",
        job,
    )
    check("no other photo left Photos", set(before) - set(guest.photos_items()) == {marked.name})
    check("both files are still there", exported.exists() and other.exists())
    check("and both rows", _names(library) == {exported.name, other.name}, _names(library))


def edit_ids(folder: Path, check: Checks) -> None:
    """What an id does when it is not only in the library that is open."""
    library = Library(folder / "one", "ids")
    (item,) = library.add(64)
    copy = folder / "Copy.photoslibrary"
    subprocess.run(["/bin/cp", "-R", str(LIBRARY), str(copy)], check=True)
    twin = copy / item.original.relative_to(LIBRARY)
    with ProgressDB(library.album.db) as db:
        db.mark_done(twin, ImageResult(str(twin), twin.name, cleanup_class="delete"))
    with dashboard(library.album.db, folder) as base:
        _status, listed = _ask(base, "/edit/api/marked")
        shown = [entry["library"] for entry in listed["sample"]]
        check("the page names the copied library", shown == [str(copy)], listed)
        _start(base)
        job = _job(base)
    check(
        "a photo marked in a copy is deleted in the open library, as the page says",
        job["ok"] == 1 and item.name not in guest.photos_items(),
        job,
    )
    check("the file in the copy is still there", twin.exists())

    # A photo here whose *name* is the id of a photo in another library.
    album = Album(folder / "two")
    name = f"{str(uuid.uuid4()).upper()}.jpeg"
    other = save_photo(folder / "Other.photoslibrary/originals/0" / name, 65)
    found = guest.import_photos(
        [
            save_photo(
                folder / "import" / name, 66, date=f"{library.date.replace('-', ':')} 13:00:00"
            )
        ]
    )
    try:
        with ProgressDB(album.db) as db:
            db.mark_done(other, ImageResult(str(other), name, cleanup_class="delete"))
        with dashboard(album.db, folder) as base:
            _start(base)
            job = _job(base)
        check(
            "an id of another library is not taken for the name of a photo",
            job["last_error"] == "photo_not_in_library" and name in guest.photos_items(),
            job,
        )
    finally:
        # It has no "native-" name, so the next scenario would stop.
        if name in guest.photos_items():
            check("that photo goes by its own id", _refusal(found[name]) == "None")


def edit_busy_mac(folder: Path, check: Checks) -> None:
    """Somebody works in Finder meanwhile, where Command-Delete trashes a file."""
    library = Library(folder, "busy")
    marked = library.add(67, 68, 69)
    library.record(*marked, cleanup_class="delete")
    # Not in the temporary folder: Finder needs a place that it may show.
    document = Path.home() / "Desktop" / f"{library.prefix}.txt"
    document.write_text("keep me", encoding="utf-8")
    stop = threading.Event()

    def work() -> None:
        while not stop.is_set():  # show the file in Finder, selected and in front
            subprocess.run(["/usr/bin/open", "-R", str(document)], check=True)
            time.sleep(0.1)

    worker = threading.Thread(target=work)
    try:
        with dashboard(library.album.db, folder) as base:
            worker.start()
            _start(base)
            job = _job(base)
            stop.set()
            worker.join()
            check("the file selected in Finder is still there", document.exists())
            check("no delete is reported as done", (job["ok"], job["failed"]) == (0, 3), job)
            there = guest.photos_items()
            check("every photo is still in Photos", all(item.name in there for item in marked))
            check("and every row", _names(library) == {item.original.name for item in marked})
            _start(base)
            job = _job(base)
            check("later all three are deleted", (job["ok"], job["failed"]) == (3, 0), job)
    finally:
        stop.set()
        document.unlink(missing_ok=True)


def other_library(folder: Path, check: Checks) -> None:
    """Photos is open and answers, so a fallback would read the wrong library."""
    guest.photos("count media items")
    empty = folder / "Empty.photoslibrary"
    empty.mkdir()
    album = Album(folder)
    pythons = {"osxphotos": sys.executable, "no osxphotos": os.environ.get(MINIMAL_PYTHON)}
    for reader, python in pythons.items():
        for path in (str(folder / "none.photoslibrary"), str(empty), ""):
            if not python:
                continue
            args = ["faces", "import-photos", "--library", path, "--db", str(album.db)]
            done = guest.cli(args, folder, python)
            check(
                f"import-photos with {reader} fails for {Path(path).name or 'an empty path'!r}",
                done.returncode == 1 and "Could not read the Photos library" in done.stderr,
                done,
            )
    with ProgressDB(album.db) as db:
        check("no person was made", db.get_persons() == [])


def open_in_photos(folder: Path, check: Checks) -> None:
    library = Library(folder, "open")
    one, two = library.add(61, 62)
    library.record(one, two)
    stray = save_photo(folder / "photos/stray.jpg", 63)
    with ProgressDB(library.album.db) as db:
        db.mark_done(stray, ImageResult(file_path=str(stray), file_name=stray.name))
    with dashboard(library.album.db, folder) as base:
        for item in (one, two):
            path = "/review/api/open-in-photos?path=" + urllib.parse.quote(str(item.original))
            _status, answer = _ask(base, path, {})
            time.sleep(1)
            shown = _selected()
            check(f"Photos shows {item.name[-6:]}", answer == {"ok": True} and item.uuid in shown)
        front = guest.osascript(
            'tell application "System Events" to get name of first process whose frontmost is true'
        )
        check("Photos is the front app", front == "Photos", front)
        for path, error in ((stray, "photo_not_in_library"), ("/etc/hosts", "image_not_found")):
            quoted = urllib.parse.quote(str(path))
            _status, answer = _ask(base, "/review/api/open-in-photos?path=" + quoted, {})
            check(f"{error} is reported", answer == {"ok": False, "error": error}, answer)


def _selected() -> str:
    """The id of the selected photo, somewhere in this text."""
    return guest.photos(
        "try",
        "return id of item 1 of (get selection)",
        "on error message",
        "return message",
        "end try",
    )


# -- without permission --------------------------------------------------------


def denied(folder: Path, check: Checks) -> None:
    """Automation of Photos is refused for the program that runs this."""
    try:
        guest.photos("count media items")
    except RuntimeError as exc:
        if "-1743" not in str(exc):
            raise
    else:
        raise guest.Blocked("a guest where Automation > Photos was answered with Don't Allow")
    bare = os.environ.get(MINIMAL_PYTHON)
    if not bare:
        raise guest.Blocked(f"{MINIMAL_PYTHON}, an environment without any extra")
    album = Album(folder)
    before = guest.originals()
    (original, *_) = sorted((LIBRARY / "originals").rglob("*.jpeg"))
    with ProgressDB(album.db) as db:
        result = ImageResult(
            file_path=str(original),
            file_name=original.name,
            source_type="photos_library",
            tags=["castle"],
            cleanup_class="delete",
        )
        db.mark_done(original, result)
        db.reconcile_events([{**_cluster("Denied", [], "2026-06-01"), "members": [str(original)]}])
    rows = images(album.db)
    data = ["--db", str(album.db)]
    with serve(FakeModel()) as model:
        fresh = folder / "fresh.db"
        done = guest.cli(
            [
                *("run", "--photos-library", str(LIBRARY), "--limit", "1", "--write-back"),
                *("--ollama-url", model.url, "--db", str(fresh), "--no-web"),
            ],
            folder,
        )
    check(
        "run --write-back names the refusal and counts it",
        "Not authorized to send Apple events to Photos" in done.stderr
        and re.search(r"Photos failures: +1\n", done.stderr)
        and done.returncode != 0,
        (done.returncode, done.stderr),
    )
    done = guest.cli(["events", "apply", "--photos-albums", *data], folder)
    check(
        "events apply exits 1 and names it", done.returncode == 1 and "-1743" in done.stderr, done
    )
    done = guest.cli(["cleanup-drift", "--prune-photos-missing", *data], folder)
    check("cleanup-drift says that it could not ask Photos", "probe degraded" in done.stderr, done)
    check("and deletes no row", images(album.db) == rows)
    # Without osxphotos it asks Photos for the names.
    done = guest.cli(["faces", "import-photos", *data], folder, bare)
    with ProgressDB(album.db) as db:
        persons = db.get_persons()
    check("import-photos exits 1 and makes no person", done.returncode == 1 and not persons, done)
    with dashboard(album.db, folder) as base:
        _start(base)
        job = _job(base)
        check("the Edit page reports the refusal", job["last_error"] == "automation_denied", job)
        quoted = urllib.parse.quote(str(original))
        _status, answer = _ask(base, "/review/api/open-in-photos?path=" + quoted, {})
        check("so does Open in Photos", answer.get("error") == "automation_denied", answer)
    check("the row of the photo is still there", images(album.db) == rows)
    check("the library is unchanged", guest.originals() == before)


def no_accessibility(folder: Path, check: Checks) -> None:
    """Photos may be automated, but its menus may not."""
    library = Library(folder, "access")
    (item,) = library.add(71)
    try:
        guest.osascript(
            'tell application "System Events" to tell process "Finder" to exists window 1'
        )
    except RuntimeError as exc:
        if "assistive access" not in str(exc):
            raise
    else:
        raise guest.Blocked("a terminal without the Accessibility permission")
    library.record(item, cleanup_class="delete")
    with dashboard(library.album.db, folder) as base:
        _start(base)
        job = _job(base)
    check("the Edit page names the permission", job["last_error"] == "accessibility_denied", job)
    check("the photo is still in Photos", item.name in guest.photos_items())
    check("its row is still in the database", _names(library) == {item.original.name})


SCENARIOS = (
    Scenario("write-back", ("issue 540",), write_back, "run --write-back, overwrite and append"),
    Scenario("ctrl-c", ("issue 540",), ctrl_c, "Ctrl-C while osascript writes into Photos"),
    Scenario("albums", ("CLI-28",), album_events, "events apply --photos-albums"),
    Scenario("edit", ("WEB-13",), edit, "delete, refusal, overlap, drift and prune on /edit"),
    Scenario(
        "edit-left-out", ("WEB-13",), edit_left_out, "/edit deletes no photo it only resembles"
    ),
    Scenario("edit-ids", ("WEB-13",), edit_ids, "/edit with an id of a copy or another library"),
    Scenario("edit-busy-mac", ("WEB-13",), edit_busy_mac, "/edit while Finder is used"),
    Scenario(
        "other-library", ("CLI-13",), other_library, "import-photos --library that cannot open"
    ),
    Scenario("open-in-photos", ("WEB-02",), open_in_photos, "Open in Photos on /review"),
    Scenario("denied", ("CLI-13", "WEB-13"), denied, "needs Automation > Photos refused"),
    Scenario("no-accessibility", ("WEB-13",), no_accessibility, "needs Accessibility refused"),
)
