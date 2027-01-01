"""The seeded library that the phase 2 library workflow tests share.

A helper, not a test module. It writes the database through ProgressDB, the way
``run`` does, and starts the real CLI with its own home directory. No model is
involved: tags, places and face embeddings are the seeded facts the commands are
compared with.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess  # nosec B404
from pathlib import Path

import numpy as np
from PIL import Image

from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import run_cli

OBIDOS = {
    "nearest_city": "Óbidos",
    "nearest_region": "Leiria",
    "nearest_country": "Portugal",
    "nearest_country_code": "pt",
    "gps_lat": 39.3606,
    "gps_lon": -9.157,
}
LISBOA = {
    "nearest_city": "Lisboa",
    "nearest_region": "Lisboa",
    "nearest_country": "Portugal",
    "nearest_country_code": "pt",
    "gps_lat": 38.7223,
    "gps_lon": -9.1393,
}
FIJI_EAST = {
    "nearest_city": "Taveuni",
    "nearest_country": "Fiji",
    "gps_lat": -16.9,
    "gps_lon": -179.8,
}
FIJI_WEST = {
    "nearest_city": "Savusavu",
    "nearest_country": "Fiji",
    "gps_lat": -16.8,
    "gps_lon": 179.3,
}

#: File name -> the fields ``run`` would have stored.
PHOTOS: dict[str, dict] = {
    "obidos-1.jpg": {
        **OBIDOS,
        "image_date": "2024-06-01 10:00:00",
        "tags": ["castle", "sunset"],
        "scene_category": "outdoor_travel",
    },
    "obidos-2.jpg": {
        **OBIDOS,
        "image_date": "2024-06-01 11:00:00",
        "tags": ["castle", "beach"],
        "has_text": True,
        "text_summary": "a street sign",
    },
    "obidos-clip.mp4": {
        **OBIDOS,
        "image_date": "2024-06-01 10:30:00",
        "tags": ["street", "óbidos"],
        "media_type": "video",
        "duration_sec": 4.2,
    },
    "lisbon-1.jpg": {
        **LISBOA,
        "image_date": "2024-06-15 12:00:00",
        "tags": ["beach", "sea"],
        "cleanup_class": "review",
    },
    "lisbon-2.jpg": {**LISBOA, "image_date": "2024-06-20 12:00:00", "tags": ["tram"]},
    "fiji-west.jpg": {**FIJI_WEST, "image_date": "2023-01-10 09:00:00", "tags": ["reef"]},
    "fiji-east.jpg": {**FIJI_EAST, "image_date": "2023-01-11 09:00:00", "tags": ["reef"]},
    # Coordinates, but the geocoder found no name for them.
    "unknown-place.jpg": {
        "gps_lat": 0.5,
        "gps_lon": 0.5,
        "image_date": "2022-03-03 08:00:00",
        "tags": ["sea"],
    },
    "undated.jpg": {"tags": ["castle"], "cleanup_class": "delete"},
    "failed.jpg": {"processing_status": "error", "error_message": "model crashed"},
}


def cli(home: Path, db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the real CLI against *db*, named the way a shell would name it."""
    return run_cli(*args, home=home, env={"PYIMGTAG_DB": str(db), "BROWSER": "true"})


def add_photo(db: ProgressDB, path: Path, **fields) -> str:
    """Create a small image file at *path* and record it as processed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        if path.suffix == ".jpg":
            Image.new("RGB", (32, 24), (90, 120, 150)).save(path)
        else:
            path.write_bytes(b"\x00" * 64)
    db.mark_done(path, ImageResult(file_path=str(path), file_name=path.name, **fields))
    return str(path)


def identity(index: int, jitter: int = 0) -> np.ndarray:
    """An embedding of person *index*. Two of one person are 0.07 apart, others 1.4."""
    vector = np.zeros(128)
    vector[index] = 1.0
    vector[64 + jitter % 64] += 0.05
    return vector


def add_face(db: ProgressDB, image_path: str, embedding: np.ndarray) -> int:
    face_id = db.insert_face(image_path, FaceDetection(image_path, 2, 2, 12, 12), embedding)
    db.mark_face_scanned(image_path)
    return face_id


def build_library(root: Path) -> tuple[Path, dict[str, str]]:
    """Write the library below *root*; return the database and name -> stored path."""
    db_path = root / "library.db"
    paths: dict[str, str] = {}
    with ProgressDB(db_path) as db:
        for name, fields in PHOTOS.items():
            paths[name] = add_photo(db, root / "photos" / name, **fields)
        for name, score in (("obidos-1.jpg", 9), ("lisbon-1.jpg", 6)):
            db.save_judge_result(
                JudgeResult(
                    file_path=paths[name],
                    file_name=name,
                    scores=JudgeScores(score=score, reason="seeded"),
                    weighted_score=score,
                )
            )
        ana = db.create_person("Ana", confirmed=True, trusted=True)
        db.set_person_id(add_face(db, paths["obidos-1.jpg"], identity(0)), ana)
        stranger = db.create_person("Person 1")
        db.set_person_id(add_face(db, paths["obidos-2.jpg"], identity(1)), stranger)
        db.ignore_face(add_face(db, paths["lisbon-1.jpg"], identity(2)))
    return db_path, paths


def copy_of(db: Path, directory: Path) -> Path:
    """A private copy of a seeded database, for a test that changes it."""
    target = directory / "copy.db"
    shutil.copyfile(db, target)
    return target


def snapshot(db: Path) -> dict[str, list[tuple]]:
    """Every row of every table, to show what a command did and did not change."""
    connection = sqlite3.connect(db)
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return {
            table: sorted(
                connection.execute(f'SELECT * FROM "{table}"').fetchall(),  # noqa: S608  # nosec B608
                key=repr,
            )
            for table in tables
        }
    finally:
        connection.close()
