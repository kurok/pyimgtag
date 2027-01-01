"""Tests for SQLite progress database."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

from pyimgtag.models import FaceDetection, ImageResult
from pyimgtag.progress_db import ProgressDB

# Latest schema version, derived from the migration table so version bumps
# cannot silently drift out of sync with these tests.
LATEST_SCHEMA_VERSION = max(ver for ver, _ in ProgressDB._MIGRATIONS)


class TestProgressDB:
    def test_creation_creates_table(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            row = db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='processed_images'"
            ).fetchone()
            assert row is not None

    def test_is_processed_unknown_file(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.is_processed(tmp_path / "nonexistent.jpg") is False

    def test_mark_done_and_is_processed(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = tmp_path / "photo.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
            result = ImageResult(
                file_path=str(img), file_name="photo.jpg", tags=["sunset", "beach"]
            )
            db.mark_done(img, result)
            assert db.is_processed(img) is True

    def test_is_processed_false_when_size_changes(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = tmp_path / "photo.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
            result = ImageResult(file_path=str(img), file_name="photo.jpg", tags=["tree"])
            db.mark_done(img, result)
            assert db.is_processed(img) is True
            # change file size
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 200)
            assert db.is_processed(img) is False

    def test_is_processed_false_when_mtime_changes(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = tmp_path / "photo.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
            result = ImageResult(file_path=str(img), file_name="photo.jpg", tags=["dog"])
            db.mark_done(img, result)
            assert db.is_processed(img) is True
            # touch to change mtime
            time.sleep(0.05)
            img.write_bytes(img.read_bytes())
            assert db.is_processed(img) is False

    def test_get_stats(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img1 = tmp_path / "ok.jpg"
            img1.write_bytes(b"\x00" * 50)
            img2 = tmp_path / "err.jpg"
            img2.write_bytes(b"\x00" * 50)
            ok_result = ImageResult(file_path=str(img1), file_name="ok.jpg", tags=["a"])
            db.mark_done(img1, ok_result)

            err_result = ImageResult(
                file_path=str(img2),
                file_name="err.jpg",
                processing_status="error",
                error_message="fail",
            )
            db.mark_done(img2, err_result)

            stats = db.get_stats()
            assert stats == {"total": 2, "ok": 1, "error": 1}

    def test_error_row_is_not_considered_processed(self, tmp_path):
        """Error rows must be eligible for retry — is_processed() returns False."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = tmp_path / "bad.jpg"
            img.write_bytes(b"\x00" * 10)
            result = ImageResult(
                file_path=str(img),
                file_name="bad.jpg",
                processing_status="error",
                error_message="Ollama timeout",
            )
            db.mark_done(img, result)
            assert db.is_processed(img) is False
            stats = db.get_stats()
            assert stats["error"] == 1

    def test_failure_then_retry(self, tmp_path):
        """A row stored with status='error' is retried — is_processed() returns False."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = tmp_path / "photo.jpg"
            img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 50)

            # First run failed
            err = ImageResult(
                file_path=str(img),
                file_name="photo.jpg",
                processing_status="error",
                error_message="Ollama timeout",
            )
            db.mark_done(img, err)
            assert db.is_processed(img) is False, "error rows must be retried, not skipped"

            # Retry succeeds — mark_done overwrites the row with status='ok'
            ok = ImageResult(
                file_path=str(img),
                file_name="photo.jpg",
                tags=["sunset"],
                processing_status="ok",
            )
            db.mark_done(img, ok)
            assert db.is_processed(img) is True

    def test_reset_all_empty_db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            count = db.reset_all()
            assert count == 0
            assert db.get_stats() == {"total": 0, "ok": 0, "error": 0}

    def test_reset_all_removes_all_rows(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img1 = tmp_path / "a.jpg"
            img1.write_bytes(b"\x00" * 10)
            img2 = tmp_path / "b.jpg"
            img2.write_bytes(b"\x00" * 10)
            db.mark_done(img1, ImageResult(file_path=str(img1), file_name="a.jpg", tags=[]))
            db.mark_done(img2, ImageResult(file_path=str(img2), file_name="b.jpg", tags=[]))
            assert db.get_stats()["total"] == 2

            count = db.reset_all()
            assert count == 2
            assert db.get_stats()["total"] == 0

    def test_reset_by_status_empty_db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            count = db.reset_by_status("error")
            assert count == 0

    def test_reset_by_status_removes_only_matching(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img_ok = tmp_path / "ok.jpg"
            img_ok.write_bytes(b"\x00" * 10)
            img_err = tmp_path / "err.jpg"
            img_err.write_bytes(b"\x00" * 10)
            db.mark_done(img_ok, ImageResult(file_path=str(img_ok), file_name="ok.jpg", tags=["a"]))
            db.mark_done(
                img_err,
                ImageResult(
                    file_path=str(img_err),
                    file_name="err.jpg",
                    processing_status="error",
                    error_message="fail",
                ),
            )

            count = db.reset_by_status("error")
            assert count == 1

            stats = db.get_stats()
            assert stats["total"] == 1
            assert stats["ok"] == 1
            assert stats["error"] == 0

    def test_reset_by_status_no_match_returns_zero(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = tmp_path / "ok.jpg"
            img.write_bytes(b"\x00" * 10)
            db.mark_done(img, ImageResult(file_path=str(img), file_name="ok.jpg", tags=[]))
            count = db.reset_by_status("error")
            assert count == 0
            assert db.get_stats()["total"] == 1

    def test_context_manager_closes_connection(self, tmp_path):
        db_path = tmp_path / "cm.db"
        img = tmp_path / "img.jpg"
        img.write_bytes(b"\x00" * 10)
        with ProgressDB(db_path=db_path) as db:
            db.mark_done(img, ImageResult(file_path=str(img), file_name="img.jpg", tags=[]))
        # After __exit__, connection should be closed; further ops raise ProgrammingError
        with pytest.raises(Exception):
            db._conn.execute("SELECT 1")


_NEW_COLUMN_NAMES = {
    "scene_category",
    "emotional_tone",
    "cleanup_class",
    "has_text",
    "text_summary",
    "event_hint",
    "significance",
}


class TestSchemaVersioning:
    """Tests for PRAGMA user_version tracking and incremental migrations."""

    def _column_names(self, conn: sqlite3.Connection, table: str = "processed_images") -> set[str]:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _table_exists(self, conn: sqlite3.Connection, table: str) -> bool:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        return row is not None

    def _user_version(self, conn: sqlite3.Connection) -> int:
        return conn.execute("PRAGMA user_version").fetchone()[0]

    def test_fresh_db_is_at_latest_version(self, tmp_path):
        """A brand-new database must be fully migrated to the latest version."""
        with ProgressDB(db_path=tmp_path / "v3.db") as db:
            assert self._user_version(db._conn) == LATEST_SCHEMA_VERSION

    def test_fresh_db_has_all_new_columns(self, tmp_path):
        """All version-2 columns must be present in a fresh database."""
        with ProgressDB(db_path=tmp_path / "v3.db") as db:
            cols = self._column_names(db._conn)
            assert _NEW_COLUMN_NAMES.issubset(cols)

    def test_fresh_db_has_face_tables(self, tmp_path):
        """A fresh database must have faces and persons tables."""
        with ProgressDB(db_path=tmp_path / "v3.db") as db:
            assert self._table_exists(db._conn, "faces")
            assert self._table_exists(db._conn, "persons")
            face_cols = self._column_names(db._conn, "faces")
            assert {
                "id",
                "image_path",
                "bbox_x",
                "bbox_y",
                "bbox_w",
                "bbox_h",
                "confidence",
                "embedding",
                "person_id",
            }.issubset(face_cols)
            person_cols = self._column_names(db._conn, "persons")
            assert {"id", "label", "confirmed"}.issubset(person_cols)

    def test_v1_db_migrates_to_v3_on_open(self, tmp_path):
        """A database stuck at version 1 must be upgraded through v2 and v3."""
        db_path = tmp_path / "old.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE processed_images (
                file_path    TEXT PRIMARY KEY,
                file_size    INTEGER,
                file_mtime   REAL,
                tags         TEXT,
                scene_summary TEXT,
                processed_at TEXT,
                status       TEXT,
                error_message TEXT
            )
            """
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        with ProgressDB(db_path=db_path) as db:
            assert self._user_version(db._conn) == LATEST_SCHEMA_VERSION
            assert _NEW_COLUMN_NAMES.issubset(self._column_names(db._conn))
            assert self._table_exists(db._conn, "faces")
            assert self._table_exists(db._conn, "persons")

    def test_v2_db_migrates_to_v3_on_open(self, tmp_path):
        """A database at version 2 must gain face tables on open."""
        db_path = tmp_path / "v2.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY, file_size INTEGER, file_mtime REAL,
                tags TEXT, scene_summary TEXT, processed_at TEXT, status TEXT,
                error_message TEXT, scene_category TEXT, emotional_tone TEXT,
                cleanup_class TEXT, has_text INTEGER DEFAULT 0, text_summary TEXT,
                event_hint TEXT, significance TEXT
            )
            """
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        conn.close()

        with ProgressDB(db_path=db_path) as db:
            assert self._user_version(db._conn) == LATEST_SCHEMA_VERSION
            assert self._table_exists(db._conn, "faces")
            assert self._table_exists(db._conn, "persons")

    def test_user_version_is_set_correctly_after_migration(self, tmp_path):
        """PRAGMA user_version must equal the latest version after full migration from v1."""
        db_path = tmp_path / "check_version.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY,
                file_size INTEGER,
                file_mtime REAL,
                tags TEXT,
                scene_summary TEXT,
                processed_at TEXT,
                status TEXT,
                error_message TEXT
            )
            """
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        with ProgressDB(db_path=db_path):
            pass

        raw = sqlite3.connect(str(db_path))
        try:
            assert raw.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
        finally:
            raw.close()

    def test_migrations_are_idempotent(self, tmp_path):
        """Opening an already-migrated database a second time must not raise."""
        db_path = tmp_path / "idempotent.db"
        with ProgressDB(db_path=db_path):
            pass

        with ProgressDB(db_path=db_path) as db2:
            assert self._user_version(db2._conn) == LATEST_SCHEMA_VERSION
            assert _NEW_COLUMN_NAMES.issubset(self._column_names(db2._conn))
            assert self._table_exists(db2._conn, "faces")
            assert self._table_exists(db2._conn, "persons")

    def test_v9_indexes_created(self, tmp_path):
        """Migration v9 must create indexes on status, cleanup_class, processed_at."""
        with ProgressDB(db_path=tmp_path / "v9.db") as db:
            indexes = {
                row[1]
                for row in db._conn.execute(
                    "SELECT * FROM sqlite_master WHERE type='index' AND tbl_name='processed_images'"
                ).fetchall()
            }
        assert "idx_pi_status" in indexes
        assert "idx_pi_cleanup" in indexes
        assert "idx_pi_date" in indexes


class TestGetCleanupCandidates:
    def _make_image(self, tmp_path, name: str):
        img = tmp_path / name
        img.write_bytes(b"\x00" * 10)
        return img

    def test_returns_only_delete_by_default(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img_del = self._make_image(tmp_path, "del.jpg")
            img_rev = self._make_image(tmp_path, "rev.jpg")
            img_keep = self._make_image(tmp_path, "keep.jpg")
            db.mark_done(
                img_del,
                ImageResult(
                    file_path=str(img_del), file_name="del.jpg", cleanup_class="delete", tags=["a"]
                ),
            )
            db.mark_done(
                img_rev,
                ImageResult(
                    file_path=str(img_rev), file_name="rev.jpg", cleanup_class="review", tags=["b"]
                ),
            )
            db.mark_done(
                img_keep,
                ImageResult(
                    file_path=str(img_keep),
                    file_name="keep.jpg",
                    cleanup_class="keep",
                    tags=["c"],
                ),
            )
            candidates = db.get_cleanup_candidates()
            assert len(candidates) == 1
            assert candidates[0]["cleanup_class"] == "delete"
            assert candidates[0]["file_name"] == "del.jpg"

    def test_returns_delete_and_review_with_include_review(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img_del = self._make_image(tmp_path, "del.jpg")
            img_rev = self._make_image(tmp_path, "rev.jpg")
            img_keep = self._make_image(tmp_path, "keep.jpg")
            db.mark_done(
                img_del,
                ImageResult(
                    file_path=str(img_del), file_name="del.jpg", cleanup_class="delete", tags=["a"]
                ),
            )
            db.mark_done(
                img_rev,
                ImageResult(
                    file_path=str(img_rev), file_name="rev.jpg", cleanup_class="review", tags=["b"]
                ),
            )
            db.mark_done(
                img_keep,
                ImageResult(
                    file_path=str(img_keep),
                    file_name="keep.jpg",
                    cleanup_class="keep",
                    tags=["c"],
                ),
            )
            candidates = db.get_cleanup_candidates(include_review=True)
            classes = {c["cleanup_class"] for c in candidates}
            assert classes == {"delete", "review"}
            assert len(candidates) == 2

    def test_does_not_return_keep_entries(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img_keep = self._make_image(tmp_path, "keep.jpg")
            db.mark_done(
                img_keep,
                ImageResult(
                    file_path=str(img_keep),
                    file_name="keep.jpg",
                    cleanup_class="keep",
                    tags=["landscape"],
                ),
            )
            candidates = db.get_cleanup_candidates(include_review=True)
            assert candidates == []

    def test_raises_on_unmigrated_db_without_cleanup_class(self, tmp_path):
        """An unmigrated DB lacking cleanup_class must raise, not silently return [].

        ProgressDB.__init__ always migrates, so this path is unreachable in
        production. The test documents that the old silent-swallow behaviour
        (``except sqlite3.Error: return []``) has been intentionally removed —
        real schema errors must propagate so callers can diagnose them.
        """
        db_path = tmp_path / "old.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY,
                file_size INTEGER,
                file_mtime REAL,
                tags TEXT,
                scene_summary TEXT,
                processed_at TEXT,
                status TEXT,
                error_message TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO processed_images (file_path, tags, status) VALUES (?, ?, ?)",
            ("/old/photo.jpg", '["a"]', "ok"),
        )
        conn.commit()
        conn.close()

        # Bypass ProgressDB.__init__ to avoid auto-migration adding the column.
        raw = sqlite3.connect(str(db_path))
        db = ProgressDB.__new__(ProgressDB)
        db._path = db_path
        db._conn = raw
        try:
            with pytest.raises(sqlite3.OperationalError):
                db.get_cleanup_candidates()
        finally:
            raw.close()

    def test_returned_dict_fields_are_correct(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = self._make_image(tmp_path, "photo.jpg")
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name="photo.jpg",
                    cleanup_class="delete",
                    tags=["sunset", "beach"],
                    scene_summary="A beautiful sunset",
                ),
            )
            candidates = db.get_cleanup_candidates()
            assert len(candidates) == 1
            item = candidates[0]
            assert item["file_path"] == str(img)
            assert item["file_name"] == "photo.jpg"
            assert item["cleanup_class"] == "delete"
            assert item["tags"] is not None
            assert "image_date" in item
            assert "nearest_city" in item
            assert "nearest_country" in item

    def test_returns_real_image_date_and_location(self, tmp_path):
        """image_date must be the photo capture date (not processed_at) and the
        stored nearest_city/nearest_country must round-trip, not be hardcoded None.

        Regression test: get_cleanup_candidates used to return processed_at under
        the image_date key and literal None for nearest_city/nearest_country.
        """
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = self._make_image(tmp_path, "photo.jpg")
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name="photo.jpg",
                    cleanup_class="delete",
                    tags=["a"],
                    image_date="2020-01-02T03:04:05",
                    nearest_city="Kyiv",
                    nearest_country="Ukraine",
                ),
            )
            processed_at = db._conn.execute(
                "SELECT processed_at FROM processed_images WHERE file_path = ?",
                (str(img),),
            ).fetchone()[0]

            (item,) = db.get_cleanup_candidates()
            assert item["image_date"] == "2020-01-02T03:04:05"
            assert item["image_date"] != processed_at
            assert item["nearest_city"] == "Kyiv"
            assert item["nearest_country"] == "Ukraine"

    def test_image_date_and_location_none_when_unset(self, tmp_path):
        """Rows without a capture date or geocode still return None for those keys."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = self._make_image(tmp_path, "photo.jpg")
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name="photo.jpg",
                    cleanup_class="delete",
                    tags=["a"],
                ),
            )
            (item,) = db.get_cleanup_candidates()
            assert item["image_date"] is None
            assert item["nearest_city"] is None
            assert item["nearest_country"] is None


class TestReviewMethods:
    """Tests for review UI query and update methods."""

    def _populate(self, db: ProgressDB, tmp_path) -> list[str]:
        """Insert 3 images with varied metadata. Returns list of file_path strings."""
        paths = []
        specs = [
            ("a.jpg", ["sunset", "beach"], "A warm sunset.", "delete"),
            ("b.jpg", ["dog", "park"], "A dog running.", "review"),
            ("c.jpg", ["mountain"], "Snowy peaks.", None),
        ]
        for name, tags, summary, cleanup in specs:
            img = tmp_path / name
            img.write_bytes(b"\x00" * 10)
            result = ImageResult(
                file_path=str(img),
                file_name=name,
                tags=tags,
                scene_summary=summary,
                cleanup_class=cleanup,
            )
            db.mark_done(img, result)
            paths.append(str(img))
        return paths

    def test_get_images_returns_all(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.get_images(limit=10)
            assert len(rows) == 3

    def test_get_images_pagination(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            page1 = db.get_images(limit=2, offset=0)
            page2 = db.get_images(limit=2, offset=2)
            assert len(page1) == 2
            assert len(page2) == 1
            assert page1[0]["file_path"] != page2[0]["file_path"]

    def test_get_images_filter_cleanup(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.get_images(cleanup_class="delete")
            assert len(rows) == 1
            assert rows[0]["cleanup_class"] == "delete"

    def test_get_images_name_sort_uses_basename_not_path(self, tmp_path):
        """Regression: name_asc/name_desc sorted by LOWER(file_path), so the
        directory prefix dominated and the "Name (A→Z)" option was just a
        case-insensitive path sort. It must order by file basename."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            specs = [("zz_dir", "aaa.jpg"), ("aa_dir", "zzz.jpg"), ("mm_dir", "MMM.jpg")]
            for dirname, name in specs:
                img = tmp_path / dirname / name
                img.parent.mkdir(exist_ok=True)
                img.write_bytes(b"\x00" * 10)
                db.mark_done(img, ImageResult(file_path=str(img), file_name=name))
            ascending = [row["file_path"] for row in db.get_images(sort="name_asc")]
            assert [Path(p).name for p in ascending] == ["aaa.jpg", "MMM.jpg", "zzz.jpg"]
            descending = [row["file_path"] for row in db.get_images(sort="name_desc")]
            assert descending == list(reversed(ascending))

    def test_get_images_dict_has_tags_list(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.get_images()
            for row in rows:
                assert "tags_list" in row
                assert isinstance(row["tags_list"], list)
                # Regression: ``tags`` used to be the raw JSON string, which
                # the review UI iterated character-by-character and rendered
                # each character as its own chip. It must now be a parsed
                # list, equal to ``tags_list``.
                assert isinstance(row["tags"], list)
                assert row["tags"] == row["tags_list"]

    def test_count_images_total(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            assert db.count_images() == 3

    def test_count_images_filter(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            assert db.count_images(cleanup_class="delete") == 1
            assert db.count_images(cleanup_class="review") == 1
            assert db.count_images(cleanup_class="nonexistent") == 0

    def test_get_image_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._populate(db, tmp_path)
            row = db.get_image(paths[0])
            assert row is not None
            assert row["file_path"] == paths[0]
            assert row["tags_list"] == ["sunset", "beach"]
            assert row["cleanup_class"] == "delete"

    def test_get_image_not_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_image("/nonexistent/path.jpg") is None

    def test_update_image_tags(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._populate(db, tmp_path)
            db.update_image_tags(paths[0], ["new", "tags"])
            row = db.get_image(paths[0])
            assert row is not None
            assert row["tags_list"] == ["new", "tags"]

    def test_update_image_cleanup_set(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._populate(db, tmp_path)
            db.update_image_cleanup(paths[2], "delete")
            row = db.get_image(paths[2])
            assert row is not None
            assert row["cleanup_class"] == "delete"

    def test_update_image_cleanup_clear(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._populate(db, tmp_path)
            db.update_image_cleanup(paths[0], None)
            row = db.get_image(paths[0])
            assert row is not None
            assert row["cleanup_class"] is None


class TestFaceDB:
    """Tests for face pipeline database methods."""

    def test_insert_face_returns_id(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="/img/a.jpg",
                bbox_x=10,
                bbox_y=20,
                bbox_w=50,
                bbox_h=60,
                confidence=0.95,
            )
            face_id = db.insert_face("/img/a.jpg", det)
            assert isinstance(face_id, int)
            assert face_id >= 1

    def test_insert_face_with_embedding(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(image_path="/img/a.jpg", bbox_x=0, bbox_y=0, bbox_w=64, bbox_h=64)
            emb = np.random.rand(128).astype(np.float64)
            face_id = db.insert_face("/img/a.jpg", det, embedding=emb)
            results = db.get_all_embeddings()
            assert len(results) == 1
            assert results[0][0] == face_id
            np.testing.assert_array_almost_equal(results[0][1], emb)

    def test_get_faces_for_image(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det1 = FaceDetection(
                image_path="/img/a.jpg", bbox_x=10, bbox_y=20, bbox_w=50, bbox_h=60
            )
            det2 = FaceDetection(
                image_path="/img/a.jpg", bbox_x=100, bbox_y=200, bbox_w=50, bbox_h=60
            )
            det3 = FaceDetection(image_path="/img/b.jpg", bbox_x=5, bbox_y=5, bbox_w=30, bbox_h=30)
            db.insert_face("/img/a.jpg", det1)
            db.insert_face("/img/a.jpg", det2)
            db.insert_face("/img/b.jpg", det3)

            faces_a = db.get_faces_for_image("/img/a.jpg")
            assert len(faces_a) == 2
            assert faces_a[0]["bbox_x"] == 10
            assert faces_a[1]["bbox_x"] == 100

            faces_b = db.get_faces_for_image("/img/b.jpg")
            assert len(faces_b) == 1

    def test_get_faces_for_image_empty(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_faces_for_image("/nonexistent.jpg") == []

    def test_get_all_embeddings_skips_null(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det1 = FaceDetection(image_path="/img/a.jpg")
            det2 = FaceDetection(image_path="/img/b.jpg")
            db.insert_face("/img/a.jpg", det1, embedding=np.ones(128))
            db.insert_face("/img/b.jpg", det2)  # no embedding
            results = db.get_all_embeddings()
            assert len(results) == 1

    def test_create_person_and_assign(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(image_path="/img/a.jpg")
            face_id = db.insert_face("/img/a.jpg", det)
            person_id = db.create_person(label="Alice")
            db.set_person_id(face_id, person_id)

            faces = db.get_faces_for_image("/img/a.jpg")
            assert faces[0]["person_id"] == person_id

    def test_get_persons(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det1 = FaceDetection(image_path="/img/a.jpg")
            det2 = FaceDetection(image_path="/img/b.jpg")
            f1 = db.insert_face("/img/a.jpg", det1)
            f2 = db.insert_face("/img/b.jpg", det2)
            pid = db.create_person(label="Bob", confirmed=True)
            db.set_person_id(f1, pid)
            db.set_person_id(f2, pid)

            persons = db.get_persons()
            assert len(persons) == 1
            assert persons[0].label == "Bob"
            assert persons[0].confirmed is True
            assert set(persons[0].face_ids) == {f1, f2}

    def test_update_person_label(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Unknown_1")
            db.update_person_label(pid, "Charlie")
            persons = db.get_persons()
            assert persons[0].label == "Charlie"

    def test_get_face_count(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_face_count() == 0
            db.insert_face("/a.jpg", FaceDetection())
            db.insert_face("/b.jpg", FaceDetection())
            assert db.get_face_count() == 2

    def test_embedding_roundtrip_precision(self, tmp_path):
        """Embedding blob serialization must preserve float64 precision."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            original = np.array([1.0 / 3.0, np.pi, -0.0, 1e-300, 1e300] + [0.0] * 123)
            db.insert_face("/img/a.jpg", FaceDetection(), embedding=original)
            results = db.get_all_embeddings()
            np.testing.assert_array_equal(results[0][1], original)


def _make_image(tmp_path, name: str):
    img = tmp_path / name
    img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
    return img


class TestMigrationV4:
    def test_fresh_db_is_at_latest_version(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            ver = db._conn.execute("PRAGMA user_version").fetchone()[0]
            assert ver == LATEST_SCHEMA_VERSION

    def test_fresh_db_has_location_columns(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            cols = {
                row[1] for row in db._conn.execute("PRAGMA table_info(processed_images)").fetchall()
            }
            assert "nearest_city" in cols
            assert "nearest_region" in cols
            assert "nearest_country" in cols

    def test_mark_done_stores_location(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = _make_image(tmp_path, "photo.jpg")
            result = ImageResult(
                file_path=str(img),
                file_name="photo.jpg",
                tags=["nature"],
                nearest_city="Lviv",
                nearest_region="Lviv Oblast",
                nearest_country="Ukraine",
            )
            db.mark_done(img, result)
            row = db._conn.execute(
                "SELECT nearest_city, nearest_region, nearest_country "
                "FROM processed_images WHERE file_path = ?",
                (str(img),),
            ).fetchone()
            assert row[0] == "Lviv"
            assert row[1] == "Lviv Oblast"
            assert row[2] == "Ukraine"

    def test_v3_db_migrates_to_v4(self, tmp_path):
        db_path = tmp_path / "test.db"
        # Build a v3 database manually (must include persons/faces created by real v3 migration)
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY, file_size INTEGER, file_mtime REAL,
                tags TEXT, scene_summary TEXT, processed_at TEXT, status TEXT,
                error_message TEXT, scene_category TEXT, emotional_tone TEXT,
                cleanup_class TEXT, has_text INTEGER DEFAULT 0, text_summary TEXT,
                event_hint TEXT, significance TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE persons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL DEFAULT '',
                confirmed INTEGER NOT NULL DEFAULT 0
            )"""
        )
        conn.execute(
            """CREATE TABLE faces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                image_path TEXT NOT NULL,
                bbox_x INTEGER NOT NULL DEFAULT 0,
                bbox_y INTEGER NOT NULL DEFAULT 0,
                bbox_w INTEGER NOT NULL DEFAULT 0,
                bbox_h INTEGER NOT NULL DEFAULT 0,
                confidence REAL NOT NULL DEFAULT 0.0,
                embedding BLOB,
                person_id INTEGER REFERENCES persons(id)
            )"""
        )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
        conn.close()

        with ProgressDB(db_path=db_path) as db:
            ver = db._conn.execute("PRAGMA user_version").fetchone()[0]
            assert ver == LATEST_SCHEMA_VERSION
            cols = {
                row[1] for row in db._conn.execute("PRAGMA table_info(processed_images)").fetchall()
            }
            assert "nearest_city" in cols


class TestQueryImages:
    def _populate(self, db: ProgressDB, tmp_path) -> None:
        images = [
            (
                "a.jpg",
                ["cat", "indoor"],
                "tabby on couch",
                None,
                False,
                "home",
                "UA",
                "indoor_home",
                "ok",
            ),
            (
                "b.jpg",
                ["cat", "outdoor"],
                "cat in garden",
                "review",
                False,
                "Kyiv",
                "UA",
                "outdoor_leisure",
                "ok",
            ),
            (
                "c.jpg",
                ["dog", "outdoor"],
                "labrador running",
                "delete",
                False,
                "Berlin",
                "DE",
                "outdoor_travel",
                "ok",
            ),
            (
                "d.jpg",
                ["cat", "sign"],
                "street sign with text",
                None,
                True,
                "Paris",
                "FR",
                "indoor_home",
                "error",
            ),
        ]
        for name, tags, summary, cleanup, has_text, city, country, scene_cat, status in images:
            img = _make_image(tmp_path, name)
            result = ImageResult(
                file_path=str(img),
                file_name=name,
                tags=tags,
                scene_summary=summary,
                cleanup_class=cleanup,
                has_text=has_text,
                nearest_city=city,
                nearest_country=country,
                scene_category=scene_cat,
                processing_status=status,
            )
            db.mark_done(img, result)

    def test_query_no_filters_returns_all(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images()
            assert len(rows) == 4

    def test_query_by_tag_exact(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(tag="cat")
            assert len(rows) == 3
            for r in rows:
                assert "cat" in r["tags_list"]

    def test_query_by_tag_substring(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(tag="sig")  # matches "sign" only
            assert len(rows) == 1
            assert "sign" in rows[0]["tags_list"]

    def test_query_has_text_true(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(has_text=True)
            assert len(rows) == 1
            assert rows[0]["file_name"] == "d.jpg"

    def test_query_has_text_false(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(has_text=False)
            assert len(rows) == 3

    def test_query_by_cleanup_class(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(cleanup_class="delete")
            assert len(rows) == 1
            assert rows[0]["cleanup_class"] == "delete"

    def test_query_by_city(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(city="kyiv")
            assert len(rows) == 1
            assert rows[0]["nearest_city"] == "Kyiv"

    def test_query_by_country(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(country="UA")
            assert len(rows) == 2

    def test_query_combined_filters(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(tag="cat", country="UA")
            assert len(rows) == 2

    def test_query_limit(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(limit=2)
            assert len(rows) == 2

    def test_query_returns_location_fields(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(city="Paris")
            assert len(rows) == 1
            assert rows[0]["nearest_city"] == "Paris"
            assert rows[0]["nearest_country"] == "FR"

    def test_query_no_match_returns_empty(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(tag="unicorn")
            assert rows == []

    def test_query_by_scene_category(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(scene_category="indoor_home")
            assert len(rows) == 2
            for r in rows:
                assert r["scene_category"] == "indoor_home"

    def test_query_by_status(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.query_images(status="error")
            assert len(rows) == 1
            rows_ok = db.query_images(status="ok")
            assert len(rows_ok) == 3

    def test_query_row_to_dict_malformed_json(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db._conn.execute(
                "INSERT INTO processed_images (file_path, tags, status) VALUES (?, ?, ?)",
                ("/bad/tags.jpg", "not-valid-json", "ok"),
            )
            db._conn.commit()
            rows = db.query_images()
            bad = next(r for r in rows if r["file_path"] == "/bad/tags.jpg")
            assert bad["tags_list"] == []

    def test_query_returns_image_date(self, tmp_path):
        """`image_date` from EXIF round-trips through mark_done → query."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = _make_image(tmp_path, "shot.jpg")
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name="shot.jpg",
                    tags=[],
                    image_date="2025-09-12T08:30:00",
                    processing_status="ok",
                ),
            )
            rows = db.query_images()
            assert len(rows) == 1
            assert rows[0]["image_date"] == "2025-09-12T08:30:00"

    def test_query_image_date_none_when_not_set(self, tmp_path):
        """Rows from before migration v8 surface image_date=None, never KeyError."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = _make_image(tmp_path, "no-exif.jpg")
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name="no-exif.jpg",
                    tags=[],
                    processing_status="ok",
                ),
            )
            rows = db.query_images()
            assert rows[0]["image_date"] is None

    def test_query_sort_shot_desc_orders_by_capture(self, tmp_path):
        """`sort=shot_desc` orders by image_date DESC, NULLs last."""
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            for name, date in [
                ("old.jpg", "2020-01-01T00:00:00"),
                ("new.jpg", "2025-06-15T12:00:00"),
                ("missing.jpg", None),
            ]:
                img = _make_image(tmp_path, name)
                db.mark_done(
                    img,
                    ImageResult(
                        file_path=str(img),
                        file_name=name,
                        tags=[],
                        image_date=date,
                        processing_status="ok",
                    ),
                )
            rows = db.query_images(sort="shot_desc")
            assert [r["file_name"] for r in rows] == ["new.jpg", "old.jpg", "missing.jpg"]


class TestGetImagesFilters:
    def _populate(self, db: ProgressDB, tmp_path) -> None:
        specs = [
            ("x.jpg", "ok", "delete"),
            ("y.jpg", "ok", "review"),
            ("z.jpg", "error", None),
        ]
        for name, status, cleanup in specs:
            img = _make_image(tmp_path, name)
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name=name,
                    tags=[],
                    processing_status=status,
                    cleanup_class=cleanup,
                ),
            )

    def test_get_images_filter_by_status(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.get_images(status="error")
            assert len(rows) == 1
            assert rows[0]["status"] == "error"

    def test_get_images_filter_by_status_and_cleanup(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            rows = db.get_images(status="ok", cleanup_class="delete")
            assert len(rows) == 1
            assert rows[0]["cleanup_class"] == "delete"

    def test_count_images_filter_by_status(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            assert db.count_images(status="ok") == 2
            assert db.count_images(status="error") == 1

    def test_count_images_filter_by_cleanup_class(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            assert db.count_images(cleanup_class="delete") == 1
            assert db.count_images(cleanup_class="review") == 1

    def test_image_row_to_dict_malformed_json(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db._conn.execute(
                "INSERT INTO processed_images (file_path, tags, status) VALUES (?, ?, ?)",
                ("/broken/img.jpg", "{not json}", "ok"),
            )
            db._conn.commit()
            rows = db.get_images()
            bad = next(r for r in rows if r["file_path"] == "/broken/img.jpg")
            assert bad["tags_list"] == []


class TestTagCounts:
    def _populate(self, db: ProgressDB, tmp_path) -> None:
        data = [
            ("a.jpg", ["cat", "indoor"]),
            ("b.jpg", ["cat", "outdoor"]),
            ("c.jpg", ["dog", "outdoor"]),
        ]
        for name, tags in data:
            img = _make_image(tmp_path, name)
            db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))

    def test_get_tag_counts_returns_all_tags(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            counts = dict(db.get_tag_counts())
            assert counts["cat"] == 2
            assert counts["outdoor"] == 2
            assert counts["dog"] == 1
            assert counts["indoor"] == 1

    def test_get_tag_counts_sorted_by_count_desc(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            counts = db.get_tag_counts()
            values = [c for _, c in counts]
            assert values == sorted(values, reverse=True)

    def test_get_tag_counts_empty_db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_tag_counts() == []


class TestRenameTag:
    def _populate(self, db: ProgressDB, tmp_path) -> None:
        data = [
            ("a.jpg", ["cat", "indoor"]),
            ("b.jpg", ["cat", "outdoor"]),
            ("c.jpg", ["dog", "outdoor"]),
        ]
        for name, tags in data:
            img = _make_image(tmp_path, name)
            db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))

    def test_rename_updates_matching_images(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.rename_tag("cat", "feline")
            assert count == 2
            rows = db.query_images(tag="feline")
            assert len(rows) == 2

    def test_rename_removes_old_tag(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            db.rename_tag("cat", "feline")
            rows = db.query_images(tag="cat")
            assert rows == []

    def test_rename_skips_unrelated_images(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.rename_tag("cat", "feline")
            # dog image is unaffected
            rows = db.query_images(tag="dog")
            assert len(rows) == 1
            assert count == 2

    def test_rename_case_insensitive(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.rename_tag("CAT", "feline")
            assert count == 2

    def test_rename_deduplicates_when_new_tag_already_present(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = _make_image(tmp_path, "x.jpg")
            db.mark_done(
                img, ImageResult(file_path=str(img), file_name="x.jpg", tags=["cat", "feline"])
            )
            db.rename_tag("cat", "feline")
            rows = db.query_images(tag="feline")
            assert len(rows[0]["tags_list"]) == 1

    def test_rename_returns_zero_when_tag_not_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.rename_tag("unicorn", "rainbow")
            assert count == 0


class TestTagsWithCapitalsAndAccents:
    """Counts and changes know a tag by the rule of ``query --tag``."""

    @pytest.fixture()
    def db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            for name, tags in {
                "a.jpg": ["Óbidos", "castle"],
                "b.jpg": ["óbidos", "Porto"],
                "c.jpg": ["ÓBIDOS", "óbidos"],
            }.items():
                img = _make_image(tmp_path, name)
                db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))
            yield db

    @staticmethod
    def _tags(db) -> dict[str, list[str]]:
        return {row["file_name"]: row["tags_list"] for row in db.query_images()}

    def test_one_tag_is_counted_once_per_photo(self, db):
        assert db.get_tag_counts() == [("óbidos", 3), ("castle", 1), ("porto", 1)]
        assert len(db.query_images(tag="Óbidos")) == 3

    def test_insights_count_the_same_way(self, db):
        content = db.get_insights()["content"]
        assert content["unique_tags"] == 3
        assert content["top_tags"][0] == {"value": "óbidos", "count": 3}

    def test_rename_changes_as_many_photos_as_were_counted(self, db):
        assert db.rename_tag("ÓBIDOS", "town") == 3
        assert self._tags(db) == {
            "a.jpg": ["town", "castle"],
            "b.jpg": ["town", "Porto"],
            "c.jpg": ["town"],
        }

    def test_merge_and_delete_keep_the_other_tags(self, db):
        assert db.merge_tags("castle", "ÓBIDOS") == 1
        assert db.delete_tag("óbidos") == 3
        assert self._tags(db) == {"a.jpg": [], "b.jpg": ["Porto"], "c.jpg": []}

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (["Porto", "castle"], ["Porto", "fortress"]),
            (["castle", "Fortress"], ["Fortress"]),
            (["Fortress", "castle", "Castle"], ["Fortress"]),
            (["Castle", "Sea", "castle", "sea"], ["fortress", "Sea", "sea"]),
        ],
    )
    def test_rename_leaves_the_other_tags_as_they_are(self, tmp_path, before, after):
        with ProgressDB(db_path=tmp_path / "other.db") as db:
            img = _make_image(tmp_path, "x.jpg")
            db.mark_done(img, ImageResult(file_path=str(img), file_name="x.jpg", tags=before))
            assert db.rename_tag("castle", "fortress") == 1
            assert self._tags(db) == {"x.jpg": after}

    @pytest.mark.parametrize("new", ["castle", "CASTLE"])
    def test_rename_to_another_spelling_keeps_the_tag(self, tmp_path, new):
        """The commands refuse this, but a caller of the method must not lose the tag."""
        with ProgressDB(db_path=tmp_path / "other.db") as db:
            img = _make_image(tmp_path, "x.jpg")
            tags = ["Sea", "Castle", "castle"]
            db.mark_done(img, ImageResult(file_path=str(img), file_name="x.jpg", tags=tags))
            assert db.rename_tag("Castle", new) == 1
            assert self._tags(db) == {"x.jpg": ["Sea", "castle"]}


class TestDeleteTag:
    def _populate(self, db: ProgressDB, tmp_path) -> None:
        data = [
            ("a.jpg", ["cat", "indoor"]),
            ("b.jpg", ["cat", "outdoor"]),
            ("c.jpg", ["dog", "outdoor"]),
        ]
        for name, tags in data:
            img = _make_image(tmp_path, name)
            db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))

    def test_delete_removes_tag_from_matching_images(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.delete_tag("cat")
            assert count == 2
            rows = db.query_images(tag="cat")
            assert rows == []

    def test_delete_leaves_other_tags_intact(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            db.delete_tag("cat")
            rows = db.query_images(tag="indoor")
            assert len(rows) == 1

    def test_delete_case_insensitive(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.delete_tag("CAT")
            assert count == 2

    def test_delete_returns_zero_when_not_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.delete_tag("unicorn")
            assert count == 0


class TestPersonSourceTrusted:
    def test_migration_adds_source_column(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            cols = [r[1] for r in db._conn.execute("PRAGMA table_info(persons)").fetchall()]
        assert "source" in cols
        assert "trusted" in cols

    def test_create_person_defaults(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Alice")
            persons = db.get_persons()
        p = next(p for p in persons if p.person_id == pid)
        assert p.source == "auto"
        assert p.trusted is False

    def test_create_person_photos_source(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Bob", source="photos", trusted=True, confirmed=True)
            persons = db.get_persons()
        p = next(p for p in persons if p.person_id == pid)
        assert p.source == "photos"
        assert p.trusted is True
        assert p.confirmed is True

    def test_merge_persons_reassigns_faces(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            p1 = db.create_person(label="Alice")
            p2 = db.create_person(label="Alice")
            det = FaceDetection(
                image_path="img.jpg", bbox_x=0, bbox_y=0, bbox_w=50, bbox_h=50, confidence=0.9
            )
            fid = db.insert_face("img.jpg", det)
            db.set_person_id(fid, p2)
            db.merge_persons(source_id=p2, target_id=p1)
            row = db._conn.execute("SELECT person_id FROM faces WHERE id = ?", (fid,)).fetchone()
            assert row[0] == p1
            # p2 should be deleted
            remaining = [p.person_id for p in db.get_persons()]
            assert p2 not in remaining

    def test_merge_persons_invalid_target_raises(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            p1 = db.create_person(label="Alice")
            with pytest.raises(ValueError, match="does not exist"):
                db.merge_persons(source_id=p1, target_id=9999)

    def test_delete_person_clears_faces(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Charlie")
            det = FaceDetection(
                image_path="x.jpg", bbox_x=0, bbox_y=0, bbox_w=30, bbox_h=30, confidence=0.8
            )
            fid = db.insert_face("x.jpg", det)
            db.set_person_id(fid, pid)
            db.delete_person(pid)
            row = db._conn.execute("SELECT person_id FROM faces WHERE id = ?", (fid,)).fetchone()
            assert row[0] is None
            assert all(p.person_id != pid for p in db.get_persons())

    def test_get_unassigned_faces(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Dan")
            det1 = FaceDetection(
                image_path="a.jpg", bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10, confidence=0.9
            )
            det2 = FaceDetection(
                image_path="b.jpg", bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10, confidence=0.9
            )
            fid1 = db.insert_face("a.jpg", det1)
            fid2 = db.insert_face("b.jpg", det2)
            db.set_person_id(fid1, pid)
            unassigned = db.get_unassigned_faces()
        ids = [f["id"] for f in unassigned]
        assert fid2 in ids
        assert fid1 not in ids

    def test_get_faces_for_person(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Eve")
            det = FaceDetection(
                image_path="c.jpg", bbox_x=5, bbox_y=10, bbox_w=40, bbox_h=40, confidence=0.85
            )
            fid = db.insert_face("c.jpg", det)
            db.set_person_id(fid, pid)
            faces = db.get_faces_for_person(pid)
        assert len(faces) == 1
        assert faces[0]["id"] == fid
        assert faces[0]["image_path"] == "c.jpg"


class TestHasPhotosPerson:
    def test_returns_true_when_exists(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.create_person(label="Alice", source="photos")
            assert db.has_photos_person("Alice") is True

    def test_returns_false_when_missing(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.has_photos_person("Unknown") is False

    def test_does_not_match_auto_source(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.create_person(label="Bob", source="auto")
            assert db.has_photos_person("Bob") is False


class TestGetFacesByUuid:
    def test_matches_full_path(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="/photos/abc123.jpg",
                bbox_x=0,
                bbox_y=0,
                bbox_w=30,
                bbox_h=30,
                confidence=0.9,
            )
            fid = db.insert_face("/photos/abc123.jpg", det)
            faces = db.get_faces_by_uuid("abc123")
            assert len(faces) == 1
            assert faces[0]["id"] == fid

    def test_matches_bare_filename(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="abc123.jpg",
                bbox_x=0,
                bbox_y=0,
                bbox_w=30,
                bbox_h=30,
                confidence=0.9,
            )
            fid = db.insert_face("abc123.jpg", det)
            faces = db.get_faces_by_uuid("abc123")
            assert len(faces) == 1
            assert faces[0]["id"] == fid

    def test_no_false_positive_from_directory(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="/A/abc123.jpg",
                bbox_x=0,
                bbox_y=0,
                bbox_w=30,
                bbox_h=30,
                confidence=0.9,
            )
            db.insert_face("/A/abc123.jpg", det)
            # Looking for 'abc' should NOT match 'abc123'
            faces = db.get_faces_by_uuid("abc")
            assert len(faces) == 0


class TestMergeTags:
    def _populate(self, db: ProgressDB, tmp_path) -> None:
        data = [
            ("a.jpg", ["cat", "indoor"]),
            ("b.jpg", ["cat", "outdoor"]),
            ("c.jpg", ["dog", "outdoor"]),
        ]
        for name, tags in data:
            img = _make_image(tmp_path, name)
            db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))

    def test_merge_adds_target_and_removes_source(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.merge_tags("cat", "feline")
            assert count == 2
            assert db.query_images(tag="cat") == []
            assert len(db.query_images(tag="feline")) == 2

    def test_merge_does_not_duplicate_target(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = _make_image(tmp_path, "x.jpg")
            db.mark_done(
                img, ImageResult(file_path=str(img), file_name="x.jpg", tags=["cat", "feline"])
            )
            db.merge_tags("cat", "feline")
            rows = db.query_images(tag="feline")
            assert len(rows[0]["tags_list"]) == 1

    def test_merge_leaves_unrelated_images_unchanged(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            db.merge_tags("cat", "feline")
            rows = db.query_images(tag="dog")
            assert len(rows) == 1
            assert "feline" not in rows[0]["tags_list"]

    def test_merge_returns_zero_when_source_not_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._populate(db, tmp_path)
            count = db.merge_tags("unicorn", "animal")
            assert count == 0


class TestJudgeScores:
    def test_judge_scores_table_created(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            row = db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='judge_scores'"
            ).fetchone()
            assert row is not None

    def test_save_and_get_judge_result(self, tmp_path):
        from pyimgtag.models import JudgeResult, JudgeScores

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            scores = JudgeScores(score=8, verdict="Strong composition, good light")
            result = JudgeResult(
                file_path="/photos/img.jpg",
                file_name="img.jpg",
                scores=scores,
                weighted_score=7,
                core_score=8,
                visible_score=7,
            )
            db.save_judge_result(result)
            got = db.get_judge_result("/photos/img.jpg")
        assert got is not None
        assert got["weighted_score"] == 7
        assert got["core_score"] == 8
        assert got["verdict"] == "Strong composition, good light"
        assert got["score"] == 8

    def test_get_judge_result_missing_returns_none(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_judge_result("/not/found.jpg") is None

    def test_save_judge_result_upserts(self, tmp_path):
        from pyimgtag.models import JudgeResult, JudgeScores

        with ProgressDB(db_path=tmp_path / "test.db") as db:

            def _make_result(score):
                return JudgeResult(
                    file_path="/photos/img.jpg",
                    file_name="img.jpg",
                    scores=JudgeScores(score=score),
                    weighted_score=score,
                    core_score=score,
                    visible_score=score,
                )

            db.save_judge_result(_make_result(6))
            db.save_judge_result(_make_result(9))
            got = db.get_judge_result("/photos/img.jpg")
        assert got["weighted_score"] == 9

    def test_migration_v5_applies_to_existing_db(self, tmp_path):
        """Opening a v4 DB should apply v5 migration and create judge_scores."""
        db_path = tmp_path / "old.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY, file_size INTEGER, file_mtime REAL,
                tags TEXT, scene_summary TEXT, processed_at TEXT,
                status TEXT, error_message TEXT,
                scene_category TEXT, emotional_tone TEXT, cleanup_class TEXT,
                has_text INTEGER DEFAULT 0, text_summary TEXT, event_hint TEXT,
                significance TEXT, nearest_city TEXT, nearest_region TEXT,
                nearest_country TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE persons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL DEFAULT '',
                confirmed INTEGER NOT NULL DEFAULT 0
            )"""
        )
        conn.execute(
            """CREATE TABLE faces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                image_path TEXT NOT NULL,
                bbox_x INTEGER NOT NULL DEFAULT 0,
                bbox_y INTEGER NOT NULL DEFAULT 0,
                bbox_w INTEGER NOT NULL DEFAULT 0,
                bbox_h INTEGER NOT NULL DEFAULT 0,
                confidence REAL NOT NULL DEFAULT 0.0,
                embedding BLOB,
                person_id INTEGER REFERENCES persons(id)
            )"""
        )
        conn.execute("PRAGMA user_version = 4")
        conn.commit()
        conn.close()

        with ProgressDB(db_path=db_path) as db:
            row = db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='judge_scores'"
            ).fetchone()
            assert row is not None

    def test_get_all_judge_results_empty(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            results = db.get_all_judge_results()
        assert results == []

    def test_get_all_judge_results_ordered_by_score(self, tmp_path):
        from pyimgtag.models import JudgeResult, JudgeScores

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            for path, score in [
                ("/img/low.jpg", 3.0),
                ("/img/high.jpg", 9.0),
                ("/img/mid.jpg", 6.0),
            ]:
                db.save_judge_result(
                    JudgeResult(
                        file_path=path,
                        file_name=path.split("/")[-1],
                        weighted_score=score,
                        core_score=score,
                        visible_score=score,
                        scores=JudgeScores(),
                    )
                )
            results = db.get_all_judge_results()

        assert len(results) == 3
        assert results[0]["file_path"] == "/img/high.jpg"
        assert results[0]["weighted_score"] == 9.0
        assert results[-1]["file_path"] == "/img/low.jpg"
        assert "file_name" in results[0]
        assert "verdict" in results[0]
        assert "scored_at" in results[0]

    def test_get_all_judge_results_respects_limit(self, tmp_path):
        from pyimgtag.models import JudgeResult, JudgeScores

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            for i in range(5):
                db.save_judge_result(
                    JudgeResult(
                        file_path=f"/img/{i}.jpg",
                        file_name=f"{i}.jpg",
                        weighted_score=float(i),
                        core_score=float(i),
                        visible_score=float(i),
                        scores=JudgeScores(),
                    )
                )
            results = db.get_all_judge_results(limit=2)

        assert len(results) == 2


class TestGetAssignedFaces:
    def test_returns_only_assigned(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Alice")
            det1 = FaceDetection(
                image_path="a.jpg", bbox_x=0, bbox_y=0, bbox_w=30, bbox_h=30, confidence=0.9
            )
            det2 = FaceDetection(
                image_path="b.jpg", bbox_x=0, bbox_y=0, bbox_w=30, bbox_h=30, confidence=0.9
            )
            fid1 = db.insert_face("a.jpg", det1)
            fid2 = db.insert_face("b.jpg", det2)
            db.set_person_id(fid1, pid)
            assigned = db.get_assigned_faces()
        ids = [f["id"] for f in assigned]
        assert fid1 in ids
        assert fid2 not in ids
        assert all("image_path" in f for f in assigned)

    def test_empty_when_no_assignments(self, tmp_path):
        from pyimgtag.models import FaceDetection

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="x.jpg", bbox_x=0, bbox_y=0, bbox_w=30, bbox_h=30, confidence=0.9
            )
            db.insert_face("x.jpg", det)
            assert db.get_assigned_faces() == []


class TestResumeDBAPIs:
    """Tests for is_fresh, get_cached_result, has_usable_model_result, update_missing_fields."""

    def _make_result(self, file_path, tags=None) -> ImageResult:
        return ImageResult(
            file_path=str(file_path),
            file_name=file_path.name,
            tags=tags if tags is not None else ["nature", "outdoor"],
            scene_summary="A sunny day",
            scene_category="outdoor",
            emotional_tone="positive",
            cleanup_class=None,
            has_text=False,
            processing_status="ok",
        )

    def test_is_fresh_returns_true_for_matching_file(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            assert db.is_fresh(img) is True

    def test_is_fresh_returns_false_when_file_not_in_db(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.is_fresh(img) is False

    def test_is_fresh_returns_false_when_file_changed(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            # Overwrite with different content (changes size)
            img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00extra_bytes")
            assert db.is_fresh(img) is False

    def test_get_cached_result_returns_none_for_missing(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_cached_result(img) is None

    def test_get_cached_result_hydrates_tags_and_model_fields(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            stored = self._make_result(img)
            db.mark_done(img, stored)
            result = db.get_cached_result(img)
            assert result is not None
            assert result.tags == ["nature", "outdoor"]
            assert result.scene_summary == "A sunny day"
            assert result.scene_category == "outdoor"
            assert result.emotional_tone == "positive"
            assert result.processing_status == "ok"
            assert result.file_name == img.name

    def test_get_cached_result_handles_null_tags_gracefully(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db._conn.execute(
                "INSERT INTO processed_images (file_path, file_size, file_mtime, tags, status) "
                "VALUES (?, 10, 1.0, NULL, 'ok')",
                (str(img),),
            )
            db._conn.commit()
            result = db.get_cached_result(img)
            assert result is not None
            assert result.tags == []

    def test_has_usable_model_result_true_when_fresh_with_tags(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            assert db.has_usable_model_result(img) is True

    def test_has_usable_model_result_false_when_stale(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00extra_bytes")
            assert db.has_usable_model_result(img) is False

    def test_has_usable_model_result_false_when_tags_empty(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img, tags=[]))
            assert db.has_usable_model_result(img) is False

    def test_is_complete_cached_true_for_fresh_ok_with_tags(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            assert db.is_complete_cached(img) is True

    def test_is_complete_cached_false_when_not_in_db(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.is_complete_cached(img) is False

    def test_is_complete_cached_false_when_file_changed(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00extra_bytes")
            assert db.is_complete_cached(img) is False

    def test_is_complete_cached_false_when_status_not_ok(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            err = self._make_result(img)
            err.processing_status = "error"
            err.error_message = "boom"
            db.mark_done(img, err)
            assert db.is_complete_cached(img) is False

    def test_is_complete_cached_false_when_tags_empty(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img, tags=[]))
            assert db.is_complete_cached(img) is False

    def test_is_complete_cached_false_when_file_deleted(self, tmp_path):
        """Complete DB row but the underlying file is gone -> stat() OSError -> False."""
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, self._make_result(img))
            img.unlink()
            assert db.is_complete_cached(img) is False

    def test_update_missing_fields_fills_nulls(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            minimal = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["sunset"],
                processing_status="ok",
                scene_category=None,
            )
            db.mark_done(img, minimal)

            enriched = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["sunset"],
                processing_status="ok",
                scene_category="outdoor",
                emotional_tone="peaceful",
            )
            db.update_missing_fields(img, enriched)

            result = db.get_cached_result(img)
            assert result is not None
            assert result.scene_category == "outdoor"
            assert result.emotional_tone == "peaceful"

    def test_update_missing_fields_does_not_overwrite_existing(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            original = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["beach"],
                processing_status="ok",
                scene_category="outdoor",
            )
            db.mark_done(img, original)

            attempt = ImageResult(
                file_path=str(img),
                file_name=img.name,
                tags=["beach"],
                processing_status="ok",
                scene_category="indoor",
            )
            db.update_missing_fields(img, attempt)

            result = db.get_cached_result(img)
            assert result is not None
            assert result.scene_category == "outdoor"  # unchanged


class TestDriftPrune:
    """Cover ``iter_image_paths`` + ``delete_image_rows`` used by cleanup-drift."""

    def _seed(self, db: ProgressDB, tmp_path) -> list[str]:
        paths: list[str] = []
        for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg"):
            img = tmp_path / name
            img.write_bytes(b"\x00" * 4)
            db.mark_done(
                img,
                ImageResult(file_path=str(img), file_name=name, processing_status="ok"),
            )
            paths.append(str(img))
        return paths

    def test_iter_image_paths_yields_all_rows(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._seed(db, tmp_path)
            collected = list(db.iter_image_paths(batch_size=2))
            assert sorted(collected) == sorted(paths)

    def test_iter_image_paths_empty_db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert list(db.iter_image_paths()) == []

    def test_delete_image_rows_returns_deleted_count(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._seed(db, tmp_path)
            removed = db.delete_image_rows([paths[0], paths[1]])
            assert removed == 2
            remaining = sorted(db.iter_image_paths())
            assert remaining == sorted([paths[2], paths[3]])

    def test_delete_image_rows_empty_input_is_noop(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            assert db.delete_image_rows([]) == 0
            assert db.count_images() == 4

    def test_delete_image_rows_skips_unknown_paths(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            paths = self._seed(db, tmp_path)
            removed = db.delete_image_rows([paths[0], "/nope/missing.jpg"])
            assert removed == 1
            assert db.count_images() == 3


class TestInitDefaultsAndProperty:
    """Cover the default db_path branch and the ``path`` property."""

    def test_default_db_path_under_cache(self, tmp_path, monkeypatch):
        """db_path=None must default to ~/.cache/pyimgtag/progress.db."""
        fake_home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
        with ProgressDB() as db:
            expected = fake_home / ".cache" / "pyimgtag" / "progress.db"
            assert db.path == expected
            assert expected.exists()

    def test_path_property_returns_backing_file(self, tmp_path):
        db_path = tmp_path / "explicit.db"
        with ProgressDB(db_path=db_path) as db:
            assert db.path == db_path


class TestMigrationErrorBranches:
    """Cover the duplicate-column tolerance and savepoint rollback in _migrate."""

    def test_duplicate_column_is_tolerated(self, tmp_path):
        """A migration ALTER that hits an already-present column is swallowed."""
        db_path = tmp_path / "dup.db"
        conn = sqlite3.connect(str(db_path))
        # v1 baseline table but already carrying one of the v2 columns
        # (scene_category) so the v2 migration ALTER raises "duplicate column".
        conn.execute(
            """
            CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY, file_size INTEGER, file_mtime REAL,
                tags TEXT, scene_summary TEXT, processed_at TEXT, status TEXT,
                error_message TEXT, scene_category TEXT
            )
            """
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        # Must open without raising despite the duplicate scene_category column.
        with ProgressDB(db_path=db_path) as db:
            assert db._conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION

    def test_migration_failure_rolls_back_and_reraises(self, tmp_path):
        """A non-duplicate OperationalError propagates after savepoint rollback."""
        db_path = tmp_path / "broken.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE processed_images (
                file_path TEXT PRIMARY KEY, file_size INTEGER, file_mtime REAL,
                tags TEXT, scene_summary TEXT, processed_at TEXT, status TEXT,
                error_message TEXT
            )
            """
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        # Build a DB instance without running migrations, then patch one
        # migration to a statement that errors with something other than a
        # duplicate-column message so the rollback/re-raise path runs.
        db = ProgressDB.__new__(ProgressDB)
        db._path = db_path
        db._conn = sqlite3.connect(str(db_path))
        bad = (2, "ALTER TABLE no_such_table ADD COLUMN x TEXT")
        with mock.patch.object(ProgressDB, "_MIGRATIONS", (bad,)):
            with pytest.raises(sqlite3.OperationalError):
                db._migrate()
        # user_version must remain at 1 because the savepoint rolled back.
        assert db._conn.execute("PRAGMA user_version").fetchone()[0] == 1
        db.close()


class TestStatOSErrorBranches:
    """Cover the stat() OSError fall-throughs in is_processed/mark_done/is_fresh."""

    def test_is_processed_stat_oserror_returns_false(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 20)
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, ImageResult(file_path=str(img), file_name="photo.jpg", tags=["x"]))
            with mock.patch.object(Path, "stat", side_effect=OSError("boom")):
                assert db.is_processed(img) is False

    def test_mark_done_keeps_the_dimensions_of_the_same_picture(self, tmp_path):
        """Metadata was written into the file: another size, the same hash."""
        photo = tmp_path / "a.jpg"
        with ProgressDB(db_path=tmp_path / "t.db") as db:
            for content, phash, width in (
                (b"1", "aa", 10),  # as scanned
                (b"22", "aa", 10),  # the run says it is the same picture
                (b"333", "bb", None),  # another picture
                (b"4444", None, None),  # nobody knows
            ):
                photo.write_bytes(content)
                db.mark_done(
                    photo, ImageResult(file_path=str(photo), file_name="a.jpg", phash=phash)
                )
                if content == b"1":
                    db.set_phash(str(photo), "aa", 10, 20)
                row = db._conn.execute("SELECT phash, width FROM processed_images").fetchone()
                assert tuple(row) == (phash, width)

    def test_mark_done_stat_oserror_records_zeroes(self, tmp_path):
        img = tmp_path / "gone.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 20)
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            with mock.patch.object(Path, "stat", side_effect=OSError("vanished")):
                db.mark_done(img, ImageResult(file_path=str(img), file_name="gone.jpg", tags=["x"]))
            row = db._conn.execute(
                "SELECT file_size, file_mtime FROM processed_images WHERE file_path = ?",
                (str(img),),
            ).fetchone()
            assert row == (0, 0.0)

    def test_is_fresh_stat_oserror_returns_false(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 20)
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db.mark_done(img, ImageResult(file_path=str(img), file_name="photo.jpg", tags=["x"]))
            with mock.patch.object(Path, "stat", side_effect=OSError("boom")):
                assert db.is_fresh(img) is False


class TestQueryConditionsJudgeBranches:
    """Cover the min/max judge score and judged True/False filter branches."""

    def _seed(self, db: ProgressDB, tmp_path) -> None:
        from pyimgtag.models import JudgeResult, JudgeScores

        for name, score in [("low.jpg", 2.0), ("mid.jpg", 5.0), ("high.jpg", 9.0)]:
            img = _make_image(tmp_path, name)
            db.mark_done(
                img,
                ImageResult(file_path=str(img), file_name=name, tags=["t"], processing_status="ok"),
            )
            db.save_judge_result(
                JudgeResult(
                    file_path=str(img),
                    file_name=name,
                    weighted_score=score,
                    core_score=score,
                    visible_score=score,
                    scores=JudgeScores(),
                )
            )
        # one un-judged image
        unjudged = _make_image(tmp_path, "none.jpg")
        db.mark_done(
            unjudged,
            ImageResult(file_path=str(unjudged), file_name="none.jpg", tags=["t"]),
        )

    def test_min_judge_score(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            rows = db.query_images(min_judge_score=5)
            names = {r["file_name"] for r in rows}
            assert names == {"mid.jpg", "high.jpg"}

    def test_max_judge_score(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            rows = db.query_images(max_judge_score=5)
            names = {r["file_name"] for r in rows}
            assert names == {"low.jpg", "mid.jpg"}

    def test_judged_true(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            rows = db.query_images(judged=True)
            names = {r["file_name"] for r in rows}
            assert names == {"low.jpg", "mid.jpg", "high.jpg"}

    def test_judged_false(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            rows = db.query_images(judged=False)
            assert [r["file_name"] for r in rows] == ["none.jpg"]


class TestIterTagRowsMalformed:
    """Cover the malformed-JSON skip in _iter_tag_rows via rename_tag."""

    def test_malformed_json_row_skipped(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            good = _make_image(tmp_path, "good.jpg")
            db.mark_done(good, ImageResult(file_path=str(good), file_name="good.jpg", tags=["cat"]))
            # Insert a row whose tags column is not valid JSON.
            db._conn.execute(
                "INSERT INTO processed_images (file_path, tags, status) VALUES (?, ?, ?)",
                ("/bad/row.jpg", "not-json", "ok"),
            )
            db._conn.commit()
            # rename_tag iterates via _iter_tag_rows; the bad row is silently
            # skipped and only the good row is renamed.
            count = db.rename_tag("cat", "feline")
            assert count == 1


class TestDeleteImage:
    """Cover delete_image (single-row delete by path)."""

    def test_delete_existing_returns_true(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            img = _make_image(tmp_path, "photo.jpg")
            db.mark_done(img, ImageResult(file_path=str(img), file_name="photo.jpg", tags=["x"]))
            assert db.delete_image(str(img)) is True
            assert db.get_image(str(img)) is None

    def test_delete_missing_returns_false(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.delete_image("/not/here.jpg") is False


class TestLastrowidGuards:
    """Cover the RuntimeError guards when lastrowid is None."""

    def test_insert_face_no_rowid_raises(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            fake_cur = mock.MagicMock()
            fake_cur.lastrowid = None
            # sqlite3.Connection.execute is read-only, so swap the whole
            # connection for a MagicMock whose execute() yields a None rowid.
            db._conn = mock.MagicMock()
            db._conn.execute.return_value = fake_cur
            with pytest.raises(RuntimeError, match="faces did not return a row id"):
                db.insert_face("/img/a.jpg", FaceDetection())

    def test_create_person_no_rowid_raises(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            fake_cur = mock.MagicMock()
            fake_cur.lastrowid = None
            db._conn = mock.MagicMock()
            db._conn.execute.return_value = fake_cur
            with pytest.raises(RuntimeError, match="persons did not return a row id"):
                db.create_person(label="X")


class TestPhotosPersonAndFaceScanned:
    """Cover get_photos_person_id, mark_face_scanned, is_face_scanned."""

    def test_get_photos_person_id_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Alice", source="photos")
            assert db.get_photos_person_id("Alice") == pid

    def test_get_photos_person_id_missing(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_photos_person_id("Nobody") is None

    def test_face_scanned_roundtrip(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.is_face_scanned("/img/a.jpg") is False
            db.mark_face_scanned("/img/a.jpg")
            assert db.is_face_scanned("/img/a.jpg") is True
            # Idempotent INSERT OR IGNORE.
            db.mark_face_scanned("/img/a.jpg")
            assert db.is_face_scanned("/img/a.jpg") is True


class TestPersonLabelAndConfirm:
    """Cover update_person_label empty branch and confirm_person/confirm_persons."""

    def test_update_person_label_empty_clears_without_confirming(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Temp")
            db.update_person_label(pid, "")
            row = db._conn.execute(
                "SELECT label, confirmed, trusted FROM persons WHERE id = ?", (pid,)
            ).fetchone()
            assert row == ("", 0, 0)

    def test_update_person_label_nonempty_confirms_and_trusts(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="")
            db.update_person_label(pid, "Real Name")
            row = db._conn.execute(
                "SELECT label, confirmed, trusted FROM persons WHERE id = ?", (pid,)
            ).fetchone()
            assert row == ("Real Name", 1, 1)

    def test_confirm_person(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="X")
            db.confirm_person(pid)
            row = db._conn.execute(
                "SELECT confirmed, trusted FROM persons WHERE id = ?", (pid,)
            ).fetchone()
            assert row == (1, 1)

    def test_confirm_persons_empty_is_noop(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.confirm_persons([]) == 0

    def test_confirm_persons_updates_count(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            p1 = db.create_person(label="A")
            p2 = db.create_person(label="B")
            updated = db.confirm_persons([p1, p2])
            assert updated == 2
            for pid in (p1, p2):
                row = db._conn.execute(
                    "SELECT confirmed, trusted FROM persons WHERE id = ?", (pid,)
                ).fetchone()
                assert row == (1, 1)


class TestDeletePersonsAndClearAuto:
    """Cover delete_persons and clear_auto_persons."""

    def test_delete_persons_empty_is_noop(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.delete_persons([]) == 0

    def test_delete_persons_unassigns_faces_and_deletes(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            p1 = db.create_person(label="A")
            p2 = db.create_person(label="B")
            f1 = db.insert_face("/a.jpg", FaceDetection(image_path="/a.jpg"))
            f2 = db.insert_face("/b.jpg", FaceDetection(image_path="/b.jpg"))
            db.set_person_id(f1, p1)
            db.set_person_id(f2, p2)
            removed = db.delete_persons([p1, p2])
            assert removed == 2
            assert db.get_persons() == []
            # Faces survive but are unassigned.
            for fid in (f1, f2):
                row = db._conn.execute(
                    "SELECT person_id FROM faces WHERE id = ?", (fid,)
                ).fetchone()
                assert row[0] is None

    def test_clear_auto_persons_no_auto_is_noop(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            # Only a confirmed/trusted person -> clear_auto finds nothing.
            db.create_person(label="Kept", confirmed=True, trusted=True)
            db.clear_auto_persons()
            assert len(db.get_persons()) == 1

    def test_clear_auto_persons_removes_only_untrusted_unconfirmed(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            auto = db.create_person(label="Auto")  # auto, not confirmed/trusted
            kept = db.create_person(label="Kept", confirmed=True, trusted=True)
            f = db.insert_face("/a.jpg", FaceDetection(image_path="/a.jpg"))
            db.set_person_id(f, auto)
            db.clear_auto_persons()
            ids = [p.person_id for p in db.get_persons()]
            assert auto not in ids
            assert kept in ids
            # The face that pointed at the auto person is now unassigned.
            row = db._conn.execute("SELECT person_id FROM faces WHERE id = ?", (f,)).fetchone()
            assert row[0] is None


class TestIgnoreRestoreUnassignFaces:
    """Cover ignore_face, restore_face, get_ignored_faces, unassign_face."""

    def test_ignore_and_get_ignored(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="/a.jpg", bbox_x=1, bbox_y=2, bbox_w=3, bbox_h=4, confidence=0.5
            )
            fid = db.insert_face("/a.jpg", det)
            pid = db.create_person(label="A")
            db.set_person_id(fid, pid)
            db.ignore_face(fid)
            ignored = db.get_ignored_faces()
            assert len(ignored) == 1
            assert ignored[0]["id"] == fid
            assert ignored[0]["image_path"] == "/a.jpg"
            # ignore_face also clears the person assignment.
            row = db._conn.execute("SELECT person_id FROM faces WHERE id = ?", (fid,)).fetchone()
            assert row[0] is None

    def test_restore_face_removes_from_ignored(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            fid = db.insert_face("/a.jpg", FaceDetection(image_path="/a.jpg"))
            db.ignore_face(fid)
            assert len(db.get_ignored_faces()) == 1
            db.restore_face(fid)
            assert db.get_ignored_faces() == []

    def test_get_ignored_faces_empty(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_ignored_faces() == []

    def test_unassign_face(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            fid = db.insert_face("/a.jpg", FaceDetection(image_path="/a.jpg"))
            pid = db.create_person(label="A")
            db.set_person_id(fid, pid)
            db.unassign_face(fid)
            row = db._conn.execute("SELECT person_id FROM faces WHERE id = ?", (fid,)).fetchone()
            assert row[0] is None


class TestGetFaceById:
    """Cover get_face_by_id found/not-found."""

    def test_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            det = FaceDetection(
                image_path="/a.jpg", bbox_x=1, bbox_y=2, bbox_w=3, bbox_h=4, confidence=0.7
            )
            fid = db.insert_face("/a.jpg", det)
            face = db.get_face_by_id(fid)
            assert face is not None
            assert face["id"] == fid
            assert face["image_path"] == "/a.jpg"
            assert face["bbox_x"] == 1
            assert face["confidence"] == 0.7

    def test_not_found(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            assert db.get_face_by_id(9999) is None


class TestQueryJudgeResults:
    """Cover query_judge_results: pagination, sorts, rating clamping, joins."""

    def _seed(self, db: ProgressDB, tmp_path) -> None:
        from pyimgtag.models import JudgeResult, JudgeScores

        specs = [
            ("low.jpg", 2.0, "2020-01-01T00:00:00"),
            ("mid.jpg", 5.0, "2022-06-01T00:00:00"),
            ("high.jpg", 9.0, "2024-12-31T00:00:00"),
        ]
        for name, score, date in specs:
            img = _make_image(tmp_path, name)
            db.mark_done(
                img,
                ImageResult(
                    file_path=str(img),
                    file_name=name,
                    tags=["t"],
                    scene_summary=f"summary {name}",
                    nearest_city="Kyiv",
                    nearest_country="UA",
                    cleanup_class="review",
                    image_date=date,
                    processing_status="ok",
                ),
            )
            db.save_judge_result(
                JudgeResult(
                    file_path=str(img),
                    file_name=name,
                    weighted_score=score,
                    core_score=score,
                    visible_score=score,
                    scores=JudgeScores(verdict="ok", reason="because"),
                )
            )

    def test_default_sort_and_total(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            res = db.query_judge_results()
            assert res["total"] == 3
            # rating_desc default -> highest first
            assert res["items"][0]["file_name"] == "high.jpg"
            assert res["items"][-1]["file_name"] == "low.jpg"
            item = res["items"][0]
            assert item["scene_summary"] == "summary high.jpg"
            assert item["nearest_city"] == "Kyiv"
            assert item["nearest_country"] == "UA"
            assert item["cleanup_class"] == "review"
            assert item["weighted_score"] == 9
            assert item["reason"] == "because"
            assert item["verdict"] == "ok"

    def test_rating_asc_sort(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            res = db.query_judge_results(sort="rating_asc")
            assert [i["file_name"] for i in res["items"]] == ["low.jpg", "mid.jpg", "high.jpg"]

    def test_path_sorts(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            asc = db.query_judge_results(sort="path_asc")
            desc = db.query_judge_results(sort="path_desc")
            asc_paths = [i["file_path"] for i in asc["items"]]
            desc_paths = [i["file_path"] for i in desc["items"]]
            assert asc_paths == sorted(asc_paths)
            assert desc_paths == sorted(desc_paths, reverse=True)

    def test_shot_sorts(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            desc = db.query_judge_results(sort="shot_desc")
            assert [i["file_name"] for i in desc["items"]] == ["high.jpg", "mid.jpg", "low.jpg"]
            asc = db.query_judge_results(sort="shot_asc")
            assert [i["file_name"] for i in asc["items"]] == ["low.jpg", "mid.jpg", "high.jpg"]

    def test_unknown_sort_falls_back_to_rating_desc(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            res = db.query_judge_results(sort="bogus")
            assert res["items"][0]["file_name"] == "high.jpg"

    def test_min_max_rating_clamped(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            # min_rating below 1 is clamped to 1 (keeps all); max above 10 -> 10.
            res = db.query_judge_results(min_rating=-100, max_rating=100)
            assert res["total"] == 3
            # min_rating between mid and high.
            res2 = db.query_judge_results(min_rating=6)
            assert {i["file_name"] for i in res2["items"]} == {"high.jpg"}
            res3 = db.query_judge_results(max_rating=4)
            assert {i["file_name"] for i in res3["items"]} == {"low.jpg"}

    def test_pagination_limit_offset(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            self._seed(db, tmp_path)
            page1 = db.query_judge_results(limit=2, offset=0)
            page2 = db.query_judge_results(limit=2, offset=2)
            assert page1["total"] == 3
            assert len(page1["items"]) == 2
            assert len(page2["items"]) == 1

    def test_empty_db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            res = db.query_judge_results()
            assert res == {"items": [], "total": 0}


class TestMalformedJsonCachePaths:
    """Cover the malformed-JSON branches in cache/freshness helpers."""

    def test_get_cached_result_malformed_json(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            db._conn.execute(
                "INSERT INTO processed_images (file_path, file_size, file_mtime, tags, status) "
                "VALUES (?, 10, 1.0, ?, 'ok')",
                (str(img), "{bad json"),
            )
            db._conn.commit()
            result = db.get_cached_result(img)
            assert result is not None
            assert result.tags == []

    def test_is_complete_cached_malformed_json(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            stat = img.stat()
            db._conn.execute(
                "INSERT INTO processed_images (file_path, file_size, file_mtime, tags, status) "
                "VALUES (?, ?, ?, ?, 'ok')",
                (str(img), stat.st_size, stat.st_mtime, "{bad json"),
            )
            db._conn.commit()
            # Malformed tags JSON -> treated as no tags -> not complete.
            assert db.is_complete_cached(img) is False

    def test_has_usable_model_result_row_none(self, tmp_path):
        """is_fresh True path then the tags SELECT returns no row -> False.

        We force is_fresh to return True while the underlying tags row is
        absent so the ``row is None`` guard executes.
        """
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            with mock.patch.object(db, "is_fresh", return_value=True):
                assert db.has_usable_model_result(img) is False

    def test_has_usable_model_result_malformed_json(self, tmp_path):
        img = tmp_path / "photo.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            stat = img.stat()
            db._conn.execute(
                "INSERT INTO processed_images (file_path, file_size, file_mtime, tags, status) "
                "VALUES (?, ?, ?, ?, 'ok')",
                (str(img), stat.st_size, stat.st_mtime, "{bad json"),
            )
            db._conn.commit()
            # is_fresh True (size+mtime match) but malformed tags -> not usable.
            assert db.has_usable_model_result(img) is False


class TestFaceResets:
    """Exact-count and edge-case coverage for the faces cleanup methods."""

    def _seed(self, db):
        from pyimgtag.models import FaceDetection

        det = FaceDetection(
            image_path="x", bbox_x=0, bbox_y=0, bbox_w=10, bbox_h=10, confidence=1.0
        )
        trusted = db.create_person(label="Trusted", source="photos", trusted=True, confirmed=True)
        confirmed_only = db.create_person(label="Conf", confirmed=True)  # trusted=0, confirmed=1
        auto = db.create_person(label="")  # trusted=0, confirmed=0
        ft = db.insert_face("/t.jpg", det)
        db.set_person_id(ft, trusted)
        fc = db.insert_face("/c.jpg", det)
        db.set_person_id(fc, confirmed_only)
        fa = db.insert_face("/a.jpg", det)
        db.set_person_id(fa, auto)
        db.insert_face("/u.jpg", det)  # unassigned, not ignored
        ftrash = db.insert_face("/trash.jpg", det)
        db.ignore_face(ftrash)  # ignored trash (person_id -> NULL, ignored=1)
        for p in ("/t.jpg", "/c.jpg", "/a.jpg", "/u.jpg", "/trash.jpg"):
            db.mark_face_scanned(p)
        return {"trusted": trusted, "confirmed_only": confirmed_only, "auto": auto}

    def test_count_auto_persons(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            self._seed(db)
            assert db.count_auto_persons() == 1  # only the trusted=0,confirmed=0 person

    def test_reset_all_exact_counts_and_wipe(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            self._seed(db)
            assert db.reset_all_faces() == {"faces": 5, "persons": 3, "scanned_images": 5}
            assert db.get_face_count() == 0
            assert db.get_persons() == []
            assert not db.is_face_scanned("/t.jpg")

    def test_reset_all_dry_run_changes_nothing(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            self._seed(db)
            assert db.reset_all_faces(dry_run=True) == {
                "faces": 5,
                "persons": 3,
                "scanned_images": 5,
            }
            assert db.get_face_count() == 5
            assert len(db.get_persons()) == 3
            assert db.is_face_scanned("/t.jpg")  # scan cache untouched by dry-run

    def test_reset_untrusted_preserves_trusted_confirmed_and_trash(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            ids = self._seed(db)
            # Deleted: the auto-assigned face (/a) and the loose unassigned face
            # (/u). Kept: trusted (/t), confirmed-only (/c), and ignored trash
            # (/trash). Persons deleted: the single auto person.
            assert db.reset_untrusted_faces() == {
                "faces": 2,
                "persons": 1,
                "scanned_images": 2,
            }
            surviving = {p.person_id for p in db.get_persons()}
            assert surviving == {ids["trusted"], ids["confirmed_only"]}
            assert db.get_face_count() == 3  # trusted + confirmed-only + trash
            assert len(db.get_ignored_faces()) == 1  # trash survived
            # Cache: images with a surviving (trusted/confirmed/ignored) face stay;
            # the re-detectable images are pruned.
            assert db.is_face_scanned("/t.jpg")
            assert db.is_face_scanned("/c.jpg")
            assert db.is_face_scanned("/trash.jpg")
            assert not db.is_face_scanned("/a.jpg")
            assert not db.is_face_scanned("/u.jpg")

    def test_reset_untrusted_dry_run_changes_nothing(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            self._seed(db)
            assert db.reset_untrusted_faces(dry_run=True) == {
                "faces": 2,
                "persons": 1,
                "scanned_images": 2,
            }
            assert db.get_face_count() == 5
            assert len(db.get_persons()) == 3
            assert db.is_face_scanned("/a.jpg")  # nothing pruned in dry-run

    def test_resets_on_empty_db(self, tmp_path):
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            zero = {"faces": 0, "persons": 0, "scanned_images": 0}
            assert db.reset_all_faces() == zero
            assert db.reset_untrusted_faces() == zero
            assert db.count_auto_persons() == 0

    def test_reset_untrusted_all_trusted_removes_no_persons(self, tmp_path):
        from pyimgtag.models import FaceDetection

        det = FaceDetection(bbox_w=10, bbox_h=10, confidence=1.0)
        with ProgressDB(db_path=tmp_path / "p.db") as db:
            t = db.create_person(label="Only", source="photos", trusted=True, confirmed=True)
            db.set_person_id(db.insert_face("/t.jpg", det), t)
            db.insert_face("/loose.jpg", det)  # one untrusted loose face
            counts = db.reset_untrusted_faces()
            assert counts["persons"] == 0  # nothing to delete
            assert counts["faces"] == 1  # only the loose face
            assert [p.person_id for p in db.get_persons()] == [t]


# --- schema guard and pre-migration backup (#394) ----------------------------


def _write_v15_db(path: Path) -> None:
    """Build a pre-v16 database the way tests/test_events.py does."""
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE processed_images (file_path TEXT PRIMARY KEY, status TEXT, tags TEXT)"
    )
    conn.execute("INSERT INTO processed_images VALUES ('/photos/a.jpg', 'ok', '[]')")
    conn.execute("PRAGMA user_version = 15")
    conn.commit()
    conn.close()


def _user_version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def _backups(db_path: Path) -> list[str]:
    return sorted(p.name for p in db_path.parent.glob(f"{db_path.name}.bak-v*"))


@pytest.fixture
def _backups_enabled(monkeypatch):
    monkeypatch.delenv("PYIMGTAG_NO_MIGRATION_BACKUP", raising=False)


def test_schema_version_is_the_highest_migration():
    from pyimgtag.db.progress_db import SCHEMA_VERSION

    assert SCHEMA_VERSION == max(ver for ver, _ in ProgressDB._MIGRATIONS)


def test_a_newer_schema_is_refused(tmp_path):
    from pyimgtag.db.progress_db import SCHEMA_VERSION, SchemaTooNewError

    db_path = tmp_path / "progress.db"
    ProgressDB(db_path).close()
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()

    with pytest.raises(SchemaTooNewError) as info:
        ProgressDB(db_path)
    message = str(info.value)
    assert "v99" in message and f"v{SCHEMA_VERSION}" in message
    assert str(db_path) in message and "Upgrade pyimgtag" in message
    assert (info.value.found, info.value.supported) == (99, SCHEMA_VERSION)
    assert isinstance(info.value, sqlite3.DatabaseError)
    # The refused file is left untouched and released (Windows: deletable).
    assert _user_version(db_path) == 99
    db_path.unlink()


def test_migrating_an_old_db_writes_a_backup_first(tmp_path, _backups_enabled):
    from pyimgtag.db.progress_db import SCHEMA_VERSION

    db_path = tmp_path / "progress.db"
    _write_v15_db(db_path)

    with ProgressDB(db_path) as db:
        assert db._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION

    backup = tmp_path / "progress.db.bak-v15"
    assert backup.exists()
    assert _user_version(backup) == 15
    conn = sqlite3.connect(backup)
    try:
        assert conn.execute("SELECT file_path FROM processed_images").fetchall() == [
            ("/photos/a.jpg",)
        ]
    finally:
        conn.close()
    assert _backups(db_path) == ["progress.db.bak-v15"]


def test_a_fresh_db_creates_no_backup(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    ProgressDB(db_path).close()
    assert _backups(db_path) == []


def test_a_current_db_creates_no_backup(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    ProgressDB(db_path).close()
    with mock.patch.object(ProgressDB, "_backup_before_migrating") as backup:
        ProgressDB(db_path).close()
    backup.assert_not_called()
    assert _backups(db_path) == []


def test_only_the_latest_backup_is_kept(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    (tmp_path / "progress.db.bak-v12").write_bytes(b"older backup")
    (tmp_path / "progress.db.bak-v15").write_bytes(b"stale copy of the same version")
    (tmp_path / "other.db.bak-v3").write_bytes(b"someone else's backup")
    _write_v15_db(db_path)

    ProgressDB(db_path).close()

    assert _backups(db_path) == ["progress.db.bak-v15"]
    assert _user_version(tmp_path / "progress.db.bak-v15") == 15
    assert (tmp_path / "other.db.bak-v3").exists()
    assert not list(tmp_path.glob("*.bak-tmp-*"))


def test_backup_can_be_disabled_by_env(tmp_path, monkeypatch):
    from pyimgtag.db.progress_db import SCHEMA_VERSION

    monkeypatch.setenv("PYIMGTAG_NO_MIGRATION_BACKUP", "1")
    db_path = tmp_path / "progress.db"
    _write_v15_db(db_path)

    ProgressDB(db_path).close()

    assert _backups(db_path) == []
    assert _user_version(db_path) == SCHEMA_VERSION


def test_a_failed_backup_leaves_the_db_unmigrated(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    _write_v15_db(db_path)

    from pyimgtag.db.progress_db import MigrationBackupError

    with mock.patch(
        "pyimgtag.db.progress_db.tempfile.mkstemp", side_effect=PermissionError("read-only")
    ):
        with pytest.raises(MigrationBackupError) as info:
            ProgressDB(db_path)

    assert "PYIMGTAG_NO_MIGRATION_BACKUP=1" in str(info.value)
    assert "read-only" in str(info.value)
    assert _user_version(db_path) == 15
    assert not (tmp_path / "progress.db.bak-v15").exists()


def test_a_partial_backup_file_is_removed_on_failure(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    _write_v15_db(db_path)

    from pyimgtag.db.progress_db import MigrationBackupError

    with mock.patch("pyimgtag.db.progress_db.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(MigrationBackupError, match="disk full"):
            ProgressDB(db_path)

    assert _user_version(db_path) == 15
    assert not list(tmp_path.glob("*.bak-tmp-*"))
    assert _backups(db_path) == []


def test_pruning_matches_the_db_name_literally(tmp_path, _backups_enabled):
    db_path = tmp_path / "lib[1].db"
    _write_v15_db(db_path)
    (tmp_path / "lib1.db.bak-v3").write_bytes(b"another database's backup")
    (tmp_path / "lib[1].db.bak-v2").write_bytes(b"this database's stale backup")
    (tmp_path / "lib[1].db.bak-v2-notes.txt").write_bytes(b"not a backup")

    ProgressDB(db_path).close()

    assert (tmp_path / "lib1.db.bak-v3").exists()
    assert not (tmp_path / "lib[1].db.bak-v2").exists()
    assert (tmp_path / "lib[1].db.bak-v2-notes.txt").exists()
    assert (tmp_path / "lib[1].db.bak-v15").exists()


def test_pruning_leaves_another_processs_backup_in_progress(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    _write_v15_db(db_path)
    in_progress = tmp_path / "progress.db.bak-tmp-otherprocess"
    in_progress.write_bytes(b"being written by a concurrent open")

    ProgressDB(db_path).close()

    assert in_progress.exists()
    assert _backups(db_path) == ["progress.db.bak-v15"]


def test_a_pre_versioning_db_with_data_is_backed_up_as_v1(tmp_path, _backups_enabled):
    db_path = tmp_path / "progress.db"
    # The v1 baseline table, as written before user_version was used.
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE processed_images (file_path TEXT PRIMARY KEY, file_size INTEGER,"
        " file_mtime REAL, tags TEXT, scene_summary TEXT, processed_at TEXT,"
        " status TEXT, error_message TEXT)"
    )
    conn.execute("INSERT INTO processed_images (file_path, status) VALUES ('/p/a.jpg', 'ok')")
    conn.commit()
    conn.close()

    ProgressDB(db_path).close()

    assert _backups(db_path) == ["progress.db.bak-v1"]
    conn = sqlite3.connect(tmp_path / "progress.db.bak-v1")
    try:
        assert conn.execute("SELECT COUNT(*) FROM processed_images").fetchone()[0] == 1
    finally:
        conn.close()


# --- must_exist (#395) --------------------------------------------------------


def test_must_exist_raises_before_touching_the_filesystem(tmp_path):
    from pyimgtag.db.progress_db import DatabaseNotFoundError

    missing = tmp_path / "nope" / "deeper" / "x.db"
    with pytest.raises(DatabaseNotFoundError) as info:
        ProgressDB(missing, must_exist=True)

    assert info.value.path == missing
    assert isinstance(info.value, FileNotFoundError)
    assert str(info.value) == (
        f"no database at {missing}. Run 'pyimgtag run' first, or check --db."
    )
    assert not (tmp_path / "nope").exists()


def test_must_exist_rejects_a_directory(tmp_path):
    from pyimgtag.db.progress_db import DatabaseNotFoundError

    with pytest.raises(DatabaseNotFoundError):
        ProgressDB(tmp_path, must_exist=True)


def test_must_exist_opens_an_existing_database(tmp_path):
    db_path = tmp_path / "x.db"
    ProgressDB(db_path).close()
    with ProgressDB(db_path, must_exist=True) as db:
        assert db.get_stats()["total"] == 0


def test_the_default_still_creates_a_missing_database(tmp_path):
    db_path = tmp_path / "new" / "x.db"
    ProgressDB(db_path).close()
    assert db_path.is_file()


def test_must_exist_reports_an_empty_path_as_such(tmp_path, monkeypatch):
    from pyimgtag.db.progress_db import DatabaseNotFoundError

    monkeypatch.chdir(tmp_path)
    with pytest.raises(DatabaseNotFoundError) as info:
        ProgressDB("", must_exist=True)
    assert str(info.value).startswith("no database at ''.")
    assert list(tmp_path.iterdir()) == []


def test_must_exist_treats_an_unreadable_parent_as_missing(tmp_path):
    from pyimgtag.db.progress_db import DatabaseNotFoundError

    target = tmp_path / "locked" / "x.db"
    with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
        with pytest.raises(DatabaseNotFoundError):
            ProgressDB(target, must_exist=True)
    assert not (tmp_path / "locked").exists()
