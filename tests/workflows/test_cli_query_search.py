"""CLI-20 to 22: ``query``, ``index`` and ``search``.

Every command is the real CLI in a child process with its own home directory.
``index`` and ``search`` need the CLIP model: here stand-in ``onnxruntime`` and
``tokenizers`` packages embed an image by its colour and a word by the colour it
names, so those tests cover the simulated contract only. The real-model run is
in docs/testing/VM-RESULTS.md.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import run_cli
from tests.workflows.library import build_library, cli, snapshot

_SRC = Path(__file__).resolve().parents[2] / "src"


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, dict[str, str], int]:
    """The shared library with events detected; the id is the Óbidos event."""
    root = tmp_path_factory.mktemp("query")
    db, paths = build_library(root)
    detected = cli(root, db, "events", "detect")
    assert detected.returncode == 0, detected.stderr
    with ProgressDB(db) as progress:
        event = progress._conn.execute(
            "SELECT event_id FROM event_members WHERE file_path = ?", (paths["obidos-1.jpg"],)
        ).fetchone()[0]
    return root, db, paths, event


def found(library, *filters: str) -> set[str]:
    """File names a query returns, after checking that all three formats agree."""
    root, db, paths, _ = library
    results = {
        fmt: cli(root, db, "query", *filters, "--format", fmt) for fmt in ("json", "paths", "table")
    }
    assert {r.returncode for r in results.values()} == {0}, results["json"].stderr
    names = {row["file_name"] for row in json.loads(results["json"].stdout)}
    assert set(results["paths"].stdout.splitlines()) == {paths[name] for name in names}
    if names:
        assert f"{len(names)} image(s) found." in results["table"].stderr
        assert all(name in results["table"].stdout for name in names)
    return names


OBIDOS = {"obidos-1.jpg", "obidos-2.jpg", "obidos-clip.mp4"}
PORTUGAL = OBIDOS | {"lisbon-1.jpg", "lisbon-2.jpg"}
FIJI = {"fiji-west.jpg", "fiji-east.jpg"}


# --- CLI-20 query ------------------------------------------------------------


@pytest.mark.workflow("CLI-20", case="success", kind="real")
def test_query_composes_filters_in_every_format(library, tmp_path: Path) -> None:
    event = str(library[3])
    vocabulary = tmp_path / "vocabulary.json"
    vocabulary.write_text(
        json.dumps({"tags": [{"coast": {"children": ["beach", "sea"]}}]}), encoding="utf-8"
    )

    composed = found(
        library,
        *("--month", "2024-06", "--bbox", "39,-10,40,-9", "--country", "Portugal"),
        *("--type", "image", "--event", event, "--has-text", "--tag", "castle"),
    )
    rolled_up = found(
        library, "--tag", "coast", "--include-children", "--vocabulary", str(vocabulary)
    )
    cleanup = found(library, "--cleanup", "review", "--city", "lisboa", "--year", "2024")
    videos = found(library, "--type", "video", "--event", event, "--no-text")

    assert composed == {"obidos-2.jpg"}
    assert rolled_up == {"obidos-2.jpg", "lisbon-1.jpg", "unknown-place.jpg"}
    assert cleanup == {"lisbon-1.jpg"}
    assert videos == {"obidos-clip.mp4"}


@pytest.mark.workflow("CLI-20", case="safety", kind="real")
def test_query_finds_accented_places_without_the_accents(library) -> None:
    assert found(library, "--city", "obidos") == OBIDOS
    assert found(library, "--city", "ÓBIDOS") == OBIDOS
    assert found(library, "--country", "PT") == PORTUGAL
    # A tag typed with a capital accented letter is the same tag.
    assert found(library, "--tag", "Óbidos") == {"obidos-clip.mp4"}


@pytest.mark.workflow("CLI-20", case="safety", kind="real")
def test_query_box_across_the_antimeridian(library) -> None:
    assert found(library, "--bbox", "-20,170,-10,-170") == FIJI
    # The same corners the other way round are the rest of the globe.
    assert found(library, "--bbox=-20,-170,-10,170") == set()


@pytest.mark.workflow("CLI-20", case="safety", kind="real")
def test_query_with_unknown_places_and_undated_files(library) -> None:
    root, db, paths, _ = library
    everything = set(paths)
    dated = everything - {"undated.jpg", "failed.jpg"}

    nowhere = cli(root, db, "query", "--city", "Atlantis", "--format", "json")

    assert found(library) == everything
    assert (
        found(library, "--year", "2024")
        | found(library, "--year", "2023")
        | found(library, "--year", "2022")
        == dated
    )
    assert found(library, "--bbox", "0,0,1,1") == {"unknown-place.jpg"}
    assert "unknown-place.jpg" not in found(library, "--country", "a")
    assert nowhere.returncode == 0
    assert json.loads(nowhere.stdout) == []
    assert 'No city matched "Atlantis". The library has cities: ' in nowhere.stderr
    assert "Óbidos" in nowhere.stderr


@pytest.mark.workflow("CLI-20", case="safety", kind="real")
@pytest.mark.parametrize(
    ("args", "code"),
    [
        (("--bbox", "1,2,3"), 2),
        (("--month", "2024-13"), 2),
        (("--limit", "0"), 2),
        (("--event", "999"), 1),
        (("--event", "99999999999999999999"), 1),
    ],
)
def test_query_refuses_a_filter_it_cannot_read(library, args: tuple, code: int) -> None:
    root, db, _, _ = library
    before = snapshot(db)

    result = cli(root, db, "query", *args)

    assert result.returncode == code
    assert "Traceback" not in result.stderr
    assert result.stdout == ""
    assert snapshot(db) == before


# --- CLI-21 index and CLI-22 search ------------------------------------------

_ONNX = """\
import os

import numpy as np

_MEAN = np.array((0.48145466, 0.4578275, 0.40821073))
_STD = np.array((0.26862954, 0.26130258, 0.27577711))


class InferenceSession:
    def __init__(self, path, providers=None):
        pass

    def run(self, outputs, feeds):
        with open(os.environ["STAND_IN_LOG"], "a", encoding="utf-8") as log:
            log.write(outputs[0] + "\\n")
        vector = np.zeros(512, dtype=np.float32)
        if outputs[0] == "image_embeds":
            vector[:3] = feeds["pixel_values"][0].mean(axis=(1, 2)) * _STD + _MEAN
        else:
            vector[int(feeds["input_ids"][0][0])] = 1.0
        return [vector[None, :]]
"""

_TOKENIZERS = """\
class _Encoding:
    def __init__(self, text):
        self.ids = [["red", "green", "blue"].index(text)]


class Tokenizer:
    @classmethod
    def from_file(cls, path):
        return cls()

    def encode(self, text):
        return _Encoding(text)
"""

MODEL_FILES = ("vision_model_quantized.onnx", "text_model_quantized.onnx", "tokenizer.json")


class Stand:
    """A folder of coloured images and the environment with the stand-in model."""

    def __init__(self, root: Path, *, models: bool = True) -> None:
        self.root = root
        self.photos = root / "photos"
        self.db = root / "index.db"
        self.log = root / "model-calls.log"
        packages = root / "stand-in"
        for name, source in (("onnxruntime", _ONNX), ("tokenizers", _TOKENIZERS)):
            (packages / name).mkdir(parents=True)
            (packages / name / "__init__.py").write_text(source, "utf-8")
        model_dir = root / "models"
        model_dir.mkdir()
        if models:
            for name in MODEL_FILES:
                (model_dir / name).write_bytes(b"stand-in")
        self.env = {
            "PYTHONPATH": os.pathsep.join([str(packages), str(_SRC)]),
            "PYIMGTAG_SEARCH_MODEL_DIR": str(model_dir),
            "STAND_IN_LOG": str(self.log),
            "BROWSER": "true",
        }

    def picture(self, name: str, colour: tuple[int, int, int]) -> Path:
        self.photos.mkdir(exist_ok=True)
        path = self.photos / name
        Image.new("RGB", (64, 64), colour).save(path)
        return path

    def run(self, *args: str, db: Path | None = None):
        return run_cli(*args, "--db", str(db or self.db), home=self.root, env=self.env)

    def index(self, *args: str, db: Path | None = None):
        return self.run("index", "--input-dir", str(self.photos), *args, db=db)

    def calls(self, kind: str = "image_embeds") -> int:
        if not self.log.exists():
            return 0
        return self.log.read_text("utf-8").splitlines().count(kind)


def vectors(db: Path) -> dict[str, bytes]:
    with ProgressDB(db) as progress:
        rows = progress._conn.execute("SELECT file_path, embedding FROM image_embeddings")
        return {Path(path).name: blob for path, blob in rows.fetchall()}


@pytest.mark.workflow("CLI-21", case="success", kind="simulated")
def test_incremental_index_equals_a_clean_rebuild(tmp_path: Path) -> None:
    stand = Stand(tmp_path)
    stand.picture("red.jpg", (220, 20, 20))
    changing = stand.picture("changing.jpg", (20, 220, 20))
    first = stand.index()
    assert first.returncode == 0, first.stderr
    stand.picture("added.jpg", (20, 20, 220))
    Image.new("RGB", (96, 96), (200, 200, 20)).save(changing)

    incremental = stand.index()
    calls = stand.calls()
    clean = stand.index(db=tmp_path / "clean.db")

    assert (incremental.returncode, clean.returncode) == (0, 0), incremental.stderr
    assert "2 embedded, 1 unchanged" in incremental.stderr
    assert calls == 4  # two at first, then the new and the changed file
    assert vectors(stand.db) == vectors(tmp_path / "clean.db")
    assert sorted(vectors(stand.db)) == ["added.jpg", "changing.jpg", "red.jpg"]


@pytest.mark.workflow("CLI-21", case="success", kind="simulated")
def test_a_removed_file_leaves_the_index_as_a_clean_rebuild_would(tmp_path: Path) -> None:
    stand = Stand(tmp_path)
    stand.picture("red.jpg", (220, 20, 20))
    removed = stand.picture("removed.jpg", (20, 220, 20))
    assert stand.index().returncode == 0
    removed.unlink()

    incremental = stand.index()
    calls = stand.calls()
    clean = stand.index(db=tmp_path / "clean.db")

    assert (incremental.returncode, clean.returncode) == (0, 0), incremental.stderr
    assert "0 embedded, 1 unchanged, 1 removed" in incremental.stderr
    assert calls == 2
    assert vectors(stand.db) == vectors(tmp_path / "clean.db")
    assert sorted(vectors(stand.db)) == ["red.jpg"]


@pytest.mark.workflow("CLI-21", case="safety", kind="simulated")
def test_index_keeps_what_it_cannot_see(tmp_path: Path) -> None:
    """A drive that is not connected looks like a missing or an empty folder."""
    stand = Stand(tmp_path)
    stand.picture("red.jpg", (220, 20, 20))
    drive = stand.photos / "drive"
    drive.mkdir()
    away = stand.picture("drive/away.jpg", (20, 220, 20))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for name in ("kept.jpg", "gone.jpg"):
        Image.new("RGB", (64, 64), (20, 20, 220)).save(elsewhere / name)
    assert stand.run("index", "--input-dir", str(elsewhere)).returncode == 0
    assert stand.index().returncode == 0
    (elsewhere / "gone.jpg").unlink()  # not below the folder that is indexed next
    away.unlink()  # the folder stays behind, empty, like a mount point

    empty = stand.index()
    drive.rmdir()
    missing = stand.index()

    assert (empty.returncode, missing.returncode) == (0, 0), empty.stderr + missing.stderr
    assert "removed" not in empty.stderr + missing.stderr
    assert sorted(vectors(stand.db)) == ["away.jpg", "gone.jpg", "kept.jpg", "red.jpg"]


@pytest.mark.workflow("CLI-21", case="safety", kind="simulated")
def test_index_keeps_photos_that_are_only_in_icloud(tmp_path: Path) -> None:
    """macOS takes an original off the disk to save space; the photo is not deleted."""
    stand = Stand(tmp_path)
    stand.picture("stays.jpg", (220, 20, 20))
    library = stand.photos / "Photos Library.photoslibrary" / "originals" / "A"
    library.mkdir(parents=True)
    for name in ("evicted.jpg", "other.jpg"):
        Image.new("RGB", (64, 64), (20, 220, 20)).save(library / name)
    drive = stand.picture("drive.jpg", (20, 20, 220))
    assert stand.index().returncode == 0
    (library / "evicted.jpg").unlink()  # "Optimise Mac Storage"
    drive.unlink()
    (stand.photos / ".drive.jpg.icloud").write_bytes(b"placeholder of iCloud Drive")

    again = stand.index()
    inside = stand.run("index", "--input-dir", str(library.parent))

    assert (again.returncode, inside.returncode) == (0, 0), again.stderr + inside.stderr
    assert "removed" not in again.stderr + inside.stderr
    assert sorted(vectors(stand.db)) == ["drive.jpg", "evicted.jpg", "other.jpg", "stays.jpg"]


@pytest.mark.workflow("CLI-21", case="safety", kind="simulated")
def test_index_reports_its_work_when_the_database_is_busy_at_the_end(tmp_path: Path) -> None:
    stand = Stand(tmp_path)
    stand.picture("red.jpg", (220, 20, 20))
    removed = stand.picture("removed.jpg", (20, 220, 20))
    assert stand.index().returncode == 0
    removed.unlink()

    with contextlib.closing(sqlite3.connect(stand.db, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        busy = stand.index()
        other.execute("ROLLBACK")
    kept = sorted(vectors(stand.db))
    later = stand.index()

    assert busy.returncode == 0, busy.stderr
    assert "Traceback" not in busy.stderr
    assert "the next run tries again" in busy.stderr
    assert "0 embedded, 1 unchanged" in busy.stderr
    assert kept == ["red.jpg", "removed.jpg"]
    assert "1 removed" in later.stderr


@pytest.mark.workflow("CLI-21", case="success", kind="simulated")
def test_the_last_deleted_photo_of_a_folder_leaves_the_index(tmp_path: Path) -> None:
    stand = Stand(tmp_path)
    only = stand.picture("only.jpg", (220, 20, 20))
    assert stand.index().returncode == 0
    only.unlink()
    empty = stand.index()  # an empty folder can be a drive that is not connected
    kept = sorted(vectors(stand.db))
    (stand.photos / "notes.txt").write_text("the folder is in use", "utf-8")

    result = stand.index()
    unused = stand.index(db=tmp_path / "unused.db")

    assert (empty.returncode, result.returncode, unused.returncode) == (0, 0, 0), result.stderr
    assert kept == ["only.jpg"]
    assert "1 removed" in result.stderr
    assert vectors(stand.db) == {}
    assert not (tmp_path / "unused.db").exists()


@pytest.mark.workflow("CLI-21", case="safety", kind="simulated")
def test_unchanged_files_are_not_embedded_again(tmp_path: Path) -> None:
    stand = Stand(tmp_path)
    stand.picture("red.jpg", (220, 20, 20))
    (stand.photos / "broken.jpg").write_bytes(b"not a picture")
    first = stand.index()
    stored, calls = vectors(stand.db), stand.calls()

    second = stand.index()

    assert (first.returncode, second.returncode) == (0, 1)
    assert "1 embedded, 0 unchanged, 1 failed" in first.stderr
    assert "broken.jpg: UnidentifiedImageError" in first.stderr
    assert "0 embedded, 1 unchanged, 1 failed" in second.stderr
    assert stand.calls() == calls
    assert vectors(stand.db) == stored


@pytest.mark.workflow("CLI-21", case="safety", kind="simulated")
def test_index_says_which_model_is_missing(tmp_path: Path) -> None:
    stand = Stand(tmp_path, models=False)  # and no network to fetch it
    stand.picture("red.jpg", (220, 20, 20))

    result = stand.index()

    assert result.returncode == 1
    assert "Could not download vision_model_quantized.onnx" in result.stderr
    assert "curl -L -o " in result.stderr
    assert "Traceback" not in result.stderr
    assert not stand.db.exists()


@pytest.fixture(scope="module")
def indexed(tmp_path_factory: pytest.TempPathFactory) -> Stand:
    stand = Stand(tmp_path_factory.mktemp("search"))
    for name, colour in (
        ("red.jpg", (220, 20, 20)),
        ("orange.jpg", (220, 120, 20)),
        ("green.jpg", (20, 220, 20)),
        ("blue.jpg", (20, 20, 220)),
    ):
        stand.picture(name, colour)
    result = stand.index()
    assert result.returncode == 0, result.stderr
    return stand


def ranked(result) -> list[str]:
    return [Path(hit["file_path"]).name for hit in json.loads(result.stdout)]


@pytest.mark.workflow("CLI-22", case="success", kind="simulated")
def test_search_by_text_and_by_example(indexed: Stand) -> None:
    text = indexed.run("search", "red", "--format", "json")
    images_before = indexed.calls()
    similar = indexed.run(
        "search", "--similar-to", str(indexed.photos / "red.jpg"), "--format", "json"
    )

    assert (text.returncode, similar.returncode) == (0, 0), text.stderr + similar.stderr
    assert ranked(text)[:2] == ["red.jpg", "orange.jpg"]
    assert ranked(similar)[0] == "orange.jpg"
    assert "red.jpg" not in ranked(similar)
    assert indexed.calls() == images_before  # the stored vector was used


@pytest.mark.workflow("CLI-22", case="safety", kind="simulated")
def test_search_with_a_threshold(indexed: Stand) -> None:
    close = indexed.run("search", "red", "--min-similarity", "0.8", "--format", "json")
    none = indexed.run("search", "red", "--min-similarity", "1.5", "--format", "json")

    assert (close.returncode, none.returncode) == (0, 0)
    assert ranked(close) == ["red.jpg", "orange.jpg"]
    assert ranked(none) == []
    assert "No images matched." in none.stderr


@pytest.mark.workflow("CLI-22", case="safety", kind="simulated")
def test_search_of_an_empty_index_and_of_unknown_images(indexed: Stand, tmp_path: Path) -> None:
    empty = tmp_path / "empty.db"
    with ProgressDB(empty):
        pass
    text_file = tmp_path / "notes.txt"
    text_file.write_text("not a picture", "utf-8")
    before = snapshot(indexed.db)

    nothing = indexed.run("search", "red", db=empty)
    missing = indexed.run("search", "--similar-to", str(tmp_path / "nope.jpg"))
    unreadable = indexed.run("search", "--similar-to", str(text_file))

    assert {r.returncode for r in (nothing, missing, unreadable)} == {1}
    assert "No embeddings in the database. Build the index first:" in nothing.stderr
    assert "is neither an indexed photo nor a readable image file." in missing.stderr
    assert "could not embed" in unreadable.stderr
    assert "Traceback" not in nothing.stderr + missing.stderr + unreadable.stderr
    assert snapshot(indexed.db) == before
