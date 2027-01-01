"""``scripts/interop/qa/read-digikam.py`` against small synthetic catalogs.

The last test checks the plan of ``scripts/interop/run-controls.py``.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess  # nosec B404
import sys
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from pyimgtag.interop_fixture import EMBEDDED_NAME, SIDECAR_NAME

QA = Path(__file__).resolve().parent.parent / "scripts/interop/qa"
MANIFEST = QA / "expected.json"
EXPECTED = json.loads(MANIFEST.read_text("utf-8"))["files"]


def write_catalog(path: Path, photos: dict[str, dict]) -> None:
    """Write the tables of digikam4.db that the reader uses. Paths become nested tags."""
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            "CREATE TABLE Images (id INTEGER PRIMARY KEY, name TEXT);"
            "CREATE TABLE ImageInformation (imageid INTEGER, rating INTEGER);"
            "CREATE TABLE ImageComments (imageid INTEGER, type INTEGER, comment TEXT);"
            "CREATE TABLE ImageTags (imageid INTEGER, tagid INTEGER);"
            "CREATE TABLE Tags (id INTEGER PRIMARY KEY, pid INTEGER, name TEXT);"
        )
        known: dict[tuple[int, str], int] = {}
        for image, (name, row) in enumerate(photos.items(), 1):
            db.execute("INSERT INTO Images VALUES (?,?)", (image, name))
            db.execute("INSERT INTO ImageInformation VALUES (?,?)", (image, row["rating"]))
            db.execute("INSERT INTO ImageComments VALUES (?,1,?)", (image, row["caption"]))
            for path_names in [["_Digikam_Internal_Tags_", "Pick Label None"], *row["tags"]]:
                parent = 0
                for label in path_names:
                    if (parent, label) not in known:
                        cursor = db.execute(
                            "INSERT INTO Tags (pid, name) VALUES (?,?)", (parent, label)
                        )
                        known[parent, label] = cursor.lastrowid or 0
                    parent = known[parent, label]
                db.execute("INSERT INTO ImageTags VALUES (?,?)", (image, parent))
        db.commit()


def photo(name: str, **changes) -> dict:
    want = EXPECTED[name]
    tags = [path.split("|") for path in want["paths"]]
    return {"rating": want["rating"], "caption": want["caption"], "tags": tags, **changes}


def read(directory: Path, photos: dict[str, dict] | None) -> tuple[int, str, dict | None]:
    database, out = directory / "digikam4.db", directory / "report.json"
    if photos is not None:
        write_catalog(database, photos)
    done = subprocess.run(  # nosec B603
        [sys.executable, str(QA / "read-digikam.py"), str(database), str(MANIFEST), str(out)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    report = json.loads(out.read_text("utf-8")) if out.exists() else None
    return done.returncode, done.stdout + done.stderr, report


def test_a_nested_tree_matches_without_separate_flat_tags(tmp_path: Path) -> None:
    code, text, report = read(tmp_path, {n: photo(n) for n in (EMBEDDED_NAME, SIDECAR_NAME)})
    assert code == 0, text
    assert report is not None
    observed = report["files"][0]["observed"]
    assert observed["paths"] == EXPECTED[EMBEDDED_NAME]["paths"]
    assert observed["reader_tags"] == ["_Digikam_Internal_Tags_|Pick Label None"]


def test_a_flattened_path_a_root_tag_and_no_rating_are_differences(tmp_path: Path) -> None:
    tags = [*photo(EMBEDDED_NAME)["tags"], ["Óbidos"]]
    tags[tags.index(["Tags", "castle"])] = ["Tags|castle"]  # one tag, not two levels
    photos = {
        EMBEDDED_NAME: photo(EMBEDDED_NAME, tags=tags, rating=-1),
        SIDECAR_NAME: photo(SIDECAR_NAME),
    }

    code, _text, report = read(tmp_path, photos)

    assert code == 1
    assert report is not None
    first, second = report["files"]
    assert first["differences"] == {
        "paths": {"missing": ["Tags|castle"], "unexpected": ["flattened: Tags|castle"]},
        "subjects": {"unexpected": ["Óbidos"]},
        "rating": {"expected": 4, "observed": None},
    }
    assert second["differences"] == {}


def test_a_catalog_that_cannot_be_read_is_not_a_difference(tmp_path: Path) -> None:
    (tmp_path / "digikam4.db").write_bytes(b"not a database, and long enough to be read as one")
    code, text, report = read(tmp_path, None)
    assert code == 2
    assert "cannot read the catalog" in text
    assert report is None


def test_the_control_run_covers_every_photo_and_keeps_identical_copies_apart() -> None:
    """digiKam gives a byte-identical photo the tags of the first copy in a catalog."""
    spec = spec_from_file_location("run_controls", QA.parent / "run-controls.py")
    assert spec and spec.loader
    controls = module_from_spec(spec)
    spec.loader.exec_module(controls)

    planned = [name for _pairs, files in controls.DIGIKAM.values() for name in files]
    assert sorted(planned) == sorted(controls.CONTROLS)
    for _pairs, files in controls.DIGIKAM.values():
        photos = [controls.CONTROLS[name] for name in files if name.endswith(".jpg")]
        assert len(photos) == len(set(photos))
    rows = controls.manifest(list(controls.CONTROLS), EXPECTED[EMBEDDED_NAME], 1)["files"]
    assert len(rows) == 7
    assert rows["untagged.jpg"]["paths"] == []
    assert all(row["subjects"][-1] == "Óbidos" for n, row in rows.items() if n != "untagged.jpg")
