"""A write that fails must not keep the write lock of the database.

sqlite3 opens a transaction before the statement runs. When the statement fails
and nobody rolls back, that transaction stays open, and every other connection
waits for it until its timeout: a dashboard blocks ``run``, for example.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB

_PHOTO = str(Path("/photos/a.jpg"))
_OTHER = str(Path("/photos/b.jpg"))
_TABLES = (
    "processed_images",
    "faces",
    "face_scanned_images",
    "persons",
    "judge_scores",
    "image_embeddings",
    "events",
    "dedup_groups",
    "dedup_members",
)
_DETECTION = FaceDetection(image_path=_PHOTO, bbox_x=1, bbox_y=1, bbox_w=9, bbox_h=9)
_VECTOR = np.ones(4, dtype=np.float32)


def _result() -> ImageResult:
    return ImageResult(file_path=_PHOTO, file_name="a.jpg", tags=["castle"])


def _judged() -> JudgeResult:
    return JudgeResult(
        file_path=_PHOTO, file_name="a.jpg", scores=JudgeScores(score=7), weighted_score=7
    )


@pytest.fixture
def db(tmp_path: Path):
    """One row in every table, and triggers that refuse each later change."""
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.mark_done(Path(_PHOTO), _result())
        db.insert_face(_PHOTO, _DETECTION)
        db.create_person("Alice")
        db.upsert_embedding(Path(_PHOTO), "clip", _VECTOR)
        db.reconcile_events(
            [
                {
                    "members": [_PHOTO],
                    "started_at": "2024-01-01",
                    "ended_at": "2024-01-01",
                    "place": None,
                    "trip": None,
                    "fallback_name": "Day",
                }
            ]
        )
        db.replace_unresolved_dedup_groups([("exact", [_PHOTO, _OTHER])], threshold=0)
        for table in _TABLES:
            for change in ("INSERT", "UPDATE", "DELETE"):
                db._conn.execute(
                    f"CREATE TRIGGER no_{change}_{table} BEFORE {change} ON {table} "
                    "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
                )
        db._conn.commit()
        yield db


_WRITES: dict[str, Callable[[ProgressDB], object]] = {
    "mark_done": lambda db: db.mark_done(Path(_PHOTO), _result()),
    "reset_all": lambda db: db.reset_all(),
    "reset_by_status": lambda db: db.reset_by_status("ok"),
    "update_missing_fields": lambda db: db.update_missing_fields(Path(_PHOTO), _result()),
    "insert_face": lambda db: db.insert_face(_PHOTO, _DETECTION),
    "mark_face_scanned": lambda db: db.mark_face_scanned(_PHOTO),
    "set_person_id": lambda db: db.set_person_id(1, 1),
    "create_person": lambda db: db.create_person("Bob"),
    "confirm_person": lambda db: db.confirm_person(1),
    "ignore_face": lambda db: db.ignore_face(1),
    "restore_face": lambda db: db.restore_face(1),
    "unassign_face": lambda db: db.unassign_face(1),
    "set_phash": lambda db: db.set_phash(_PHOTO, "ff"),
    "record_dedup_action": lambda db: db.record_dedup_action(1, _PHOTO, "move"),
    "clear_dedup_action": lambda db: db.clear_dedup_action(1, _PHOTO),
    "set_dedup_keep_path": lambda db: db.set_dedup_keep_path(1, _PHOTO),
    "mark_dedup_resolved": lambda db: db.mark_dedup_resolved(1, _PHOTO),
    "save_judge_result": lambda db: db.save_judge_result(_judged()),
    "rename_event": lambda db: db.rename_event(1, "Trip"),
    "set_event_name": lambda db: db.set_event_name(1, "Trip", "model"),
    "upsert_embedding": lambda db: db.upsert_embedding(Path(_PHOTO), "clip", _VECTOR),
    "clear_embeddings": lambda db: db.clear_embeddings(),
    "clear_embeddings of a model": lambda db: db.clear_embeddings("clip"),
}


@pytest.mark.parametrize("write", _WRITES.values(), ids=_WRITES.keys())
def test_another_connection_can_write_after_a_failed_write(db: ProgressDB, write) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        write(db)
    with contextlib.closing(sqlite3.connect(db.path, timeout=0)) as other:
        other.execute("CREATE TABLE written_by_another (x)")
        other.commit()
