"""CLI-36 to CLI-39: ``dedup scan``, ``list``, ``resolve`` and ``undo`` on real files.

Every command is the real CLI in a child process. The OS trash is used on Linux
only, where the temporary home of the child process holds it.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import subprocess  # nosec B404 — types only
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import imagehash
import pytest
from PIL import Image

from pyimgtag.main import main
from pyimgtag.models import ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import run_cli
from tests.workflows.library_seed import (
    Album,
    FakeModel,
    expect,
    hashes,
    images,
    picture,
    rows,
    save_photo,
    serve,
    sha256,
)

Result = subprocess.CompletedProcess[str]


class Library:
    """A folder of photos, its database and the ``dedup`` command for both."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.photos = home / "photos"
        self.quarantine = home / "quarantine"
        self.db = home / "progress.db"

    def add(self, name: str, number: int, **options: object) -> Path:
        path = save_photo(self.photos / name, number, **options)  # type: ignore[arg-type]
        self.record(path)
        return path

    def record(self, path: Path) -> None:
        """Store *path* the way a finished ``run`` does."""
        with ProgressDB(self.db) as db:
            db.mark_done(
                path, ImageResult(file_path=str(path), file_name=path.name, tags=["castle"])
            )

    def dedup(self, *args: str, env: dict[str, str] | None = None) -> Result:
        return run_cli("dedup", *args, "--db", str(self.db), home=self.home, env=env)

    def scan(self, *args: str) -> Result:
        result = self.dedup("scan", *args)
        assert result.returncode == 0, result.stderr
        return result

    def groups(self, *args: str) -> list[dict]:
        result = self.dedup("list", "--format", "json", *args)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)["groups"]

    def plan(self) -> list[set[str]]:
        """The file names of every unresolved group."""
        return [{Path(m["file_path"]).name for m in g["members"]} for g in self.groups()]

    def move(self, *args: str) -> Result:
        return self.dedup("resolve", "--move-to", str(self.quarantine), *args)

    def delete(self, *args: str, trash: str | None = None) -> Result:
        """``resolve --delete --yes`` with *trash* as the code of ``send2trash``."""
        stub = self.home / "stub"
        stub.mkdir(exist_ok=True)
        folder = self.home / "trash"
        folder.mkdir(exist_ok=True)
        if trash is None:
            trash = f"import shutil\ndef send2trash(path):\n    shutil.move(path, {str(folder)!r})"
        (stub / "send2trash.py").write_text(trash, encoding="utf-8")
        source = Path(__file__).resolve().parents[2] / "src"
        return self.dedup(
            *("resolve", "--delete", "--yes", *args),
            env={"PYTHONPATH": f"{stub}{os.pathsep}{source}"},
        )

    def remove(self, how: str, *args: str) -> Result:
        return self.move(*args) if how == "move" else self.delete(*args)

    def records(self) -> list[dict]:
        """Everything the database knows about groups and what was done to them."""
        return [
            *rows(self.db, "SELECT * FROM dedup_groups ORDER BY id"),
            *rows(self.db, "SELECT * FROM dedup_members ORDER BY group_id, file_path"),
        ]


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path)


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with serve(FakeModel()) as served:
        yield served


@pytest.fixture
def pair(library: Library) -> Library:
    """``big.jpg`` and its smaller copy, scanned: big is the one to keep."""
    library.add("big.jpg", 1, scale=2)
    library.add("small.jpg", 1)
    library.scan()
    return library


# --- scan ------------------------------------------------------------------


@pytest.mark.workflow("CLI-36", case="success", kind="real")
def test_scan_groups_duplicates_within_the_threshold(library: Library) -> None:
    library.add("castle.jpg", 1, scale=2)
    library.add("copies/castle.jpg", 1)
    library.add("copies/castle.png", 1)
    library.add("beach.jpg", 2)
    near = library.add("burst-1.jpg", 3)
    other = library.photos / "burst-2.jpg"
    with Image.open(near) as image:
        # A second frame of the scene: the left part of the view has changed.
        image.paste("white", (0, 40, 45, 110))
        image.save(other, quality=90)
    library.record(other)
    with Image.open(near) as one, Image.open(other) as two:
        distance = imagehash.phash(one) - imagehash.phash(two)
    assert 5 < distance <= 16, "the fixture needs a near miss of the default threshold"

    default = library.scan()
    assert "Hashed 6 image(s)" in default.stdout
    (group,) = library.groups()
    assert group["kind"] == "duplicate"
    members = {
        Path(m["file_path"]).relative_to(library.photos).as_posix() for m in group["members"]
    }
    assert members == {"castle.jpg", "copies/castle.jpg", "copies/castle.png"}

    library.scan("--threshold", str(distance - 1))
    assert len(library.groups()) == 1
    library.scan("--threshold", str(distance))
    assert {g["kind"]: g["count"] for g in library.groups()} == {"duplicate": 3, "burst": 2}


@pytest.mark.workflow("CLI-36", case="safety", kind="real")
@pytest.mark.parametrize("tagged_again", [False, True])
def test_scan_hashes_a_replaced_photo_again(pair: Library, tagged_again: bool) -> None:
    """A stale hash would offer a unique photo for deletion."""
    replaced = save_photo(pair.photos / "small.jpg", 2, scale=1.5)
    if tagged_again:
        pair.record(replaced)
    before = hashes(pair.photos)

    pair.scan()

    assert pair.plan() == []
    pair.scan("--rehash")
    assert pair.plan() == []
    assert hashes(pair.photos) == before


@pytest.mark.workflow("CLI-36", case="safety", kind="real")
def test_scan_leaves_out_what_it_cannot_compare(library: Library) -> None:
    library.add("castle.jpg", 1)
    library.add("beach.jpg", 2)
    library.add("gone.jpg", 1).unlink()
    (library.photos / "broken.jpg").write_bytes(b"\xff\xd8 not a picture")
    library.record(library.photos / "broken.jpg")
    before = hashes(library.photos)

    result = library.scan()

    assert "Skipped 1 row(s) whose file is missing from disk." in result.stdout
    assert "Skipped 1 row(s) that could not be decoded." in result.stdout
    assert library.plan() == []
    assert hashes(library.photos) == before


# --- list ------------------------------------------------------------------


@pytest.mark.workflow("CLI-37", case="success", kind="real")
def test_list_shows_the_keepers_and_hides_resolved_groups(library: Library) -> None:
    library.add("a-small.jpg", 1)
    library.add("a-big.jpg", 1, scale=2)
    library.add("b-plain.jpg", 2, scale=2)
    rated = library.add("b-rated.jpg", 2)
    with ProgressDB(library.db) as db:
        db.save_judge_result(
            JudgeResult(
                file_path=str(rated),
                file_name=rated.name,
                scores=JudgeScores(score=9),
                weighted_score=9,
                core_score=9,
                visible_score=9,
            )
        )
    library.scan()

    def keepers(*args: str) -> dict[int, str]:
        return {g["id"]: Path(g["best_path"]).name for g in library.groups(*args)}

    assert list(keepers().values()) == ["a-big.jpg", "b-rated.jpg"]
    by_size = keepers("--prefer", "resolution")
    assert list(by_size.values()) == ["a-big.jpg", "b-plain.jpg"]
    small = library.photos / "a-small.jpg"
    first, second = library.groups()
    assert first["reclaimable_bytes"] == small.stat().st_size

    expect(library.move("--group", str(first["id"])))
    assert list(keepers()) == [second["id"]]
    assert list(keepers("--include-resolved")) == [first["id"], second["id"]]
    table = library.dedup("list", "--include-resolved").stdout
    assert f"{library.photos / 'a-big.jpg'} (resolved)" in table


@pytest.mark.workflow("CLI-37", case="safety", kind="real")
def test_list_changes_nothing(pair: Library) -> None:
    files, records, stored = hashes(pair.photos), pair.records(), images(pair.db)
    for args in ([], ["--include-resolved"], ["--prefer", "size"], ["--format", "json"]):
        expect(pair.dedup("list", *args))
    expect(pair.dedup("list", "--prefer", "beauty"), 2)
    assert (hashes(pair.photos), pair.records(), images(pair.db)) == (files, records, stored)


# --- resolve ---------------------------------------------------------------


@pytest.mark.workflow("CLI-38", case="success", kind="real")
def test_resolve_previews_and_then_moves_the_copy(pair: Library) -> None:
    files, records = hashes(pair.photos), pair.records()
    for args in (
        [],
        ["--move-to", str(pair.quarantine), "--dry-run"],
        ["--delete", "--yes", "--dry-run"],
    ):
        preview = pair.dedup("resolve", *args)
        assert preview.returncode == 0, preview.stderr
        assert f"[plan]   keep {pair.photos / 'big.jpg'}" in preview.stdout
        assert "Nothing was changed." in preview.stdout
    assert (hashes(pair.photos), pair.records()) == (files, records)
    assert not pair.quarantine.exists()

    moved = pair.move()

    assert moved.returncode == 0, moved.stderr
    assert hashes(pair.photos) == {"big.jpg": files["big.jpg"]}
    assert list(hashes(pair.quarantine).values()) == [files["small.jpg"]]
    assert pair.plan() == []


@pytest.mark.workflow("CLI-38", case="success", kind="real")
@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="elsewhere the trash belongs to the person who runs the tests",
)
def test_resolve_delete_uses_the_os_trash(pair: Library) -> None:
    pytest.importorskip("send2trash", reason="needs the [dedup] extra")
    digest = sha256(pair.photos / "small.jpg")

    result = pair.dedup("resolve", "--delete", "--yes", env={"XDG_DATA_HOME": str(pair.home / "x")})

    assert result.returncode == 0, result.stderr
    assert list(hashes(pair.photos)) == ["big.jpg"]
    trashed = hashes(pair.home / "x" / "Trash" / "files")
    assert trashed == {"small.jpg": digest}
    undo = pair.dedup("undo")
    assert "must be restored from there manually" in undo.stderr
    assert list(hashes(pair.photos)) == ["big.jpg"]


BROKEN_TRASH = [
    pytest.param(None, 2, "--delete requires --yes", id="not-confirmed"),
    pytest.param("raise ImportError('no')", 1, "pyimgtag[dedup]", id="not-installed"),
    pytest.param(
        "def send2trash(path):\n    raise PermissionError('trash is full')",
        1,
        "trash failed: trash is full",
        id="refuses",
    ),
]


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
@pytest.mark.parametrize(("module", "code", "message"), BROKEN_TRASH)
def test_resolve_delete_refuses_without_confirmation_or_trash(
    pair: Library, module: str | None, code: int, message: str
) -> None:
    files, records = hashes(pair.photos), pair.records()

    if module is None:
        result = pair.dedup("resolve", "--delete")
    else:
        result = pair.delete(trash=module)

    assert result.returncode == code
    assert message in result.stderr
    assert (hashes(pair.photos), pair.records()) == (files, records)


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
@pytest.mark.parametrize("damage", ["deleted", "truncated", "replaced"])
def test_resolve_never_removes_the_last_good_copy(pair: Library, damage: str) -> None:
    """The copy to keep was fine when it was scanned, and is not any more."""
    keeper, good = pair.photos / "big.jpg", pair.photos / "small.jpg"
    digest = sha256(good)
    if damage == "deleted":
        keeper.unlink()
    elif damage == "truncated":
        keeper.write_bytes(keeper.read_bytes()[:2000])
    else:
        save_photo(keeper, 2, scale=2)

    result = pair.move()

    assert sha256(good) == digest, result.stdout + result.stderr
    assert result.returncode == 1
    assert hashes(pair.quarantine) == {}


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_resolve_keeps_a_photo_that_was_replaced_after_the_scan(pair: Library) -> None:
    unique = save_photo(pair.photos / "small.jpg", 2)
    digest = sha256(unique)

    result = pair.move()

    assert result.returncode == 1
    assert "changed since the scan" in result.stderr
    assert sha256(unique) == digest


def assert_kept(library: Library, how: str, *args: str) -> None:
    """Nothing may go, and the command must say so."""
    before = hashes(library.photos)
    result = library.remove(how, *args)
    assert hashes(library.photos) == before, result.stdout + result.stderr
    assert result.returncode == 1, result.stdout + result.stderr
    assert "dedup scan" in result.stderr


HOW = pytest.mark.parametrize("how", ["move", "delete"])
REPLACED = pytest.mark.parametrize("replaced", ["small.jpg", "big.jpg"])


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
@HOW
@REPLACED
def test_resolve_keeps_both_when_a_run_recorded_the_replaced_photo(
    pair: Library, model: FakeModel, replaced: str, how: str
) -> None:
    """``run --dedup`` stores the new hash, but the plan is still the old one."""
    save_photo(pair.photos / replaced, 2, scale=2)
    tagged = Album(pair.home).tag(model, "--dedup")
    assert tagged.returncode == 0, tagged.stderr

    assert_kept(pair, how)
    pair.scan()
    assert pair.plan() == []


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
@HOW
@REPLACED
def test_resolve_keeps_both_when_a_scan_stopped_before_the_new_plan(
    pair: Library, monkeypatch: pytest.MonkeyPatch, replaced: str, how: str
) -> None:
    save_photo(pair.photos / replaced, 2, scale=2)

    def stop(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(ProgressDB, "replace_unresolved_dedup_groups", stop)
        with pytest.raises(KeyboardInterrupt):
            main(["dedup", "scan", "--db", str(pair.db)])

    assert_kept(pair, how)


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
def test_resolve_goes_on_after_a_stop_without_taking_a_replaced_photo(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A group that was started is not planned again, whatever a scan finds."""
    library.add("a.jpg", 1, scale=2)
    library.add("b.jpg", 1, scale=1.5)
    library.add("c.jpg", 1)
    library.scan()
    moves: list[object] = []

    def second_stops(source: str, target: Path, **_kwargs: object) -> None:
        moves.append(source)
        if len(moves) == 2:
            raise KeyboardInterrupt
        target.parent.mkdir(parents=True)
        os.rename(source, target)

    with monkeypatch.context() as patched:
        patched.setattr("pyimgtag.commands.dedup.safe_move", second_stops)
        with pytest.raises(KeyboardInterrupt):
            main(
                ["dedup", "resolve", "--move-to", str(library.quarantine), "--db", str(library.db)]
            )
    assert sorted(hashes(library.photos)) == ["a.jpg", "c.jpg"]
    save_photo(library.photos / "c.jpg", 2)
    library.scan()
    before = hashes(library.photos)

    again = library.move()

    assert hashes(library.photos) == before, again.stdout
    # The move of c was recorded and not done, and now c is another picture.
    (group,) = library.groups("--include-resolved")
    expect(library.dedup("undo"), 1)
    forget = ("--group", str(group["id"]), "--forget-missing")
    expect(library.dedup("undo", *forget))
    assert sorted(hashes(library.photos)) == ["a.jpg", "b.jpg", "c.jpg"]


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
@HOW
@pytest.mark.parametrize("bridge", ["as scanned", "replaced"])
def test_resolve_follows_a_chain_of_near_copies(library: Library, how: str, bridge: str) -> None:
    """a is like b and b is like c, but a and c are not alike by themselves."""
    library.photos.mkdir()
    for age, (name, width) in enumerate({"a.png": 0, "b.png": 10, "c.png": 20}.items()):
        frame = picture(3)
        if width:
            frame.paste("white", (0, 40, width, 110))
        frame.save(library.photos / name)
        os.utime(library.photos / name, (1_000_000 + age, 1_000_000 + age))
        library.record(library.photos / name)
    library.scan()
    assert library.plan() == [{"a.png", "b.png", "c.png"}]
    oldest = ("--prefer", "mtime")
    if bridge == "replaced":
        picture(2).save(library.photos / "b.png")
        assert_kept(library, how, *oldest)
        return

    result = library.remove(how, *oldest)

    assert result.returncode == 0, result.stderr
    assert list(hashes(library.photos)) == ["a.png"]


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_resolve_keeps_both_when_the_better_copy_became_a_small_one(pair: Library) -> None:
    """Still the same picture, but not any more the one worth keeping."""
    save_photo(pair.photos / "big.jpg", 1, scale=0.5)
    assert_kept(pair, "move")


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_resolve_does_not_tag_a_replaced_photos_original(library: Library) -> None:
    """The tag says "this is a duplicate", and that is no longer true."""
    library.add("big.jpg", 1, scale=2)
    original = library.add("Test.photoslibrary/originals/small.jpg", 1)
    library.scan()
    save_photo(original, 2)

    result = library.move()

    assert result.returncode == 1, result.stdout
    assert f"left in place: {original}" in result.stderr
    assert not any(record.get("action") for record in library.records())


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_a_photos_original_in_icloud_keeps_its_group_open(pair: Library) -> None:
    """It went away after the scan. The other copy is moved all the same."""
    original = pair.add("Test.photoslibrary/originals/small.jpg", 1)
    pair.scan()
    offloaded = original.rename(pair.home / "offloaded.jpg")

    first = pair.move()
    again = pair.move()

    for result in (first, again):
        assert result.returncode == 1, result.stdout
        assert "may be only in iCloud. Download the original in Photos" in result.stderr
    assert list(hashes(pair.photos)) == ["big.jpg"]
    assert len(pair.groups()) == 1
    offloaded.rename(original)
    downloaded = pair.move()
    assert downloaded.returncode == 0, downloaded.stderr
    assert pair.groups() == []
    assert sorted(r["action"] for r in pair.records() if r.get("action")) == ["move", "tag"]


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_resolve_needs_the_dimensions_of_every_copy(pair: Library) -> None:
    with sqlite3.connect(pair.db) as connection:
        connection.execute(
            "UPDATE processed_images SET width = NULL WHERE file_path LIKE '%big.jpg'"
        )
    connection.close()
    assert_kept(pair, "move")
    pair.scan()
    expect(pair.move())
    assert list(hashes(pair.photos)) == ["big.jpg"]


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
@pytest.mark.parametrize(
    "options",
    [
        pytest.param(["--dedup"], id="dedup"),
        pytest.param(
            ["--resume-from-db", "--write-exif"],
            id="write-exif",
            marks=pytest.mark.skipif(shutil.which("exiftool") is None, reason="needs exiftool"),
        ),
    ],
)
def test_a_run_does_not_make_the_better_copy_look_worse(
    library: Library, model: FakeModel, options: list[str]
) -> None:
    best = library.add("orig/a.jpg", 1, scale=2)
    library.add("small/a.jpg", 1)
    library.scan()
    if "--dedup" in options:
        os.utime(best, (2_000_000_000, 2_000_000_000))
    album = Album(library.home)
    album.photos = best.parent
    tagged = album.tag(model, *options)
    assert tagged.returncode == 0, tagged.stderr

    result = library.move()

    assert result.returncode == 0, result.stderr
    assert list(hashes(library.photos)) == ["orig/a.jpg"]


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_resolve_accepts_a_copy_whose_metadata_was_edited(pair: Library) -> None:
    """Another size and date, but the same picture: still a duplicate."""
    with Image.open(pair.photos / "small.jpg") as image:
        exif = image.getexif()
        exif[0x010E] = "a caption"
        image.save(pair.photos / "small.jpg", quality="keep", exif=exif)
    expect(pair.move())
    assert list(hashes(pair.photos)) == ["big.jpg"]


@pytest.mark.workflow("CLI-38", case="safety", kind="real")
def test_a_link_is_not_a_copy(library: Library) -> None:
    """Keeping the link and removing its target would leave no picture at all."""
    real = library.add("real.jpg", 1)
    alias = library.photos / "alias.jpg"
    try:
        alias.symlink_to(real)
    except OSError as exc:
        pytest.skip(f"this system cannot create symbolic links here: {exc}")
    library.record(alias)
    digest = sha256(real)
    library.scan()
    assert library.plan() == []

    # A plan made before the scan knew about links.
    with ProgressDB(library.db) as db:
        db.replace_unresolved_dedup_groups([("duplicate", [str(alias), str(real)])], 5)
    result = library.move()

    assert sha256(alias) == sha256(real) == digest, result.stdout
    assert hashes(library.quarantine) == {}


@pytest.fixture
def other_file_system(tmp_path: Path) -> Iterator[Path]:
    shared = Path("/dev/shm")  # nosec B108 — a second file system, used through mkdtemp
    if not os.access(shared, os.W_OK) or shared.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("needs a second writable file system at /dev/shm")
    folder = Path(tempfile.mkdtemp(prefix="pyimgtag-", dir=shared))
    yield folder
    shutil.rmtree(folder)


@pytest.mark.workflow("CLI-38", case="success", kind="real")
@pytest.mark.workflow("CLI-39", case="success", kind="real")
def test_the_quarantine_can_be_on_another_file_system(
    pair: Library, other_file_system: Path
) -> None:
    before = hashes(pair.photos)
    modified = (pair.photos / "small.jpg").stat().st_mtime
    pair.quarantine = other_file_system

    expect(pair.move())
    assert list(hashes(pair.photos)) == ["big.jpg"]
    assert list(hashes(other_file_system).values()) == [before["small.jpg"]]

    expect(pair.dedup("undo"))
    assert hashes(pair.photos) == before
    assert (pair.photos / "small.jpg").stat().st_mtime == pytest.approx(modified, abs=1e-3)
    assert hashes(other_file_system) == {}


@pytest.mark.workflow("CLI-38", case="safety", kind="simulated")
def test_a_disk_that_fills_up_during_the_move_loses_nothing(
    pair: Library, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The other file system and the full disk are simulated in this process."""
    before, records = hashes(pair.photos), pair.records()

    def rename(_source: object, target: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link", str(target))

    def copy_half(source: str | Path, target: str | Path) -> None:
        data = Path(source).read_bytes()
        Path(target).write_bytes(data[: len(data) // 2])
        raise OSError(errno.ENOSPC, "No space left on device", str(target))

    with monkeypatch.context() as patched:
        patched.setattr("pyimgtag.dedup_groups.os.rename", rename)
        patched.setattr("pyimgtag.dedup_groups.shutil.copy2", copy_half)
        code = main(["dedup", "resolve", "--move-to", str(pair.quarantine), "--db", str(pair.db)])

    assert code == 1
    assert "No space left on device" in capsys.readouterr().err
    assert hashes(pair.photos) == before
    assert hashes(pair.quarantine) == {}
    assert pair.records() == records
    expect(pair.move())


# --- undo ------------------------------------------------------------------


@pytest.mark.workflow("CLI-39", case="success", kind="real")
def test_undo_restores_every_byte_and_the_plan(pair: Library) -> None:
    pair.add("beach.jpg", 2)
    pair.add("more/beach.jpg", 2)
    pair.scan()
    before, plan = hashes(pair.photos), pair.plan()
    times = {name: (pair.photos / name).stat().st_mtime_ns for name in before}
    expect(pair.move())
    assert len(hashes(pair.photos)) == 2

    undo = pair.dedup("undo")

    assert undo.returncode == 0, undo.stderr
    assert "Restored 2 file(s)" in undo.stdout
    assert hashes(pair.photos) == before
    assert {name: (pair.photos / name).stat().st_mtime_ns for name in before} == times
    assert hashes(pair.quarantine) == {}
    assert pair.plan() == plan
    again = pair.dedup("undo")
    assert "Nothing to undo" in again.stderr


@pytest.mark.workflow("CLI-39", case="safety", kind="real")
def test_undo_does_not_overwrite_or_forget_on_a_collision(pair: Library) -> None:
    """A camera has used the name again before the undo."""
    before = hashes(pair.photos)
    expect(pair.move())
    newcomer = save_photo(pair.photos / "small.jpg", 2)
    digest = sha256(newcomer)

    for _ in range(2):  # the record stays, so it can be tried again
        undo = pair.dedup("undo")
        assert undo.returncode == 1
        assert f"{newcomer} is in use by another file" in undo.stderr
        assert sha256(newcomer) == digest
        assert list(hashes(pair.quarantine).values()) == [before["small.jpg"]]

    newcomer.rename(pair.photos / "new.jpg")
    expect(pair.dedup("undo"))
    assert hashes(pair.photos) == {**before, "new.jpg": digest}


@pytest.mark.workflow("CLI-39", case="safety", kind="real")
@pytest.mark.parametrize("tagged", [False, True])
def test_undo_waits_for_the_quarantine_when_the_name_is_taken(pair: Library, tagged: bool) -> None:
    """The drive is away, so the photo with the old name is the only one in sight."""
    before = hashes(pair.photos)
    expect(pair.move())
    away = pair.quarantine.rename(pair.home / "away")
    newcomer = save_photo(pair.photos / "small.jpg", 2)
    if tagged:
        pair.record(newcomer)  # the row now describes the newcomer
    records = pair.records()

    undo = pair.dedup("undo")

    assert undo.returncode == 1, undo.stdout
    assert f"{newcomer} is in use by another file" in undo.stderr
    assert pair.records() == records
    away.rename(pair.quarantine)
    newcomer.unlink()
    expect(pair.dedup("undo"))
    assert hashes(pair.photos) == before


@pytest.mark.workflow("CLI-39", case="safety", kind="simulated")
@HOW
def test_a_second_resolve_waits_for_the_quarantine_too(pair: Library, how: str) -> None:
    expect(pair.remove(how))
    with sqlite3.connect(pair.db) as connection:
        connection.execute("UPDATE dedup_groups SET resolved_at = NULL")
    connection.close()
    (pair.quarantine if how == "move" else pair.home / "trash").rename(pair.home / "away")
    newcomer = save_photo(pair.photos / "small.jpg", 1)
    actions = [record.get("action") for record in pair.records()]

    again = pair.remove(how)

    assert f"already {'move' if how == 'move' else 'trash'}: {newcomer}" in again.stdout
    assert "the file there now is another one, so it stays" in again.stderr
    assert ("--forget-missing" in again.stderr) is (how == "move")
    assert newcomer.exists()
    assert [record.get("action") for record in pair.records()] == actions


@pytest.mark.workflow("CLI-39", case="safety", kind="real")
def test_undo_can_forget_a_copy_whose_name_was_taken(pair: Library) -> None:
    """The quarantine was deleted for good: only then, and only when asked."""
    expect(pair.move())
    shutil.rmtree(pair.quarantine)
    newcomer = save_photo(pair.photos / "small.jpg", 2)
    digest = sha256(newcomer)
    (group,) = pair.groups("--include-resolved")

    expect(pair.dedup("undo", "--group", str(group["id"])), 1)
    forgotten = pair.dedup("undo", "--group", str(group["id"]), "--forget-missing")

    assert forgotten.returncode == 0, forgotten.stderr
    assert "Forgot 1" in forgotten.stdout
    assert sha256(newcomer) == digest


@pytest.mark.workflow("CLI-39", case="safety", kind="real")
def test_a_second_resolve_does_not_forget_a_moved_copy_on_a_collision(pair: Library) -> None:
    """The first resolve stopped half-way, so the group is still in the plan."""
    before = hashes(pair.photos)
    expect(pair.move())
    with sqlite3.connect(pair.db) as connection:
        connection.execute("UPDATE dedup_groups SET resolved_at = NULL")
    connection.close()
    newcomer = save_photo(pair.photos / "small.jpg", 2)

    again = pair.move()
    assert f"already move: {newcomer}" in again.stdout
    (copy,) = pair.quarantine.rglob("small.jpg")
    assert f"it stays; the copy is at {copy}" in again.stderr
    newcomer.unlink()
    expect(pair.dedup("undo"))
    assert hashes(pair.photos) == before


@pytest.mark.workflow("CLI-39", case="safety", kind="real")
def test_undo_reports_a_copy_that_is_gone_and_restores_the_rest(pair: Library) -> None:
    pair.add("tiny.jpg", 1, scale=0.5)
    pair.scan()
    before = hashes(pair.photos)
    expect(pair.move())
    (lost,) = pair.quarantine.rglob("tiny.jpg")
    lost.unlink()

    undo = pair.dedup("undo")

    assert undo.returncode == 1
    assert "lost: neither" in undo.stderr
    assert "Restored 1 file(s)" in undo.stdout
    assert hashes(pair.photos) == {k: v for k, v in before.items() if k != "tiny.jpg"}


@pytest.mark.workflow("CLI-39", case="safety", kind="real")
def test_undo_still_works_after_the_moved_rows_were_pruned(pair: Library) -> None:
    """``cleanup-drift --prune`` sees the moved photo as missing from its folder."""
    before = hashes(pair.photos)
    expect(pair.move())
    # Without osascript on the PATH, so the Photos app of a Mac is not asked.
    pruned = run_cli(
        *("cleanup-drift", "--prune", "--db", str(pair.db)),
        home=pair.home,
        env={"PATH": str(pair.home)},
    )
    assert "1 deleted" in pruned.stdout, pruned.stdout + pruned.stderr
    assert sorted(images(pair.db)) == ["big.jpg"]

    undo = pair.dedup("undo")

    assert "Restored 1 file(s)" in undo.stdout
    assert hashes(pair.photos) == before
