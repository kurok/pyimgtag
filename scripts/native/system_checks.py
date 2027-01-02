"""Scenarios for the Trash, drives, launchd, faces, Vision and missing parts."""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import guest
from guest import LIBRARY, PREFIX, Blocked, Checks, Scenario
from photos_checks import Library
from PIL import Image, ImageDraw, ImageFont

from pyimgtag.applescript_writer import delete_from_photos
from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from tests.workflows.library_seed import (
    Album,
    FakeModel,
    hashes,
    images,
    rows,
    save_photo,
    serve,
    sha256,
)


def _record(db_path: Path, *paths: Path, **fields: object) -> None:
    with ProgressDB(db_path) as db:
        for path in paths:
            result = ImageResult(file_path=str(path), file_name=path.name, **fields)  # type: ignore[arg-type]
            db.mark_done(path, result)


def _run(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    if done.returncode:
        raise RuntimeError(f"{command[0]}: {done.stderr.strip()}")
    return done.stdout


# -- dedup resolve --delete ------------------------------------------------------


def trash(folder: Path, check: Checks) -> None:
    album = Album(folder)
    bin_ = Path.home() / ".Trash"
    token = f"{PREFIX}{time.time_ns()}"
    big = save_photo(album.photos / f"{token}-big.jpg", 1, scale=2)
    small = save_photo(album.photos / f"{token}-small.jpg", 1)
    _record(album.db, big, small)
    digest, before = sha256(small), hashes(album.photos)
    data = ["--db", str(album.db)]
    guest.cli(["dedup", "scan", *data], folder)

    preview = guest.cli(["dedup", "resolve", *data], folder)
    check("the preview names the smaller copy", small.name in preview.stdout, preview)
    refused = guest.cli(["dedup", "resolve", "--delete", *data], folder)
    check(
        "without --yes it refuses",
        refused.returncode == 2 and "--delete requires --yes" in refused.stderr,
        refused,
    )
    check("neither touched a file", hashes(album.photos) == before)
    bare = os.environ.get("PYIMGTAG_MINIMAL_PYTHON")
    if bare:
        refused = guest.cli(["dedup", "resolve", "--delete", "--yes", *data], folder, bare)
        check(
            "without the [dedup] extra it refuses and names it",
            refused.returncode == 1 and "pyimgtag[dedup]" in refused.stderr,
            refused,
        )
        check("and touches no file", hashes(album.photos) == before)

    done = guest.cli(["dedup", "resolve", "--delete", "--yes", *data], folder)
    check("with --yes it exits 0", done.returncode == 0, done)
    check("only the larger copy is left", list(hashes(album.photos)) == [big.name])
    trashed = bin_ / small.name
    check(
        "the copy is in the macOS Trash, byte for byte",
        trashed.exists() and sha256(trashed) == digest,
        trashed,
    )
    undo = guest.cli(["dedup", "undo", *data], folder)
    check("undo says to restore it by hand", "restored from there manually" in undo.stderr, undo)
    trashed.unlink(missing_ok=True)


# -- cleanup-drift ---------------------------------------------------------------


def _drift(db_path: Path, home: Path, *args: str) -> tuple[str, set[str]]:
    """Return what ``cleanup-drift`` said and the file names that are left."""
    done = guest.cli(["cleanup-drift", *args, "--db", str(db_path)], home)
    if done.returncode:
        raise RuntimeError(done.stderr)
    return done.stdout + done.stderr, set(images(db_path))


def drift(folder: Path, check: Checks) -> None:
    library = Library(folder, "drift")
    live, deleted = library.add(91, 92)
    library.record(live, deleted)
    db = library.album.db
    gone = save_photo(folder / "photos/gone.jpg", 93)
    save_photo(folder / "photos/other.jpg", 94)  # the folder is not empty
    _record(db, gone)
    gone.unlink()
    error = delete_from_photos(str(deleted.original))
    check("the test photo was deleted in Photos", error is None, error)
    check("its file is still in the library package", deleted.original.exists())

    everything = {live.original.name, deleted.original.name, gone.name}
    text, left = _drift(db, folder)
    check(
        "the real lookup finds one deleted photo and one lost file",
        "(disk_missing=1, photos_missing=1)" in text and "probe degraded" not in text,
        text,
    )
    check("the preview removes nothing", left == everything, left)
    text, left = _drift(db, folder, "--prune")
    check("--prune removes the lost file only", left == everything - {gone.name}, left)
    text, left = _drift(db, folder, "--prune-photos-missing")
    check("--prune-photos-missing keeps the live photo only", left == {live.original.name}, left)


def volume(folder: Path, check: Checks) -> None:
    album = Album(folder)
    name = f"{PREFIX}{time.time_ns() % 10**9}"
    image, mount = folder / "disk.dmg", Path("/Volumes") / name
    _run(
        *("/usr/bin/hdiutil", "create", "-quiet", "-size", "20m", "-fs", "APFS"),
        *("-volname", name, str(image)),
    )
    attach = ["/usr/bin/hdiutil", "attach", "-quiet", "-nobrowse", str(image)]
    _run(*attach)
    try:
        photos = [save_photo(mount / f"trip/{n}.jpg", n) for n in (1, 2, 3)]
        _record(album.db, *photos)
        names = {path.name for path in photos}
        photos[2].unlink()
        text, left = _drift(album.db, folder)
        check("attached: one file is missing", "disk_missing=1" in text and left == names, text)
        digests = hashes(mount / "trip")
        _run("/usr/bin/hdiutil", "detach", "-quiet", str(mount))

        text, left = _drift(album.db, folder, "--prune", "--prune-photos-missing")
        check("detached: no row is removed", left == names, text)
        check("detached: it says why", "3 row(s) kept: their folder is missing" in text, text)
        _run(*attach)
        text, left = _drift(album.db, folder, "--prune")
        check("attached again: only the missing file goes", left == names - {"3.jpg"}, text)
        check("the files on the volume are the same", hashes(mount / "trip") == digests)
    finally:
        if mount.is_mount():
            _run("/usr/bin/hdiutil", "detach", "-quiet", str(mount))


# -- watch as a service ----------------------------------------------------------

_LABEL = "com.pyimgtag.watch"


def _service_pid() -> int | None:
    """The pid of the service as launchd knows it."""
    done = subprocess.run(
        ["/bin/launchctl", "list", _LABEL], capture_output=True, text=True, check=False
    )
    found = re.search(r'"PID" = (\d+);', done.stdout)
    return int(found[1]) if found else None


def _loaded() -> bool:
    return not subprocess.run(
        ["/bin/launchctl", "list", _LABEL], capture_output=True, check=False
    ).returncode


def _until(holds: Callable[[], object], seconds: float = 90) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if holds():
            return True
        time.sleep(0.5)
    return False


def service(folder: Path, check: Checks) -> None:
    # launchd starts what is in the home directory of the account at login.
    home = Path.home()
    unit = home / "Library/LaunchAgents" / f"{_LABEL}.plist"
    log = home / "Library/Logs/pyimgtag-watch.log"
    if unit.exists() or _loaded():
        raise Blocked(f"a guest without an installed {_LABEL}")
    log.unlink(missing_ok=True)
    album = Album(folder)

    def tagged() -> set[str]:
        if not album.db.exists():
            return set()
        return {name for name, row in images(album.db).items() if row["status"] == "ok"}

    save_photo(album.photos / "1.jpg", 1)
    with serve(FakeModel()) as model:
        install = [*album.tag_args(model, "--interval", "1", command="watch"), "--install-service"]
        # The folder as somebody types it; launchd starts the service in /.
        install[install.index(str(album.photos))] = album.photos.name
        try:
            done = guest.cli(install, home, cwd=folder)
            check(
                "install exits 0 and writes the agent", done.returncode == 0 and unit.exists(), done
            )
            check("only the owner can read the agent", unit.stat().st_mode & 0o077 == 0)
            first = _service_pid()
            check("launchd runs it", first is not None)
            check(
                "it tags the photo that is there", _until(lambda: tagged() == {"1.jpg"}), _tail(log)
            )
            save_photo(album.photos / "2.jpg", 2)
            check("and a new one", _until(lambda: "2.jpg" in tagged()), _tail(log))

            before = unit.read_bytes()
            again = guest.cli(install, home, cwd=folder)
            check(
                "a second install is refused and changes nothing",
                again.returncode == 1 and "--force" in again.stderr and unit.read_bytes() == before,
                again,
            )
            check("the first service goes on", _service_pid() == first)

            pid = _service_pid()
            assert pid is not None and pid > 1  # noqa: S101 — never signal anything else
            os.kill(pid, signal.SIGKILL)
            check(
                "launchd starts it again after it was killed",
                _until(lambda: _service_pid() not in (None, first)),
            )
            save_photo(album.photos / "3.jpg", 3)
            check("which takes over the old lock", _until(lambda: "3.jpg" in tagged()), _tail(log))
            check("no photo was tagged twice", set(model.calls.values()) == {1}, model.calls)

            forced = guest.cli([*install, "--force", "--limit", "5"], home, cwd=folder)
            with unit.open("rb") as file:
                arguments = plistlib.load(file)["ProgramArguments"]
            check(
                "--force replaces the agent",
                forced.returncode == 0 and arguments[-2:] == ["--limit", "5"],
                (forced, arguments),
            )
            check("and the new one runs", _until(lambda: _service_pid() is not None), _tail(log))
            last = _service_pid()
        finally:
            removed = guest.cli(["watch", "--uninstall-service"], home)
        check("uninstall exits 0", removed.returncode == 0, removed)
        check("the agent is gone", not unit.exists() and not _loaded())
        check("its process is gone", _until(lambda: not _alive(last), 30), last)
        repeat = guest.cli(["watch", "--uninstall-service"], home)
        check("a second uninstall is harmless", repeat.returncode == 0, repeat)
        log.unlink(missing_ok=True)


def _alive(pid: int | None) -> bool:
    return pid is not None and bool(
        subprocess.run(["/bin/ps", "-p", str(pid)], capture_output=True, check=False).stdout.count(
            b"\n"
        )
        > 1
    )


def _tail(log: Path) -> str:
    return log.read_text(errors="replace")[-1500:] if log.exists() else "no log"


# -- faces -----------------------------------------------------------------------


def _faces() -> dict[str, list[Path]]:
    """Person -> test pictures, from the folder in PYIMGTAG_FACES."""
    folder = os.environ.get("PYIMGTAG_FACES")
    if not folder:
        raise Blocked("PYIMGTAG_FACES, a folder with pictures named native-<person>-<number>.jpg")
    found: dict[str, list[Path]] = {}
    for path in sorted(Path(folder).glob(f"{PREFIX}*-*.jpg")):
        found.setdefault(path.stem.removeprefix(PREFIX).rsplit("-", 1)[0], []).append(path)
    return found


def _people(db_path: Path) -> dict[str, set[str]]:
    """Name of every person in the database -> the files with their face."""
    found: dict[str, set[str]] = {}
    for row in rows(
        db_path,
        "SELECT p.id AS person_id, p.label, f.image_path FROM persons p"
        " LEFT JOIN faces f ON f.person_id = p.id",
    ):
        members = found.setdefault(row["label"] or f"#{row['person_id']}", set())
        if row["image_path"]:
            members.add(Path(row["image_path"]).name)
    return found


def _cropped(path: Path) -> Image.Image:
    """Cut the picture down to the face, as Photos does for a tile."""
    import face_recognition  # the [face] extra, as in the product

    ((top, right, bottom, left), *_) = face_recognition.face_locations(
        face_recognition.load_image_file(path)
    )
    margin = (bottom - top) // 2
    with Image.open(path) as picture:
        return picture.crop((left - margin, top - margin, right + margin, bottom + margin))


def _people_grid(path: Path, tiles: list[tuple[Path, str]]) -> Path:
    """Draw the People page with one row, the name over the lower left of each tile."""
    size, gap = 1080, 180
    grid = Image.new("RGB", (gap + len(tiles) * (size + gap), 2 * size), "white")
    draw = ImageDraw.Draw(grid)
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 102)
    for index, (face, name) in enumerate(tiles):
        left = gap + index * (size + gap)
        grid.paste(_cropped(face).resize((size, size)), (left, gap))
        draw.rectangle((left, gap + size - 170, left + size, gap + size), fill=(40, 40, 40))
        draw.text((left + 60, gap + size - 85), name, "white", font, anchor="lm")
    grid.save(path)
    return path


#: Makes the product use the other text recognizer of Vision.
_FAST_VISION = """import Vision
Vision.VNRequestTextRecognitionLevelAccurate = Vision.VNRequestTextRecognitionLevelFast
"""


def _reads_text(grid: Path) -> bool:
    """Whether Vision works at the level that pyimgtag asks for.

    It fails for every program in a virtual Mac with macOS 27.2, without a reason.
    """
    from pyimgtag.face.ocr import OcrUnavailableError, recognize_text

    try:
        return bool(recognize_text(grid))
    except OcrUnavailableError:
        return False


def capture_names(folder: Path, check: Checks) -> None:
    faces = _faces()
    album = Album(folder)
    for person in ("alice", "bo"):
        for path in faces[person]:
            shutil.copy(path, album.photos)
    data = ["--db", str(album.db)]
    guest.cli(["faces", "scan", "--input-dir", str(album.photos), "--no-web", *data], folder)
    guest.cli(["faces", "cluster", *data], folder)
    clusters = _people(album.db)
    members = {person: {path.name for path in faces[person]} for person in ("alice", "bo")}
    check("there are two clusters without a name", len(clusters) == 2, clusters)
    before = hashes(album.photos)
    accurate = _reads_text(_people_grid(folder / "probe.png", [(faces["bo"][0], "Bo Nilsson")]))
    env = {}
    if not accurate:
        print("  note: Vision cannot read at its accurate level here, the fast level is used")
        (folder / "fast").mkdir()
        (folder / "fast/sitecustomize.py").write_text(_FAST_VISION)
        env["PYTHONPATH"] = f"{folder / 'fast'}{os.pathsep}{guest.ROOT / 'src'}"

    def capture(grid: Path, *args: str) -> subprocess.CompletedProcess[str]:
        command = ["faces", "capture-names", "--screenshot", str(grid), *args, *data]
        return guest.cli(command, folder, **env)

    alice, bo, stranger = (faces[name][0] for name in ("alice", "bo", "stranger"))
    strangers = _people_grid(folder / "strangers.png", [(stranger, "Carol Dias")])
    done = capture(strangers, "--apply")
    check(
        "a person who is in no photo gives no name",
        done.returncode == 0 and "Carol Dias" in done.stderr and _people(album.db) == clusters,
        done,
    )
    grid = _people_grid(
        folder / "people.png",
        [(stranger, "Carol Dias"), (alice, "Alice Marques"), (bo, "Bo Nilsson")],
    )
    done = capture(grid, "--apply", "--threshold", "0.0001")
    check("a match that is not good enough is not applied", _people(album.db) == clusters, done)
    done = capture(grid)
    check(
        "the preview reads the three names and writes none",
        all(n in done.stderr for n in ("Alice Marques", "Bo Nilsson", "Carol Dias"))
        and _people(album.db) == clusters,
        done,
    )
    done = capture(grid, "--apply")
    named = {"Alice Marques": members["alice"], "Bo Nilsson": members["bo"]}
    check("--apply gives each cluster its name", _people(album.db) == named, _people(album.db))
    done = capture(grid, "--apply")
    check("a repeat changes nothing", _people(album.db) == named, done)
    blank = folder / "blank.png"
    Image.new("RGB", (800, 600), "white").save(blank)
    done = capture(blank, "--apply")
    check("an empty picture is an error", done.returncode == 1, done)
    check("the photos are unchanged", hashes(album.photos) == before)
    if not accurate:
        raise Blocked("a Mac where Vision reads at its accurate level; this was the fast level")


def import_people(folder: Path, check: Checks) -> None:
    """Needs the persons of docs/testing/LOCAL-TESTING.md, named by hand in Photos."""
    import osxphotos  # the [photos-db] extra, as in the product

    wanted = {"Alice Marques": "alice", "Bo Nilsson": "bo"}
    named: dict[str, set[str]] = {}
    for photo in osxphotos.PhotosDB(dbfile=str(LIBRARY)).photos():
        for name in photo.persons:
            named.setdefault(name, set()).add(photo.uuid)
    if not set(wanted) <= set(named):
        raise Blocked(f"a library where somebody named {' and '.join(wanted)}, not {sorted(named)}")
    known = {item.uuid: item.name for item in guest.photos_items().values()}
    expected = {
        name: {known[uuid] for uuid in uuids if uuid in known}
        for name, uuids in named.items()
        if name in wanted
    }
    album = Album(folder)
    data = ["--db", str(album.db)]
    nobody = guest.cli(["faces", "import-photos", "--library", str(LIBRARY), *data], folder)
    check("before a scan it imports the names and no face", nobody.returncode == 0, nobody)
    check("no face is matched", all(not files for files in _people(album.db).values()))

    scan = ["faces", "scan", "--photos-library", str(LIBRARY), "--no-web", *data]
    guest.cli(scan, folder)
    done = guest.cli(["faces", "import-photos", "--library", str(LIBRARY), *data], folder)
    people = {
        name: {known.get(Path(file).stem, file) for file in files}
        for name, files in _people(album.db).items()
    }
    check("import exits 0", done.returncode == 0, done)
    check(
        "each person has a face in the photos that carry the name, and in no other",
        all(people.get(name) and people[name] <= expected[name] for name in wanted),
        (people, expected),
    )
    check(
        "a photo with one face is never left out",
        all(
            {file for file in expected[name] if f"-{wanted[name]}-" in file}
            <= people.get(name, set())
            for name in wanted
        ),
        (people, expected),
    )
    group = rows(
        album.db,
        "SELECT p.label FROM faces f JOIN persons p ON p.id = f.person_id"
        " WHERE f.image_path LIKE ? ORDER BY f.bbox_x",
        f"%{next(uuid for uuid, name in known.items() if '-group-' in name)}%",
    )
    check(
        "in the group photo each name is at the right face",
        [row["label"] for row in group] == ["Alice Marques", "Bo Nilsson"],
        group,
    )
    guest.cli(["faces", "import-photos", "--library", str(LIBRARY), *data], folder)
    again = {
        name: {known.get(Path(file).stem, file) for file in files}
        for name, files in _people(album.db).items()
    }
    check("a repeat changes nothing", again == people, again)


# -- missing parts -----------------------------------------------------------------


def missing_parts(folder: Path, check: Checks) -> None:
    bare = os.environ.get("PYIMGTAG_MINIMAL_PYTHON")
    faces_only = os.environ.get("PYIMGTAG_FACE_PYTHON")
    if not bare or not faces_only:
        raise Blocked(
            "PYIMGTAG_MINIMAL_PYTHON without any extra and PYIMGTAG_FACE_PYTHON with [face] only"
        )
    album = Album(folder)
    photo = save_photo(album.photos / "1.jpg", 1)
    before = hashes(album.photos)
    data = ["--db", str(album.db)]
    no_tools = {"PATH": "/usr/bin:/bin"}

    def refused(claim: str, python: str, words: str, *args: str) -> None:
        done = guest.cli([*args], folder, python, **no_tools)
        check(
            claim,
            done.returncode != 0 and words in done.stderr and "Traceback" not in done.stderr,
            (done.returncode, done.stdout, done.stderr),
        )

    with serve(FakeModel()) as model:
        tag = album.tag_args(model)
        done = guest.cli(tag, folder, bare, **no_tools)
        check("run works without any extra", done.returncode == 0, done.stderr)
        refused(
            "run --write-exif needs exiftool", bare, "exiftool", *tag, "--no-cache", "--write-exif"
        )
    scan = ("faces", "scan", "--input-dir", str(album.photos), "--no-web", *data)
    refused("faces scan names the [face] extra", bare, "[face]", *scan)
    shot = ("faces", "capture-names", "--screenshot", str(photo), *data)
    refused("capture-names names the [face] extra", bare, "[face]", *shot)
    grid = _people_grid(folder / "grid.png", [(_faces()["alice"][0], "Alice Marques")])
    shot = ("faces", "capture-names", "--screenshot", str(grid), *data)
    refused("capture-names names the [ocr] extra", faces_only, "[ocr]", *shot)
    refused("review names the [review] extra", bare, "[review]", "review", "--no-browser", *data)
    check("no photo changed", hashes(album.photos) == before)


def no_screen(folder: Path, check: Checks) -> None:
    """Screen Recording is refused for the program that runs this."""
    import Quartz  # the [ocr] extra, as in the product

    if Quartz.CGPreflightScreenCaptureAccess():
        raise Blocked("a terminal without the Screen Recording permission")
    album = Album(folder)
    with ProgressDB(album.db) as db:
        db.create_person(label="", confirmed=False, source="auto", trusted=False)
    people, shot = _people(album.db), folder / "shot.png"
    done = guest.cli(
        [
            *("faces", "capture-names", "--live", "--apply"),
            *("--save-screenshot", str(shot), "--db", str(album.db)),
        ],
        folder,
    )
    check("capture-names --live exits 1", done.returncode == 1, done)
    check("it names the permission", "Screen Recording" in done.stderr, done.stderr)
    check("no name was applied", _people(album.db) == people)
    check("no picture was kept", not shot.exists())


SCENARIOS = (
    Scenario("trash", ("CLI-38",), trash, "dedup resolve --delete and the macOS Trash"),
    Scenario("drift", ("CLI-07",), drift, "cleanup-drift with the real Photos lookup"),
    Scenario("volume", ("CLI-07",), volume, "cleanup-drift while a volume is detached"),
    Scenario("service", ("CLI-03",), service, "watch as a launchd agent"),
    Scenario("capture-names", ("CLI-15",), capture_names, "Vision OCR; needs PYIMGTAG_FACES"),
    Scenario("import-people", ("CLI-13",), import_people, "needs two people named in Photos"),
    Scenario("missing-parts", ("issue 540",), missing_parts, "needs two smaller environments"),
    Scenario("no-screen", ("CLI-15",), no_screen, "needs Screen Recording refused"),
)
