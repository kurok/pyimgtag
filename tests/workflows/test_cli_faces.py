"""CLI-09, 10, 11, 14, 17, 18 and 19: the ``faces`` commands.

Every command is the real CLI in a child process with its own home directory.
Where a command works on stored detections, the database is seeded with
embeddings whose distances are known. Where it needs the dlib models (scan and
match-references), a stand-in package reads the colour of the image instead, so
those tests cover the simulated contract only; the real-model run is in
docs/testing/VM-RESULTS.md.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PIL import Image

from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import run_cli
from tests.workflows.library import (
    add_face,
    add_photo,
    build_library,
    cli,
    copy_of,
    identity,
    snapshot,
)

_SRC = Path(__file__).resolve().parents[2] / "src"

# A "face" is an image that is not grey. Its embedding is its colour, so one
# person's photos are close and two colours are far apart.
_STAND_IN = """\
import numpy as np


def face_locations(image, number_of_times_to_upsample=1, model="hog"):
    red, green, blue = (float(image[..., channel].mean()) for channel in range(3))
    if max(red, green, blue) - min(red, green, blue) < 10:
        return []
    height, width = image.shape[:2]
    return [(0, width, height, 0)]


def face_encodings(image, known_face_locations=None, num_jitters=1):
    colour = [float(image[..., channel].mean()) / 255 for channel in range(3)]
    return [np.array(colour + [0.0] * 125) for _ in known_face_locations]
"""

RED, DARK_RED, BLUE, GREY = (220, 20, 20), (200, 30, 30), (20, 20, 220), (128, 128, 128)
PURPLE = (120, 20, 120)  # as far from red as from blue


def stand_in_env(root: Path, *, models: bool = True) -> dict[str, str]:
    """Environment that puts the stand-in face packages before any installed ones."""
    packages = root / "stand-in"
    (packages / "face_recognition").mkdir(parents=True, exist_ok=True)
    (packages / "face_recognition" / "__init__.py").write_text(_STAND_IN, "utf-8")
    (packages / "face_recognition_models").mkdir(exist_ok=True)
    (packages / "face_recognition_models" / "__init__.py").write_text(
        "def face_recognition_model_location():\n    return 'stand-in'\n"
        if models
        else "raise ImportError('not installed')\n",
        "utf-8",
    )
    return {
        "PYTHONPATH": os.pathsep.join([str(packages), str(_SRC)]),
        "PYIMGTAG_FACE_MODEL_DIR": str(root / "models"),
        "BROWSER": "true",  # never open a tab for the scan dashboard
    }


def picture(path: Path, colour: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), colour).save(path)
    return path


def faces_by_file(db: Path) -> dict[str, int]:
    with ProgressDB(db) as progress:
        rows = progress._conn.execute("SELECT image_path FROM faces").fetchall()
    counts: dict[str, int] = {}
    for (path,) in rows:
        counts[Path(path).name] = counts.get(Path(path).name, 0) + 1
    return counts


def detections(db: Path) -> list[tuple]:
    with ProgressDB(db) as progress:
        return progress._conn.execute(
            "SELECT id, image_path, embedding FROM faces ORDER BY id"
        ).fetchall()


def people(db: Path) -> dict[str, set[int]]:
    """Label (with the id, as labels may repeat) -> the ids of its faces."""
    with ProgressDB(db) as progress:
        return {f"{p.label}#{p.person_id}": set(p.face_ids) for p in progress.get_persons()}


def groups(db: Path) -> set[frozenset[int]]:
    return {frozenset(faces) for faces in people(db).values()}


# --- CLI-09 faces scan -------------------------------------------------------


@pytest.mark.workflow("CLI-09", case="success", kind="simulated")
def test_scan_stores_one_embedding_per_face_and_skips_scanned_files(tmp_path: Path) -> None:
    folder = tmp_path / "photos"
    for name, colour in (("red-1.jpg", RED), ("red-2.jpg", DARK_RED), ("blue.jpg", BLUE)):
        picture(folder / name, colour)
    db = tmp_path / "faces.db"
    env = stand_in_env(tmp_path)
    args = ("faces", "scan", "--no-web", "--input-dir", str(folder), "--db", str(db))

    first = run_cli(*args, home=tmp_path, env=env)
    stored = detections(db)
    second = run_cli(*args, home=tmp_path, env=env)

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    assert "Scanned 3 new image(s), detected 3 faces." in first.stderr
    assert faces_by_file(db) == {"red-1.jpg": 1, "red-2.jpg": 1, "blue.jpg": 1}
    assert "Scanned 0 new image(s), detected 0 faces" in second.stderr
    assert "3 image(s) already scanned and skipped" in second.stderr
    assert detections(db) == stored  # the cluster ids may be new; the faces are not


@pytest.mark.workflow("CLI-09", case="safety", kind="simulated")
def test_scan_reports_no_face_and_unreadable_files(tmp_path: Path) -> None:
    folder = tmp_path / "photos"
    picture(folder / "wall.jpg", GREY)
    (folder / "broken.jpg").write_bytes(b"not a picture")
    db = tmp_path / "faces.db"

    result = run_cli(
        "faces",
        "scan",
        "--no-web",
        "--input-dir",
        str(folder),
        "--db",
        str(db),
        home=tmp_path,
        env=stand_in_env(tmp_path),
    )

    assert result.returncode == 0, result.stderr
    assert "broken.jpg: skipped (" in result.stderr
    assert "Scanned 1 new image(s), detected 0 faces, 1 error(s) skipped." in result.stderr
    assert faces_by_file(db) == {}
    # The photo without a face is done; the unreadable one is tried again next time.
    scanned = [Path(row[0]).name for row in snapshot(db)["face_scanned_images"]]
    assert scanned == ["wall.jpg"]


@pytest.mark.workflow("CLI-09", case="safety", kind="simulated")
def test_scan_without_the_models_says_why_and_writes_nothing(tmp_path: Path) -> None:
    folder = tmp_path / "photos"
    picture(folder / "red.jpg", RED)
    db = tmp_path / "faces.db"

    result = run_cli(
        "faces",
        "scan",
        "--no-web",
        "--input-dir",
        str(folder),
        "--db",
        str(db),
        home=tmp_path,
        env=stand_in_env(tmp_path, models=False),  # and no network for the download
    )

    assert result.returncode == 1
    assert "Could not download face recognition models automatically." in result.stderr
    assert "Reason: " in result.stderr
    assert "PYIMGTAG_FACE_MODEL_DIR" in result.stderr
    assert "Traceback" not in result.stderr
    assert not db.exists()
    assert list((tmp_path / "models").iterdir()) == []


# --- CLI-10 faces cluster ----------------------------------------------------


def seed_embeddings(db: Path, root: Path, faces: dict[str, tuple[int, int]]) -> dict[str, int]:
    """Add one face per entry, ``name -> (person, jitter)``; return name -> face id."""
    ids: dict[str, int] = {}
    with ProgressDB(db) as progress:
        for name, (person, jitter) in faces.items():
            path = add_photo(progress, root / "photos" / f"{name}.jpg")
            ids[name] = add_face(progress, path, identity(person, jitter))
    return ids


THREE_PEOPLE = {
    "ann-1": (0, 1),
    "ann-2": (0, 2),
    "ann-3": (0, 3),
    "bo-1": (1, 1),
    "bo-2": (1, 2),
    "once": (2, 1),
}


@pytest.mark.workflow("CLI-10", case="success", kind="simulated")
def test_cluster_groups_one_persons_faces(tmp_path: Path) -> None:
    pytest.importorskip("sklearn", reason="scikit-learn ([face] extra) is not installed")
    db = tmp_path / "faces.db"
    ids = seed_embeddings(db, tmp_path, THREE_PEOPLE)

    result = cli(tmp_path, db, "faces", "cluster")

    assert result.returncode == 0, result.stderr
    assert "Created 2 person cluster(s):" in result.stderr
    assert groups(db) == {
        frozenset(ids[n] for n in ("ann-1", "ann-2", "ann-3")),
        frozenset(ids[n] for n in ("bo-1", "bo-2")),
    }


@pytest.mark.workflow("CLI-10", case="safety", kind="simulated")
def test_cluster_keeps_unrelated_and_ambiguous_faces_apart(tmp_path: Path) -> None:
    pytest.importorskip("sklearn", reason="scikit-learn ([face] extra) is not installed")
    db = tmp_path / "faces.db"
    ids = seed_embeddings(db, tmp_path, THREE_PEOPLE)
    with ProgressDB(db) as progress:
        path = add_photo(progress, tmp_path / "photos" / "between.jpg")
        between = add_face(progress, path, (identity(0) + identity(1)) / 2)

    result = cli(tmp_path, db, "faces", "cluster")

    assert result.returncode == 0, result.stderr
    with ProgressDB(db) as progress:
        unassigned = {face["id"] for face in progress.get_unassigned_faces()}
    assert unassigned == {ids["once"], between}


@pytest.mark.workflow("CLI-10", case="safety", kind="real")
def test_cluster_refuses_a_missing_database(tmp_path: Path) -> None:
    result = cli(tmp_path, tmp_path / "typo.db", "faces", "cluster")

    assert result.returncode == 1
    assert "no database at" in result.stderr
    assert not (tmp_path / "typo.db").exists()


@pytest.mark.workflow("CLI-10", case="safety", kind="simulated")
def test_a_second_cluster_run_does_not_reuse_a_person_label(tmp_path: Path) -> None:
    """``apply`` and ``search --person`` go by label: two people must not share one."""
    pytest.importorskip("sklearn", reason="scikit-learn ([face] extra) is not installed")
    db = tmp_path / "faces.db"
    seed_embeddings(db, tmp_path, {"ann-1": (0, 1), "ann-2": (0, 2)})
    first = cli(tmp_path, db, "faces", "cluster")
    assert first.returncode == 0, first.stderr
    seed_embeddings(db, tmp_path, {"bo-1": (1, 1), "bo-2": (1, 2)})

    result = cli(tmp_path, db, "faces", "cluster")

    assert result.returncode == 0, result.stderr
    with ProgressDB(db) as progress:
        labels = [p.label for p in progress.get_persons()]
    assert labels == ["Person 1", "Person 2"]


# --- CLI-11 faces review -----------------------------------------------------


@pytest.mark.workflow("CLI-11", case="success", kind="real")
def test_review_matches_labels_counts_and_status_in_the_database(tmp_path: Path) -> None:
    db, _ = build_library(tmp_path)
    before = snapshot(db)

    document = cli(tmp_path, db, "faces", "review", "--format", "json")
    table = cli(tmp_path, db, "faces", "review")

    assert (document.returncode, table.returncode) == (0, 0), document.stderr + table.stderr
    with ProgressDB(db) as progress:
        expected = [
            {
                "person_id": p.person_id,
                "label": p.label,
                "confirmed": p.confirmed,
                "face_count": len(p.face_ids),
            }
            for p in progress.get_persons()
        ]
    assert json.loads(document.stdout) == expected
    assert [(e["label"], e["confirmed"], e["face_count"]) for e in expected] == [
        ("Ana", True, 1),
        ("Person 1", False, 1),
    ]
    assert table.stderr.splitlines() == [
        "Faces: 3 total, 2 assigned, 0 unassigned, 1 in the trash",
        "",
        "Persons (2):",
        "  [confirmed] Ana: 1 face(s)",
        "  [auto] Person 1: 1 face(s)",
    ]
    assert snapshot(db) == before


@pytest.mark.workflow("CLI-11", case="safety", kind="real")
def test_review_of_an_empty_and_of_a_large_library(tmp_path: Path) -> None:
    empty, large = tmp_path / "empty.db", tmp_path / "large.db"
    with ProgressDB(empty):
        pass
    with ProgressDB(large) as progress:
        for number in range(250):
            person = progress.create_person(f"Person {number + 1}")
            progress.set_person_id(add_face(progress, f"{number}.jpg", identity(0)), person)

    nothing = cli(tmp_path, empty, "faces", "review")
    nothing_json = cli(tmp_path, empty, "faces", "review", "--format", "json")
    everything = cli(tmp_path, large, "faces", "review", "--format", "json")
    missing = cli(tmp_path, tmp_path / "typo.db", "faces", "review")
    page_of_nothing = cli(tmp_path, empty, "faces", "review", "--limit", "10", "--offset", "10")

    assert (nothing.returncode, nothing_json.returncode) == (0, 0)
    assert "No faces detected yet." in nothing.stderr
    assert "No faces detected yet." in page_of_nothing.stderr
    assert json.loads(nothing_json.stdout) == []
    # Without --limit or --offset a long list is complete.
    assert [p["label"] for p in json.loads(everything.stdout)] == [
        f"Person {number + 1}" for number in range(250)
    ]
    assert missing.returncode == 1
    assert "no database at" in missing.stderr
    assert not (tmp_path / "typo.db").exists()


@pytest.mark.workflow("CLI-11", case="safety", kind="real")
def test_review_pages_through_persons_in_a_stable_order(tmp_path: Path) -> None:
    db = tmp_path / "paged.db"
    labels = [f"Person {number:02}" for number in range(25, 0, -1)]  # not alphabetical
    with ProgressDB(db) as progress:
        for number, label in enumerate(labels):
            person = progress.create_person(label, confirmed=number % 3 == 0)
            progress.set_person_id(add_face(progress, f"{number}.jpg", identity(0)), person)
        add_face(progress, "loose.jpg", identity(1))
    before = snapshot(db)

    def review(*args: str):
        result = cli(tmp_path, db, "faces", "review", *args)
        assert result.returncode == 0, result.stderr
        return result

    def listed(*args: str) -> list[dict]:
        return json.loads(review("--format", "json", *args).stdout)

    everyone = listed()
    assert [p["label"] for p in everyone] == labels
    pages = [listed("--limit", "10", "--offset", str(start)) for start in (0, 10, 20)]
    assert [len(page) for page in pages] == [10, 10, 5]
    assert pages[0] + pages[1] + pages[2] == everyone
    assert listed("--limit", "3") == everyone[:3]
    assert listed("--offset", "23") == everyone[23:]
    assert listed("--offset", "25") == listed("--offset", str(10**30)) == []

    # The totals are those of the library on every page.
    totals = "Faces: 26 total, 25 assigned, 1 unassigned"
    full = review().stderr.splitlines()
    assert full[:3] == [totals, "", "Persons (25):"]
    second = review("--limit", "10", "--offset", "10").stderr.splitlines()
    assert second[:3] == [totals, "", "Persons 11-20 of 25:"]
    assert second[3:13] == full[13:23]
    assert review("--limit", "1").stderr.splitlines()[2] == "Persons 1-1 of 25:"
    past = review("--offset", "25").stderr
    assert past.splitlines()[:3] == [totals, "", "Persons: none at offset 25 (25 in total)."]
    assert "No faces detected yet" not in past
    assert "[auto]" not in past and "[confirmed]" not in past
    assert snapshot(db) == before


@pytest.mark.workflow("CLI-11", case="safety", kind="real")
@pytest.mark.parametrize(
    "option",
    [["--limit", "0"], ["--limit", "-1"], ["--limit", "x"], ["--offset", "-1"]],
)
def test_review_refuses_a_bad_page(tmp_path: Path, option: list[str]) -> None:
    db = tmp_path / "typo.db"

    result = cli(tmp_path, db, "faces", "review", *option)

    assert result.returncode == 2
    assert f"argument {option[0]}: expected a whole number of" in result.stderr
    assert not db.exists()


@pytest.mark.parametrize(
    "args",
    [["apply"], ["apply", "--dry-run"], ["ui", "--no-browser", "--port", "0"]],
    ids=["apply", "apply-dry-run", "ui"],
)
def test_a_mistyped_database_is_not_created(tmp_path: Path, args: list[str]) -> None:
    db = tmp_path / "typo.db"

    result = run_cli("faces", *args, "--db", str(db), home=tmp_path, timeout=30)

    assert result.returncode == 1
    assert "no database at" in result.stderr
    assert not db.exists()


# --- CLI-14 faces match-references -------------------------------------------


def seed_clusters(tmp_path: Path, env: dict[str, str]) -> tuple[Path, Path]:
    """Scan five people into a database; return it and a folder of two references."""
    folder = tmp_path / "library"
    for name, colour in (("red", RED), ("red-too", DARK_RED), ("purple", PURPLE), ("blue", BLUE)):
        picture(folder / f"{name}.jpg", colour)
    db = tmp_path / "faces.db"
    scan = run_cli(
        "faces",
        "scan",
        "--no-web",
        "--input-dir",
        str(folder),
        "--db",
        str(db),
        home=tmp_path,
        env=env,
    )
    assert scan.returncode == 0, scan.stderr
    # One cluster per colour family, whether or not scikit-learn clustered in the scan.
    with ProgressDB(db) as progress:
        progress.clear_auto_persons()
        faces = {
            Path(row[1]).stem: row[0]
            for row in progress._conn.execute("SELECT id, image_path FROM faces")
        }
        for label, members in (("Person 1", ("red", "red-too")), ("Person 2", ("purple",))):
            person = progress.create_person(label)
            progress.set_person_id_many([faces[m] for m in members], person)
        kept = progress.create_person("Carla", confirmed=True, trusted=True)
        progress.set_person_id(faces["blue"], kept)
    references = tmp_path / "references"
    picture(references / "Rita.jpg", RED)
    picture(references / "Bruno" / "one.jpg", BLUE)
    return db, references


@pytest.mark.workflow("CLI-14", case="success", kind="simulated")
def test_match_references_names_the_cluster_that_matches(tmp_path: Path) -> None:
    env = stand_in_env(tmp_path)
    db, references = seed_clusters(tmp_path, env)

    result = run_cli(
        "faces",
        "match-references",
        str(references),
        "--db",
        str(db),
        "--apply",
        home=tmp_path,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert "Loaded 2 name(s) from 2 reference face(s)." in result.stderr
    assert "Person 1 (2 face(s)) → Rita" in result.stderr
    assert "Named 1 cluster(s) (1 renamed, 0 merged into existing people)." in result.stderr
    with ProgressDB(db) as progress:
        named = {p.label: (p.confirmed, len(p.face_ids)) for p in progress.get_persons()}
    assert named == {"Rita": (True, 2), "Person 2": (False, 1), "Carla": (True, 1)}


@pytest.mark.workflow("CLI-14", case="safety", kind="simulated")
def test_match_references_previews_and_leaves_uncertain_clusters(tmp_path: Path) -> None:
    env = stand_in_env(tmp_path)
    db, references = seed_clusters(tmp_path, env)
    before = snapshot(db)
    args = ("faces", "match-references", str(references), "--db", str(db))

    preview = run_cli(*args, home=tmp_path, env=env)
    # Purple is 0.56 from both references: within this threshold, and still a tie.
    generous = run_cli(*args, "--threshold", "0.9", home=tmp_path, env=env)
    strict = run_cli(*args, "--threshold", "0.01", "--apply", home=tmp_path, env=env)
    typo = run_cli(
        "faces",
        "match-references",
        str(references),
        "--db",
        str(tmp_path / "typo.db"),
        home=tmp_path,
        env=env,
    )

    assert (preview.returncode, generous.returncode, strict.returncode) == (0, 0, 0)
    assert "1 cluster(s) would be named." in preview.stderr
    assert "Person 2" not in generous.stderr
    assert "1 cluster(s) would be named." in generous.stderr
    assert "No clusters matched a reference within the threshold." in strict.stderr
    assert snapshot(db) == before
    assert typo.returncode == 1
    assert "no database at" in typo.stderr
    assert not (tmp_path / "typo.db").exists()


# --- CLI-17, 18, 19: reset, reset-untrusted, recluster -----------------------


def face_dataset(tmp_path: Path) -> tuple[Path, dict[str, int]]:
    """The shared library plus a confirmed pair, an auto pair, a trash face and a loose one."""
    db, _ = build_library(tmp_path)
    ids = seed_embeddings(
        db,
        tmp_path,
        {
            "cleo-1": (10, 1),
            "cleo-2": (10, 2),
            "auto-1": (11, 1),
            "auto-2": (11, 2),
            "trash": (12, 1),
            "loose": (13, 1),
        },
    )
    with ProgressDB(db) as progress:
        cleo = progress.create_person("Cleo")
        progress.set_person_id_many([ids["cleo-1"], ids["cleo-2"]], cleo)
        progress.confirm_person(cleo)
        auto = progress.create_person("Person 7")
        progress.set_person_id_many([ids["auto-1"], ids["auto-2"]], auto)
        progress.ignore_face(ids["trash"])
    return db, ids


FACE_TABLES = ("faces", "persons", "face_scanned_images")


def outside_faces(tables: dict[str, list[tuple]]) -> dict[str, list[tuple]]:
    ignored = (*FACE_TABLES, "sqlite_sequence")  # the id counters
    return {name: rows for name, rows in tables.items() if name not in ignored}


def trusted_faces(db: Path) -> dict[str, set[int]]:
    with ProgressDB(db) as progress:
        return {p.label: set(p.face_ids) for p in progress.get_persons() if p.trusted}


def files_below(root: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((root / "photos").iterdir())}


@pytest.fixture(scope="module")
def faces_library(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, dict[str, int]]:
    root = tmp_path_factory.mktemp("faces")
    db, ids = face_dataset(root)
    return root, db, ids


@pytest.mark.workflow("CLI-17", case="success", kind="real")
def test_reset_removes_the_face_data_and_nothing_else(faces_library, tmp_path: Path) -> None:
    root, source, _ = faces_library
    db = copy_of(source, tmp_path)
    before, files = snapshot(db), files_below(root)

    result = cli(tmp_path, db, "faces", "reset", "--yes")

    assert result.returncode == 0, result.stderr
    assert "Removed: 9 face(s), 4 person(s), 9 scan-cache entries." in result.stderr
    after = snapshot(db)
    assert [after[table] for table in FACE_TABLES] == [[], [], []]
    assert outside_faces(after) == outside_faces(before)
    assert files_below(root) == files


@pytest.mark.workflow("CLI-17", case="safety", kind="real")
def test_reset_needs_yes_and_an_existing_database(faces_library, tmp_path: Path) -> None:
    db = copy_of(faces_library[1], tmp_path)
    before = snapshot(db)

    preview = cli(tmp_path, db, "faces", "reset")
    typo = cli(tmp_path, tmp_path / "typo.db", "faces", "reset")
    typo_yes = cli(tmp_path, tmp_path / "typo.db", "faces", "reset", "--yes")

    assert preview.returncode == 0, preview.stderr
    assert "Would remove: 9 face(s), 4 person(s), 9 scan-cache entries." in preview.stderr
    assert "Re-run with --yes to apply." in preview.stderr
    assert snapshot(db) == before
    assert (typo.returncode, typo_yes.returncode) == (1, 1)
    assert "no database at" in typo.stderr
    assert not (tmp_path / "typo.db").exists()


@pytest.mark.workflow("CLI-18", case="success", kind="real")
def test_reset_untrusted_removes_untrusted_faces_only(faces_library, tmp_path: Path) -> None:
    root, source, ids = faces_library
    db = copy_of(source, tmp_path)
    before, files = snapshot(db), files_below(root)

    preview = cli(tmp_path, db, "faces", "reset-untrusted")
    unchanged = snapshot(db)
    result = cli(tmp_path, db, "faces", "reset-untrusted", "--yes")

    assert (preview.returncode, result.returncode) == (0, 0), preview.stderr + result.stderr
    assert unchanged == before
    # Person 1 (one face), Person 7 (two) and the loose face.
    assert "Would remove: 4 face(s), 2 person(s), 4 scan-cache entries." in preview.stderr
    assert "Removed: 4 face(s), 2 person(s), 4 scan-cache entries." in result.stderr
    with ProgressDB(db) as progress:
        kept = {p.label: p.confirmed for p in progress.get_persons()}
        trash = {face["id"] for face in progress.get_ignored_faces()}
    assert kept == {"Ana": True, "Cleo": True}
    assert ids["trash"] in trash and len(trash) == 2
    assert outside_faces(snapshot(db)) == outside_faces(before)
    assert files_below(root) == files


@pytest.mark.workflow("CLI-18", case="safety", kind="real")
def test_confirmed_identities_survive_reset_untrusted(faces_library, tmp_path: Path) -> None:
    db = copy_of(faces_library[1], tmp_path)
    confirmed = trusted_faces(db)
    rows = {row for row in snapshot(db)["faces"]}

    first = cli(tmp_path, db, "faces", "reset-untrusted", "--yes")
    second = cli(tmp_path, db, "faces", "reset-untrusted", "--yes")

    assert (first.returncode, second.returncode) == (0, 0)
    assert trusted_faces(db) == confirmed
    # The surviving face rows are byte for byte the old ones.
    assert set(snapshot(db)["faces"]) <= rows
    assert "Removed: 0 face(s), 0 person(s), 0 scan-cache entries." in second.stderr


@pytest.mark.workflow("CLI-19", case="success", kind="real")
def test_recluster_regroups_under_a_changed_threshold(tmp_path: Path) -> None:
    pytest.importorskip("sklearn", reason="scikit-learn ([face] extra) is not installed")
    db = tmp_path / "faces.db"
    ids: dict[str, int] = {}
    with ProgressDB(db) as progress:
        # Two sittings of one person, 0.8 apart: two groups at 0.5, one at 0.9.
        for name, offset in (("a1", 0.0), ("a2", 0.05), ("b1", 0.8), ("b2", 0.85)):
            vector = identity(0)
            vector[1] = offset
            ids[name] = add_face(progress, f"{name}.jpg", vector)

    narrow = cli(tmp_path, db, "faces", "recluster", "--yes")
    apart = groups(db)
    wide = cli(tmp_path, db, "faces", "recluster", "--eps", "0.9", "--yes")
    together = groups(db)
    again = cli(tmp_path, db, "faces", "recluster", "--eps", "0.9", "--yes")

    assert (narrow.returncode, wide.returncode, again.returncode) == (0, 0, 0), wide.stderr
    assert apart == {
        frozenset({ids["a1"], ids["a2"]}),
        frozenset({ids["b1"], ids["b2"]}),
    }
    assert together == {frozenset(ids.values())}
    assert "Cleared 1 auto-cluster(s); created 1 new cluster(s)." in again.stderr
    assert groups(db) == together


@pytest.mark.workflow("CLI-19", case="safety", kind="real")
def test_recluster_keeps_confirmed_people_and_assigns_each_face_once(
    faces_library, tmp_path: Path
) -> None:
    pytest.importorskip("sklearn", reason="scikit-learn ([face] extra) is not installed")
    root, source, ids = faces_library
    db = copy_of(source, tmp_path)
    before, confirmed = snapshot(db), trusted_faces(db)

    preview = cli(tmp_path, db, "faces", "recluster")
    invalid = cli(tmp_path, db, "faces", "recluster", "--eps", "0", "--yes")
    untouched = snapshot(db)
    # A threshold wide enough to pull every unconfirmed face into one group.
    result = cli(tmp_path, db, "faces", "recluster", "--eps", "10", "--yes")

    assert (preview.returncode, invalid.returncode, result.returncode) == (0, 2, 0)
    assert "Would clear 2 auto-cluster(s)" in preview.stderr
    assert untouched == before
    assert trusted_faces(db) == confirmed
    with ProgressDB(db) as progress:
        persons = progress.get_persons()
        trash = {face["id"] for face in progress.get_ignored_faces()}
    assigned = [face for p in persons for face in p.face_ids]
    assert len(assigned) == len(set(assigned))
    assert ids["trash"] in trash
    assert not trash & set(assigned)
    assert len({p.label for p in persons}) == len(persons)
    assert [p.label for p in persons if not p.trusted] == ["Person 1"]
    assert outside_faces(snapshot(db)) == outside_faces(before)


@pytest.mark.workflow("CLI-19", case="safety", kind="real")
def test_recluster_preview_refuses_a_missing_database(tmp_path: Path) -> None:
    result = cli(tmp_path, tmp_path / "typo.db", "faces", "recluster")

    assert result.returncode == 1
    assert "no database at" in result.stderr
    assert not (tmp_path / "typo.db").exists()
