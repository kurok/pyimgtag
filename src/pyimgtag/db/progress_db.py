"""SQLite progress database for incremental image processing."""

from __future__ import annotations

import contextlib
import functools
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from pyimgtag.db.dedup_db import DedupDB
from pyimgtag.db.events_db import EventsDB
from pyimgtag.db.face_db import FaceDB
from pyimgtag.db.image_db import (
    _DEFAULT_PATH_BATCH_SIZE,
    PLACE_MATCH_SQL,
    TEXT_LOWER_SQL,
    ImageDB,
    text_lower,
)
from pyimgtag.db.insights_db import InsightsDB
from pyimgtag.db.judge_db import _DEFAULT_JUDGE_RESULTS_LIMIT, JudgeDB
from pyimgtag.db.map_db import MAX_CELLS, MapDB
from pyimgtag.db.search_db import SearchDB
from pyimgtag.models import FaceDetection, ImageResult, PersonCluster
from pyimgtag.place_names import (
    COUNTRY_SEPARATORS,
    LOCALITY_SEPARATORS,
    REGION_SEPARATORS,
    native_name,
    place_matches,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    import numpy as np

    from pyimgtag.models import JudgeResult

_F = TypeVar("_F", bound=Callable[..., Any])
_C = TypeVar("_C", bound=type)

# Milliseconds a statement waits for another connection's write lock (the CLI
# writer and the dashboard hold separate connections in one process) before
# raising "database is locked". sqlite3.connect's default timeout happens to
# give the same value; setting it explicitly keeps it from changing silently.
_BUSY_TIMEOUT_MS = 5000

# How long opening a database waits for other connections, all its statements
# together. Another process may be upgrading it, and the backup and the rewrites
# of a large database take longer than one write.
_OPEN_BUSY_TIMEOUT_MS = 60_000

# The longest of those waits inside SQLite, which runs no signal handler: Ctrl-C
# and a requested stop act between two of them.
_OPEN_BUSY_SLICE_MS = 100

_BASELINE_TABLE = """
CREATE TABLE IF NOT EXISTS processed_images (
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

# Set to "1" to skip the copy of an existing database that is written before
# pending schema migrations are applied to it.
NO_MIGRATION_BACKUP_ENV = "PYIMGTAG_NO_MIGRATION_BACKUP"


class SchemaTooNewError(sqlite3.DatabaseError):
    """The database was written by a newer pyimgtag than the one running.

    Opening it would run old code against a schema it does not know, so
    :class:`ProgressDB` refuses instead.
    """

    def __init__(self, path: Path, found: int, supported: int) -> None:
        self.path = path
        self.found = found
        self.supported = supported
        super().__init__(
            f"database {path} has schema v{found}, but this pyimgtag supports up to"
            f" v{supported}. Upgrade pyimgtag, or point --db at another file."
        )


class MigrationBackupError(sqlite3.DatabaseError):
    """The copy taken before migrating an existing database could not be written.

    The database is left as it was (unmigrated); the message names the
    opt-out for users who accept migrating without a backup.
    """

    def __init__(self, path: Path, cause: BaseException) -> None:
        self.path = path
        super().__init__(
            f"could not back up {path} before migrating it ({cause}). Free some space or"
            f" fix the folder's permissions, or set {NO_MIGRATION_BACKUP_ENV}=1 to"
            " migrate without a backup."
        )


class DatabaseBusyError(sqlite3.DatabaseError):
    """Another process kept the database locked while it was being opened."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            f"could not open {path}: another process has it locked (it may be upgrading the"
            " database). Wait for it to finish, then run the command again."
        )


class DatabaseNotFoundError(FileNotFoundError):
    """A read-only command was pointed at a database file that does not exist.

    Raised instead of creating an empty database, which would make a typo in
    ``--db`` look like an empty library.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = path
        super().__init__(f"no database at {path}. Run 'pyimgtag run' first, or check --db.")


# Guards the lazy creation of a ProgressDB's lock, so two threads that touch a
# ``__new__``-built instance for the first time cannot each install their own.
_LOCK_CREATION_GUARD = threading.Lock()


def _locked(method: _F) -> _F:
    """Run *method* while holding the instance's connection lock."""

    @functools.wraps(method)
    def wrapper(self: ProgressDB, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return method(self, *args, **kwargs)

    wrapper.__pyimgtag_locked__ = True  # type: ignore[attr-defined]
    return wrapper  # type: ignore[return-value]


def _locked_iter(method: _F) -> _F:
    """Wrap an iterator-returning *method* so each step runs under the lock.

    The lock is taken to create the iterator and again for every ``next()``,
    and released before the item is handed to the caller, so a consumer that
    suspends between items never blocks other threads' writes.

    A consumer that stops early leaves the inner generator to be closed by the
    garbage collector without the lock. That is safe only while the inner
    generators yield from rows already fetched with ``fetchall()``; one that
    kept a cursor open across a ``yield`` would need closing under the lock.
    """

    @functools.wraps(method)
    def wrapper(self: ProgressDB, *args: Any, **kwargs: Any) -> Iterator[Any]:
        with self._lock:
            inner = iter(method(self, *args, **kwargs))
        while True:
            with self._lock:
                try:
                    item = next(inner)
                except StopIteration:
                    return
            yield item

    wrapper.__pyimgtag_locked__ = True  # type: ignore[attr-defined]
    return wrapper  # type: ignore[return-value]


def _serialise_connection_access(cls: _C) -> _C:
    """Apply :func:`_locked` to every connection-touching method of *cls*.

    Dunder methods (``__init__`` takes the lock around its schema work through
    ``_migrate``), properties and methods already wrapped (the iterator
    ones use :func:`_locked_iter`) are left alone.
    """
    for name, attr in list(vars(cls).items()):
        if not callable(attr) or name.startswith("__"):
            continue
        if isinstance(attr, (staticmethod, classmethod)):
            raise TypeError(f"{cls.__name__}.{name}: wrap static/class methods explicitly")
        if getattr(attr, "__pyimgtag_locked__", False):
            continue
        setattr(cls, name, _locked(attr))
    return cls


#: Marks a data-only migration statement that applies to one column, as
#: ``/* optional data fix: <table>.<column> */``. The runner checks with
#: ``PRAGMA table_info`` that the column exists and skips the statement when it
#: does not (nothing to fix there); no error is ever swallowed.
_OPTIONAL_DATA_FIX = "/* optional data fix: "

#: SQL function name for :func:`pyimgtag.place_names.native_name`, registered on
#: every connection so a migration applies exactly the geocoder's rule.
_NATIVE_NAME_SQL = "pyimgtag_native_name"
_SEPARATOR_SETS = {
    "country": COUNTRY_SEPARATORS,
    "region": REGION_SEPARATORS,
    "locality": LOCALITY_SEPARATORS,
}


def _native_name_sql(value: str | None, kind: str) -> str | None:
    return native_name(value, _SEPARATOR_SETS[kind])


def _first_name_update(column: str, kind: str) -> str:
    """Migration SQL that keeps the first name of a separator-joined place.

    It calls :func:`pyimgtag.place_names.native_name` through a registered SQL
    function, so the stored values and new lookups follow one rule.
    """
    where = " OR ".join(f"instr({column}, '{sep}') > 0" for sep in _SEPARATOR_SETS[kind])
    # Column names and separator kinds are module constants, never user input.
    return (
        f"{_OPTIONAL_DATA_FIX}processed_images.{column} */ "
        f"UPDATE processed_images SET {column} = {_NATIVE_NAME_SQL}({column}, '{kind}') "  # nosec B608
        f"WHERE {where}"
    )


def _optional_column(sql: str) -> tuple[str, str] | None:
    """``(table, column)`` of an optional data fix, else ``None``."""
    if not sql.startswith(_OPTIONAL_DATA_FIX):
        return None
    target = sql[len(_OPTIONAL_DATA_FIX) :].split(" */", 1)[0]
    table, _, column = target.partition(".")
    return table, column


class _LockWait:
    """Run statements, waiting in short steps while another connection is in the way.

    One limit, :data:`_OPEN_BUSY_TIMEOUT_MS`, covers every statement run through
    the same object. SQLite does not call its busy handler for all of them (the
    switch to WAL fails at once), so the retry is needed either way.
    """

    def __init__(
        self, conn: sqlite3.Connection, stop_requested: Callable[[], bool] | None = None
    ) -> None:
        self._conn = conn
        self._stop_requested = stop_requested
        self._left = _OPEN_BUSY_TIMEOUT_MS / 1000

    def execute(self, sql: str) -> sqlite3.Cursor:
        """Execute *sql* as soon as the database lets it through.

        Raises:
            sqlite3.OperationalError: If the file stays locked beyond the limit.
            KeyboardInterrupt: If a stop is requested while waiting.
        """
        while True:
            started = time.monotonic()
            try:
                return self._conn.execute(sql)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) or self._left <= 0:
                    raise
            if self._stop_requested is not None and self._stop_requested():
                raise KeyboardInterrupt
            time.sleep(0.02)
            self._left -= time.monotonic() - started


@_serialise_connection_access
class ProgressDB:
    """Track which images have been processed to enable incremental re-runs."""

    # Each entry is (target_version, sql_statement).
    # Version 1 is the baseline schema created by _BASELINE_TABLE.
    # Migrations are applied in ascending version order on every open.
    _MIGRATIONS: tuple[tuple[int, str], ...] = (
        (2, "ALTER TABLE processed_images ADD COLUMN scene_category TEXT"),
        (2, "ALTER TABLE processed_images ADD COLUMN emotional_tone TEXT"),
        (2, "ALTER TABLE processed_images ADD COLUMN cleanup_class TEXT"),
        (2, "ALTER TABLE processed_images ADD COLUMN has_text INTEGER DEFAULT 0"),
        (2, "ALTER TABLE processed_images ADD COLUMN text_summary TEXT"),
        (2, "ALTER TABLE processed_images ADD COLUMN event_hint TEXT"),
        (2, "ALTER TABLE processed_images ADD COLUMN significance TEXT"),
        (
            3,
            """CREATE TABLE IF NOT EXISTS persons (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                label     TEXT NOT NULL DEFAULT '',
                confirmed INTEGER NOT NULL DEFAULT 0
            )""",
        ),
        (
            3,
            """CREATE TABLE IF NOT EXISTS faces (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                image_path TEXT NOT NULL,
                bbox_x     INTEGER NOT NULL DEFAULT 0,
                bbox_y     INTEGER NOT NULL DEFAULT 0,
                bbox_w     INTEGER NOT NULL DEFAULT 0,
                bbox_h     INTEGER NOT NULL DEFAULT 0,
                confidence REAL NOT NULL DEFAULT 0.0,
                embedding  BLOB,
                person_id  INTEGER REFERENCES persons(id)
            )""",
        ),
        (3, "CREATE INDEX IF NOT EXISTS idx_faces_image ON faces(image_path)"),
        (3, "CREATE INDEX IF NOT EXISTS idx_faces_person ON faces(person_id)"),
        (4, "ALTER TABLE processed_images ADD COLUMN nearest_city TEXT"),
        (4, "ALTER TABLE processed_images ADD COLUMN nearest_region TEXT"),
        (4, "ALTER TABLE processed_images ADD COLUMN nearest_country TEXT"),
        (
            5,
            """CREATE TABLE IF NOT EXISTS judge_scores (
                file_path          TEXT PRIMARY KEY,
                scored_at          TEXT NOT NULL,
                weighted_score     REAL NOT NULL,
                core_score         REAL NOT NULL,
                visible_score      REAL NOT NULL,
                verdict            TEXT,
                impact             REAL,
                story_subject      REAL,
                composition_center REAL,
                lighting           REAL,
                creativity_style   REAL,
                color_mood         REAL,
                presentation_crop  REAL,
                technical_excellence REAL,
                focus_sharpness    REAL,
                exposure_tonal     REAL,
                noise_cleanliness  REAL,
                subject_separation REAL,
                edit_integrity     REAL
            )""",
        ),
        (6, "ALTER TABLE persons ADD COLUMN source TEXT NOT NULL DEFAULT 'auto'"),
        (6, "ALTER TABLE persons ADD COLUMN trusted INTEGER NOT NULL DEFAULT 0"),
        # 0.10.0: simple-prompt judge stores the model's natural-language
        # justification next to the integer score.
        (7, "ALTER TABLE judge_scores ADD COLUMN reason TEXT"),
        # 0.12.0: persist the photo's EXIF capture timestamp so the Query
        # page can show "when the photo was taken" without re-reading EXIF.
        (8, "ALTER TABLE processed_images ADD COLUMN image_date TEXT"),
        # 0.13.6: indexes on filter/sort columns to speed up paginated queries.
        (9, "CREATE INDEX IF NOT EXISTS idx_pi_status ON processed_images(status)"),
        (9, "CREATE INDEX IF NOT EXISTS idx_pi_cleanup ON processed_images(cleanup_class)"),
        (9, "CREATE INDEX IF NOT EXISTS idx_pi_date ON processed_images(processed_at)"),
        # 0.16.6: faces can be explicitly dismissed so auto-clustering skips them.
        (10, "ALTER TABLE faces ADD COLUMN ignored INTEGER NOT NULL DEFAULT 0"),
        (10, "CREATE INDEX IF NOT EXISTS idx_faces_ignored ON faces(ignored)"),
        # 0.16.6: track images already face-scanned so zero-face images are not
        # re-scanned on every subsequent faces scan run.
        (
            11,
            """CREATE TABLE IF NOT EXISTS face_scanned_images (
                image_path TEXT PRIMARY KEY
            )""",
        ),
        # 0.29.0: single-score judge — add score column and populate from
        # weighted_score (the two are numerically identical for all existing
        # rows because all 13 per-criterion fields were set to the same value).
        (12, "ALTER TABLE judge_scores ADD COLUMN score REAL"),
        (12, "UPDATE judge_scores SET score = weighted_score WHERE score IS NULL"),
        # 0.30.0: duplicate & burst resolution workflow. The perceptual hash
        # and pixel dimensions live on the image row (one hash per photo);
        # group membership and what was done to each copy live in their own
        # tables so a rescan can rebuild the plan without losing history.
        (13, "ALTER TABLE processed_images ADD COLUMN phash TEXT"),
        (13, "ALTER TABLE processed_images ADD COLUMN width INTEGER"),
        (13, "ALTER TABLE processed_images ADD COLUMN height INTEGER"),
        (
            13,
            """CREATE TABLE IF NOT EXISTS dedup_groups (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                threshold   INTEGER NOT NULL,
                kind        TEXT NOT NULL DEFAULT 'duplicate',
                created_at  TEXT NOT NULL,
                resolved_at TEXT,
                keep_path   TEXT
            )""",
        ),
        (
            13,
            """CREATE TABLE IF NOT EXISTS dedup_members (
                group_id  INTEGER NOT NULL REFERENCES dedup_groups(id),
                file_path TEXT NOT NULL PRIMARY KEY,
                action    TEXT,
                moved_to  TEXT,
                acted_at  TEXT
            )""",
        ),
        (13, "CREATE INDEX IF NOT EXISTS idx_dedup_members_group ON dedup_members(group_id)"),
        (13, "CREATE INDEX IF NOT EXISTS idx_pi_phash ON processed_images(phash)"),
        # 0.31.0: /map and /timeline. Until now only the reverse-geocoded place
        # names were persisted, so the EXIF coordinates on ``ImageResult`` were
        # thrown away after the run. Store them (plus the covering indexes the
        # cluster and month-histogram queries need) so the map can bin photos
        # SQL-side. Existing libraries backfill with
        # ``pyimgtag run … --resume-from-db`` (re-reads EXIF, no model calls).
        (14, "ALTER TABLE processed_images ADD COLUMN gps_lat REAL"),
        (14, "ALTER TABLE processed_images ADD COLUMN gps_lon REAL"),
        (14, "CREATE INDEX IF NOT EXISTS idx_pi_gps ON processed_images(gps_lat, gps_lon)"),
        (14, "CREATE INDEX IF NOT EXISTS idx_pi_image_date ON processed_images(image_date)"),
        # 0.32.0: semantic search. One CLIP embedding per photo, stored as a
        # little-endian float32 blob (512 floats = 2 KB). ``model`` is part of
        # the row because vectors from different models are not comparable, so
        # changing the model has to invalidate the index rather than silently
        # mix spaces. size+mtime mirror processed_images so re-indexing an
        # unchanged library does no model work.
        (
            15,
            """CREATE TABLE IF NOT EXISTS image_embeddings (
                file_path  TEXT PRIMARY KEY,
                model      TEXT NOT NULL,
                dim        INTEGER NOT NULL,
                embedding  BLOB NOT NULL,
                file_size  INTEGER,
                file_mtime REAL,
                indexed_at TEXT NOT NULL
            )""",
        ),
        (15, "CREATE INDEX IF NOT EXISTS idx_embeddings_model ON image_embeddings(model)"),
        # 0.33.0: events and trips. The clustering is recomputed from scratch
        # on every `events detect`, so identity has to live here: an event a
        # user renamed, or turned into an Apple Photos album, keeps its id when
        # new photos arrive (see EventsDB.reconcile). trip_id groups
        # consecutive same-place events into the tier above.
        (
            16,
            """CREATE TABLE IF NOT EXISTS events (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                named_by    TEXT,
                started_at  TEXT NOT NULL,
                ended_at    TEXT NOT NULL,
                place       TEXT,
                trip_id     INTEGER,
                detected_at TEXT NOT NULL
            )""",
        ),
        (
            16,
            """CREATE TABLE IF NOT EXISTS event_members (
                file_path TEXT PRIMARY KEY,
                event_id  INTEGER NOT NULL REFERENCES events(id)
            )""",
        ),
        (16, "CREATE INDEX IF NOT EXISTS idx_event_members_event ON event_members(event_id)"),
        (16, "CREATE INDEX IF NOT EXISTS idx_events_started ON events(started_at)"),
        (16, "CREATE INDEX IF NOT EXISTS idx_events_trip ON events(trip_id)"),
        # 0.34.0: video. media_type separates clips from stills so `query
        # --type` and the webapp badges can tell them apart; duration_sec is
        # what a grid overlay shows. Existing rows predate video entirely, so
        # the default backfills them as images in one statement.
        (17, "ALTER TABLE processed_images ADD COLUMN media_type TEXT DEFAULT 'image'"),
        (17, "ALTER TABLE processed_images ADD COLUMN duration_sec REAL"),
        (17, "UPDATE processed_images SET media_type = 'image' WHERE media_type IS NULL"),
        (17, "CREATE INDEX IF NOT EXISTS idx_pi_media_type ON processed_images(media_type)"),
        # 0.35.0: one place name per field (#460). Nominatim returns multilingual
        # places as every official name joined by a separator; #446 keeps only
        # the first for new lookups (geocoder.native_name). These rewrite rows
        # tagged before that with the same rule.
        (18, _first_name_update("nearest_country", "country")),
        (18, _first_name_update("nearest_region", "region")),
        (18, _first_name_update("nearest_city", "locality")),
        # 0.35.0: the ISO 3166-1 alpha-2 code Nominatim returns with every
        # reply, so `--country KE` matches without a name table. Older rows
        # stay NULL and keep matching through the alias table: the geocode
        # cache they came from never stored the code, so there is nothing
        # local to backfill from, and a migration makes no network calls.
        # `run --resume-from-db` fills the gap once a lookup carries a code.
        (19, "ALTER TABLE processed_images ADD COLUMN nearest_country_code TEXT"),
    )

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        must_exist: bool = False,
        stop_requested: Callable[[], bool] | None = None,
    ) -> None:
        """Open (creating if needed) the SQLite progress database.

        Args:
            db_path: Path to the database file. When ``None``, defaults to
                ``~/.cache/pyimgtag/progress.db``.
            must_exist: When True, a missing file raises
                :class:`DatabaseNotFoundError` before anything is created on
                disk (no parent directory, no file). Read-only commands pass
                it when the user named ``--db`` explicitly.
            stop_requested: Asked while opening waits for another connection;
                ``True`` ends the wait with ``KeyboardInterrupt``. For a caller
                whose signal handler only sets a flag.

        The parent directory is created if missing, the connection is opened
        with ``check_same_thread=False`` (a background thread may read while the
        main thread writes) in WAL journal mode, and the schema plus any pending
        versioned migrations run on open.

        Raises:
            DatabaseNotFoundError: If ``must_exist`` is True and the file is
                missing.
            sqlite3.DatabaseError: If the file is not a usable database or a
                migration cannot be applied.
        """
        if db_path is None:
            db_path = Path.home() / ".cache" / "pyimgtag" / "progress.db"
        self._path = Path(db_path).expanduser()
        if must_exist:
            # Path("") is ".", so an empty --db is reported as such rather
            # than as a missing "."; an unreadable parent counts as missing.
            if str(db_path) == "":
                raise DatabaseNotFoundError("''")
            try:
                present = self._path.is_file()
            except OSError:
                present = False
            if not present:
                raise DatabaseNotFoundError(self._path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        # The --city/--country match: accent/case folding plus name aliases.
        self._conn.create_function(PLACE_MATCH_SQL, 3, place_matches, deterministic=True)
        # The --country form also takes the row's stored ISO code.
        self._conn.create_function(PLACE_MATCH_SQL, 4, place_matches, deterministic=True)
        self._conn.create_function(TEXT_LOWER_SQL, 1, text_lower, deterministic=True)
        try:
            self._conn.execute(f"PRAGMA busy_timeout = {_OPEN_BUSY_SLICE_MS}")
            wait = _LockWait(self._conn, stop_requested)
            # Checked before anything writes to the file, WAL mode included.
            self._refuse_newer_schema(wait)
            wait.execute("PRAGMA journal_mode=WAL")
            self._migrate(wait)
            self._conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        except BaseException as exc:
            # Release the file (Windows keeps it locked while a connection
            # is open) so the caller can move or delete it.
            self._conn.close()
            if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
                raise DatabaseBusyError(self._path) from exc
            raise

    @property
    def _lock(self) -> threading.RLock:
        """Re-entrant lock serialising every use of :attr:`_conn`.

        The dashboard shares one connection between the event loop,
        ``asyncio.to_thread`` workers and job threads; without this lock a
        rollback in one thread can undo half of another thread's write.
        Created lazily so instances built with ``ProgressDB.__new__`` (and an
        injected ``_conn``) get one too.
        """
        lock: threading.RLock | None = self.__dict__.get("_db_lock")
        if lock is None:
            with _LOCK_CREATION_GUARD:
                lock = self.__dict__.get("_db_lock")
                if lock is None:
                    lock = threading.RLock()
                    self.__dict__["_db_lock"] = lock
        return lock

    @property
    def path(self) -> Path:
        """Filesystem path to the backing SQLite database file."""
        return self._path

    # Domain helpers are exposed as properties that bind to the *current*
    # ``self._conn`` on every access (construction is a single attribute
    # assignment). This keeps the long-standing test/caller pattern of
    # ``ProgressDB.__new__`` + injecting ``_conn`` working without
    # re-running ``__init__``.

    @property
    def _images(self) -> ImageDB:
        """Image-progress domain helper bound to the current connection."""
        return ImageDB(self._conn)

    @property
    def _faces(self) -> FaceDB:
        """Face/person domain helper bound to the current connection."""
        return FaceDB(self._conn)

    @property
    def _judge(self) -> JudgeDB:
        """Judge-score domain helper bound to the current connection."""
        return JudgeDB(self._conn)

    @property
    def _insights(self) -> InsightsDB:
        """Library-aggregation helper bound to the current connection."""
        return InsightsDB(self._conn)

    @property
    def _dedup(self) -> DedupDB:
        """Duplicate-group helper bound to the current connection."""
        return DedupDB(self._conn)

    @property
    def _map(self) -> MapDB:
        """Map/timeline aggregation helper bound to the current connection."""
        return MapDB(self._conn)

    @property
    def _search(self) -> SearchDB:
        """Semantic-search embedding helper bound to the current connection."""
        return SearchDB(self._conn)

    @property
    def _events(self) -> EventsDB:
        """Event/trip helper bound to the current connection."""
        return EventsDB(self._conn)

    # --- events / trips (delegated to EventsDB) ---

    def list_events(self, limit: int | None = None) -> list[dict]:
        """Delegate to :meth:`EventsDB.list_events`."""
        return self._events.list_events(limit)

    def get_event(self, event_id: int) -> dict | None:
        """Delegate to :meth:`EventsDB.get_event`."""
        return self._events.get_event(event_id)

    def event_paths(self, event_id: int) -> set[str]:
        """Delegate to :meth:`EventsDB.event_paths`."""
        return self._events.event_paths(event_id)

    def event_for_path(self, file_path: str) -> int | None:
        """Delegate to :meth:`EventsDB.event_for_path`."""
        return self._events.event_for_path(file_path)

    def event_stats(self) -> dict[str, int]:
        """Delegate to :meth:`EventsDB.event_stats`."""
        return self._events.event_stats()

    def rename_event(self, event_id: int, name: str) -> bool:
        """Delegate to :meth:`EventsDB.rename_event`."""
        return self._events.rename_event(event_id, name)

    def set_event_name(self, event_id: int, name: str, named_by: str) -> None:
        """Delegate to :meth:`EventsDB.set_event_name`."""
        self._events.set_event_name(event_id, name, named_by)

    def unnamed_events(self) -> list[dict]:
        """Delegate to :meth:`EventsDB.unnamed_events`."""
        return self._events.unnamed_events()

    def reconcile_events(self, clusters: list[dict]) -> dict[str, int]:
        """Delegate to :meth:`EventsDB.reconcile`."""
        return self._events.reconcile(clusters)

    def clear_events(self) -> int:
        """Delegate to :meth:`EventsDB.clear_events`."""
        return self._events.clear_events()

    # --- semantic search (delegated to SearchDB) ---

    def needs_embedding(self, file_path: Path, model: str) -> bool:
        """Delegate to :meth:`SearchDB.needs_embedding`."""
        return self._search.needs_embedding(file_path, model)

    def upsert_embedding(self, file_path: Path, model: str, embedding: np.ndarray) -> None:
        """Delegate to :meth:`SearchDB.upsert_embedding`."""
        self._search.upsert_embedding(file_path, model, embedding)

    def get_embedding(self, file_path: Path | str) -> np.ndarray | None:
        """Delegate to :meth:`SearchDB.get_embedding`."""
        return self._search.get_embedding(file_path)

    def embedded_paths(self) -> list[str]:
        """Delegate to :meth:`SearchDB.embedded_paths`."""
        return self._search.embedded_paths()

    def delete_embeddings(self, paths: list[str]) -> int:
        """Delegate to :meth:`SearchDB.delete_embeddings`."""
        return self._search.delete_embeddings(paths)

    def clear_embeddings(self, model: str | None = None) -> int:
        """Delegate to :meth:`SearchDB.clear_embeddings`."""
        return self._search.clear_embeddings(model)

    def embedding_stats(self) -> dict[str, int | str | None]:
        """Delegate to :meth:`SearchDB.embedding_stats`."""
        return self._search.embedding_stats()

    def search_similar(
        self,
        query: np.ndarray,
        limit: int = 20,
        allowed_paths: set[str] | None = None,
        min_score: float | None = None,
        exclude_paths: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        """Delegate to :meth:`SearchDB.search_similar`."""
        return self._search.search_similar(query, limit, allowed_paths, min_score, exclude_paths)

    # --- map / timeline (delegated to MapDB) ---

    def gps_coverage(self) -> dict[str, int]:
        """Delegate to :meth:`MapDB.gps_coverage`."""
        return self._map.gps_coverage()

    def map_clusters(
        self,
        bbox: tuple[float, float, float, float] | None = None,
        zoom: int = 2,
        limit: int = MAX_CELLS,
    ) -> list[dict]:
        """Delegate to :meth:`MapDB.clusters`."""
        return self._map.clusters(bbox, zoom, limit)

    def timeline_months(self) -> list[dict]:
        """Delegate to :meth:`MapDB.timeline_months`."""
        return self._map.timeline_months()

    def timeline_days(self, month: str) -> list[dict]:
        """Delegate to :meth:`MapDB.timeline_days`."""
        return self._map.timeline_days(month)

    def get_insights(self, top_n: int = 10) -> dict:
        """Delegate to :meth:`InsightsDB.compute`."""
        return self._insights.compute(top_n=top_n)

    def _refuse_newer_schema(self, wait: _LockWait) -> None:
        """Raise :class:`SchemaTooNewError` if the file is ahead of this code."""
        current: int = wait.execute("PRAGMA user_version").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise SchemaTooNewError(self._path, current, SCHEMA_VERSION)

    def _holds_rows(self) -> bool:
        """Whether any table has a row, so that a copy would keep something.

        A table that cannot be read counts as one with rows. It is read through
        a connection of its own, because SQLite goes on refusing statements in
        a write transaction that met a damaged page.
        """
        with contextlib.closing(sqlite3.connect(str(self._path))) as source:
            tables = source.execute(
                "SELECT name FROM sqlite_master"
                " WHERE type = 'table' AND sql NOT LIKE 'CREATE VIRTUAL%'"
            ).fetchall()
            for (name,) in tables:
                quoted = name.replace('"', '""')
                try:
                    row = source.execute(f'SELECT 1 FROM "{quoted}" LIMIT 1').fetchone()  # nosec B608
                except sqlite3.DatabaseError:
                    return True
                if row:
                    return True
        return False

    def _migrate(self, wait: _LockWait | None = None) -> None:
        """Create the baseline table and apply any pending versioned migrations.

        An existing database is first copied to ``<db>.bak-v<old version>`` (see
        :meth:`_backup_before_migrating`). A file with no rows is not: the copy
        would keep nothing, and replace the backup of an earlier database. The
        baseline is what a pre-versioning file (version 0) has, so its backup
        is ``.bak-v1``.

        Args:
            wait: The waiting limit shared with the rest of the open.
        """
        wait = wait or _LockWait(self._conn)
        current: int = wait.execute("PRAGMA user_version").fetchone()[0]
        if not any(ver > current for ver, _ in self._MIGRATIONS):
            if wait.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'processed_images'"
            ).fetchone():
                return  # a current database takes no write lock
        # Data fixes call the geocoder's own naming rule (v18).
        self._conn.create_function(_NATIVE_NAME_SQL, 2, _native_name_sql, deterministic=True)
        # One transaction for the baseline and all versions. Nobody sees a half
        # made database, and an upgrade that stops part way leaves the old one,
        # so the next attempt backs up the same data again.
        wait.execute("BEGIN IMMEDIATE")
        try:
            # Read again under the lock: another process may have upgraded the
            # file, to a newer schema too, since the look above.
            self._refuse_newer_schema(wait)
            current = wait.execute("PRAGMA user_version").fetchone()[0]
            pending_versions = sorted({ver for ver, _ in self._MIGRATIONS if ver > current})
            if (
                pending_versions
                and os.environ.get(NO_MIGRATION_BACKUP_ENV) != "1"
                and self._holds_rows()
            ):
                self._backup_before_migrating(max(current, 1))
            self._conn.execute(_BASELINE_TABLE)
            for target_ver in pending_versions:
                for sql in (sql for ver, sql in self._MIGRATIONS if ver == target_ver):
                    optional = _optional_column(sql)
                    if optional is not None and not self._has_column(*optional):
                        continue  # a data fix for a column this table never had
                    try:
                        self._conn.execute(sql)
                    except sqlite3.OperationalError as exc:
                        # Tolerate "duplicate column name" so re-running migrations
                        # on an already-migrated DB is safe.
                        if "duplicate column name" not in str(exc).lower():
                            raise
                self._conn.execute(f"PRAGMA user_version = {int(target_ver)}")  # nosec B608
            # Without WAL, readers have to leave first.
            wait.execute("COMMIT")
        except BaseException:
            self._conn.rollback()
            raise

    def _has_column(self, table: str, column: str) -> bool:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()  # nosec B608
        return any(row[1] == column for row in rows)

    def _backup_before_migrating(self, version: int) -> Path:
        """Copy the database to ``<db>.bak-v<version>``; keep only that backup.

        Some migrations rewrite data, so the copy is the way back. The caller
        holds the write lock and has changed nothing yet, so no other process
        can change the file meanwhile. The copy is read through a second
        connection, because SQLite cannot copy from one that is in a write
        transaction. It is written to a uniquely named temporary file (what a
        killed run left behind cannot clash) and renamed into place. Then
        every other ``<db>.bak-v<N>`` of this database is removed; names are
        matched literally, so ``lib[1].db`` never touches ``lib1.db``'s
        backups.

        Raises:
            MigrationBackupError: If the copy cannot be written.
        """
        name = self._path.name
        target = self._path.with_name(f"{name}.bak-v{int(version)}")
        partial: Path | None = None
        try:
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=f"{name}.bak-tmp-")
            os.close(fd)
            partial = Path(tmp)
            dest = sqlite3.connect(str(partial))
            try:
                with contextlib.closing(sqlite3.connect(str(self._path))) as source:
                    source.backup(dest)
            finally:
                # Closed before the rename: Windows cannot replace an open file.
                dest.close()
            os.replace(partial, target)
        except (OSError, sqlite3.Error) as exc:
            if partial is not None:
                # On a full disk SQLite leaves the journal of the copy behind.
                for left in (partial, Path(f"{partial}-journal")):
                    with contextlib.suppress(OSError):
                        left.unlink(missing_ok=True)
            raise MigrationBackupError(self._path, exc) from exc
        backup_name = re.compile(re.escape(name) + r"\.bak-v\d+")
        for old in self._path.parent.iterdir():
            if old != target and backup_name.fullmatch(old.name):
                with contextlib.suppress(OSError):
                    old.unlink()
        return target

    # --- image progress methods (delegated to ImageDB) ---

    def is_processed(self, file_path: Path) -> bool:
        """Delegate to :meth:`ImageDB.is_processed`."""
        return self._images.is_processed(file_path)

    def mark_done(self, file_path: Path, result: ImageResult) -> None:
        """Delegate to :meth:`ImageDB.mark_done`."""
        self._images.mark_done(file_path, result)

    def get_stats(self) -> dict:
        """Delegate to :meth:`ImageDB.get_stats`."""
        return self._images.get_stats()

    def reset_all(self) -> int:
        """Delegate to :meth:`ImageDB.reset_all`."""
        return self._images.reset_all()

    def reset_by_status(self, status: str) -> int:
        """Delegate to :meth:`ImageDB.reset_by_status`."""
        return self._images.reset_by_status(status)

    def place_names(self, kind: str) -> list[tuple[str, int]]:
        """Distinct stored ``"country"`` or ``"city"`` names, most photos first."""
        return self._images.place_names(kind)

    def query_images(
        self,
        tag: str | None = None,
        has_text: bool | None = None,
        cleanup_class: str | None = None,
        scene_category: str | None = None,
        city: str | None = None,
        country: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        min_judge_score: int | None = None,
        max_judge_score: int | None = None,
        judged: bool | None = None,
        sort: str = "path_asc",
        tags_any: list[str] | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        date_prefix: str | None = None,
        media_type: str | None = None,
        event_id: int | None = None,
        offset: int = 0,
        with_sort_key: bool = False,
    ) -> list[dict]:
        """Delegate to :meth:`ImageDB.query_images`."""
        return self._images.query_images(
            tag,
            has_text,
            cleanup_class,
            scene_category,
            city,
            country,
            status,
            limit,
            min_judge_score,
            max_judge_score,
            judged,
            sort,
            tags_any,
            bbox,
            date_prefix,
            media_type,
            event_id,
            offset,
            with_sort_key,
        )

    def query_position(
        self, after_path: str, after_key: str | float | None, sort: str, **filters: Any
    ) -> tuple[int, int]:
        """Delegate to :meth:`ImageDB.query_position`."""
        return self._images.query_position(after_path, after_key, sort, **filters)

    def export_rows(self) -> list[dict]:
        """Delegate to :meth:`ImageDB.export_rows`."""
        return self._images.export_rows()

    def get_tag_counts(self) -> list[tuple[str, int]]:
        """Delegate to :meth:`ImageDB.get_tag_counts`."""
        return self._images.get_tag_counts()

    def rename_tag(self, old_tag: str, new_tag: str) -> int:
        """Delegate to :meth:`ImageDB.rename_tag`."""
        return self._images.rename_tag(old_tag, new_tag)

    def delete_tag(self, tag: str) -> int:
        """Delegate to :meth:`ImageDB.delete_tag`."""
        return self._images.delete_tag(tag)

    def merge_tags(self, source_tag: str, target_tag: str) -> int:
        """Delegate to :meth:`ImageDB.merge_tags`."""
        return self._images.merge_tags(source_tag, target_tag)

    def get_cleanup_candidates(self, include_review: bool = False) -> list[dict]:
        """Delegate to :meth:`ImageDB.get_cleanup_candidates`."""
        return self._images.get_cleanup_candidates(include_review)

    def get_images(
        self,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        cleanup_class: str | None = None,
        sort: str = "path_asc",
    ) -> list[dict]:
        """Delegate to :meth:`ImageDB.get_images`."""
        return self._images.get_images(limit, offset, status, cleanup_class, sort)

    def count_images(
        self,
        status: str | None = None,
        cleanup_class: str | None = None,
    ) -> int:
        """Delegate to :meth:`ImageDB.count_images`."""
        return self._images.count_images(status, cleanup_class)

    def get_image(self, file_path: str) -> dict | None:
        """Delegate to :meth:`ImageDB.get_image`."""
        return self._images.get_image(file_path)

    def get_known_file_path(self, file_path: str) -> str | None:
        """Delegate to :meth:`ImageDB.get_known_file_path`."""
        return self._images.get_known_file_path(file_path)

    def update_image_tags(self, file_path: str, tags: list[str]) -> None:
        """Delegate to :meth:`ImageDB.update_image_tags`."""
        self._images.update_image_tags(file_path, tags)

    def capture_date_rows(self) -> list[tuple[str, str | None, str]]:
        """Delegate to :meth:`ImageDB.capture_date_rows`."""
        return self._images.capture_date_rows()

    def update_image_dates(self, changes: list[tuple[str, str | None]]) -> None:
        """Delegate to :meth:`ImageDB.update_image_dates`."""
        self._images.update_image_dates(changes)

    def update_image_cleanup(self, file_path: str, cleanup_class: str | None) -> None:
        """Delegate to :meth:`ImageDB.update_image_cleanup`."""
        self._images.update_image_cleanup(file_path, cleanup_class)

    def delete_image(self, file_path: str) -> bool:
        """Delegate to :meth:`ImageDB.delete_image`."""
        return self._images.delete_image(file_path)

    @_locked_iter
    def iter_image_paths(self, batch_size: int = _DEFAULT_PATH_BATCH_SIZE) -> "Iterator[str]":
        """Delegate to :meth:`ImageDB.iter_image_paths`."""
        return self._images.iter_image_paths(batch_size)

    def delete_image_rows(self, paths: list[str]) -> int:
        """Delegate to :meth:`ImageDB.delete_image_rows`."""
        return self._images.delete_image_rows(paths)

    # --- face pipeline methods (delegated to FaceDB) ---

    def insert_face(
        self,
        image_path: str,
        detection: FaceDetection,
        embedding: np.ndarray | None = None,
    ) -> int:
        """Delegate to :meth:`FaceDB.insert_face`."""
        return self._faces.insert_face(image_path, detection, embedding)

    def get_faces_by_uuid(self, uuid: str) -> list[dict]:
        """Delegate to :meth:`FaceDB.get_faces_by_uuid`."""
        return self._faces.get_faces_by_uuid(uuid)

    def has_photos_person(self, label: str) -> bool:
        """Delegate to :meth:`FaceDB.has_photos_person`."""
        return self._faces.has_photos_person(label)

    def get_photos_person_id(self, label: str) -> int | None:
        """Delegate to :meth:`FaceDB.get_photos_person_id`."""
        return self._faces.get_photos_person_id(label)

    def mark_face_scanned(self, image_path: str) -> None:
        """Delegate to :meth:`FaceDB.mark_face_scanned`."""
        self._faces.mark_face_scanned(image_path)

    def is_face_scanned(self, image_path: str) -> bool:
        """Delegate to :meth:`FaceDB.is_face_scanned`."""
        return self._faces.is_face_scanned(image_path)

    def get_faces_for_image(self, image_path: str) -> list[dict]:
        """Delegate to :meth:`FaceDB.get_faces_for_image`."""
        return self._faces.get_faces_for_image(image_path)

    def get_all_embeddings(self) -> list[tuple[int, np.ndarray]]:
        """Delegate to :meth:`FaceDB.get_all_embeddings`."""
        return self._faces.get_all_embeddings()

    def get_clusterable_embeddings(self) -> list[tuple[int, np.ndarray]]:
        """Delegate to :meth:`FaceDB.get_clusterable_embeddings`."""
        return self._faces.get_clusterable_embeddings()

    def get_embeddings_for_faces(self, face_ids: list[int]) -> dict[int, np.ndarray]:
        """Delegate to :meth:`FaceDB.get_embeddings_for_faces`."""
        return self._faces.get_embeddings_for_faces(face_ids)

    def get_person_embeddings(self, person_id: int) -> list[np.ndarray]:
        """Delegate to :meth:`FaceDB.get_person_embeddings`."""
        return self._faces.get_person_embeddings(person_id)

    def set_person_id(self, face_id: int, person_id: int) -> None:
        """Delegate to :meth:`FaceDB.set_person_id`."""
        self._faces.set_person_id(face_id, person_id)

    def set_person_id_many(self, face_ids: list[int], person_id: int) -> None:
        """Delegate to :meth:`FaceDB.set_person_id_many`."""
        self._faces.set_person_id_many(face_ids, person_id)

    def get_person(self, person_id: int) -> PersonCluster | None:
        """Delegate to :meth:`FaceDB.get_person`."""
        return self._faces.get_person(person_id)

    def person_exists(self, person_id: int) -> bool:
        """Delegate to :meth:`FaceDB.person_exists`."""
        return self._faces.person_exists(person_id)

    def largest_other_person(self, person_id: int) -> tuple[int, str] | None:
        """Delegate to :meth:`FaceDB.largest_other_person`."""
        return self._faces.largest_other_person(person_id)

    def create_person(
        self,
        label: str = "",
        confirmed: bool = False,
        source: str = "auto",
        trusted: bool = False,
    ) -> int:
        """Delegate to :meth:`FaceDB.create_person`."""
        return self._faces.create_person(label, confirmed, source, trusted)

    def paths_for_person_label(self, label: str) -> set[str]:
        """Delegate to :meth:`FaceDB.paths_for_person_label`."""
        return self._faces.paths_for_person_label(label)

    def get_persons(self) -> list[PersonCluster]:
        """Delegate to :meth:`FaceDB.get_persons`."""
        return self._faces.get_persons()

    def update_person_label(self, person_id: int, label: str) -> None:
        """Delegate to :meth:`FaceDB.update_person_label`."""
        self._faces.update_person_label(person_id, label)

    def confirm_person(self, person_id: int) -> None:
        """Delegate to :meth:`FaceDB.confirm_person`."""
        self._faces.confirm_person(person_id)

    def merge_persons(self, source_id: int, target_id: int) -> None:
        """Delegate to :meth:`FaceDB.merge_persons`."""
        self._faces.merge_persons(source_id, target_id)

    def delete_person(self, person_id: int) -> None:
        """Delegate to :meth:`FaceDB.delete_person`."""
        self._faces.delete_person(person_id)

    def confirm_persons(self, person_ids: list[int]) -> int:
        """Delegate to :meth:`FaceDB.confirm_persons`."""
        return self._faces.confirm_persons(person_ids)

    def delete_persons(self, person_ids: list[int]) -> int:
        """Delegate to :meth:`FaceDB.delete_persons`."""
        return self._faces.delete_persons(person_ids)

    def clear_auto_persons(self) -> None:
        """Delegate to :meth:`FaceDB.clear_auto_persons`."""
        self._faces.clear_auto_persons()

    def reset_all_faces(self, *, dry_run: bool = False) -> dict[str, int]:
        """Delegate to :meth:`FaceDB.reset_all_faces`."""
        return self._faces.reset_all_faces(dry_run=dry_run)

    def reset_untrusted_faces(self, *, dry_run: bool = False) -> dict[str, int]:
        """Delegate to :meth:`FaceDB.reset_untrusted_faces`."""
        return self._faces.reset_untrusted_faces(dry_run=dry_run)

    def count_auto_persons(self) -> int:
        """Delegate to :meth:`FaceDB.count_auto_persons`."""
        return self._faces.count_auto_persons()

    def get_auto_person_ids(self) -> set[int]:
        """Delegate to :meth:`FaceDB.get_auto_person_ids`."""
        return self._faces.get_auto_person_ids()

    def ignore_face(self, face_id: int) -> None:
        """Delegate to :meth:`FaceDB.ignore_face`."""
        self._faces.ignore_face(face_id)

    def restore_face(self, face_id: int) -> None:
        """Delegate to :meth:`FaceDB.restore_face`."""
        self._faces.restore_face(face_id)

    def get_ignored_faces(self, limit: int | None = None, offset: int = 0) -> list[dict]:
        """Delegate to :meth:`FaceDB.get_ignored_faces`."""
        return self._faces.get_ignored_faces(limit, offset)

    def count_ignored_faces(self) -> int:
        """Delegate to :meth:`FaceDB.count_ignored_faces`."""
        return self._faces.count_ignored_faces()

    def get_unassigned_faces(
        self, limit: int | None = None, offset: int = 0, order_by_confidence: bool = False
    ) -> list[dict]:
        """Delegate to :meth:`FaceDB.get_unassigned_faces`."""
        return self._faces.get_unassigned_faces(limit, offset, order_by_confidence)

    def count_unassigned_faces(self) -> int:
        """Delegate to :meth:`FaceDB.count_unassigned_faces`."""
        return self._faces.count_unassigned_faces()

    def unassign_face(self, face_id: int) -> None:
        """Delegate to :meth:`FaceDB.unassign_face`."""
        self._faces.unassign_face(face_id)

    def get_faces_for_person(
        self,
        person_id: int,
        limit: int | None = None,
        offset: int = 0,
        order_by_confidence: bool = False,
    ) -> list[dict]:
        """Delegate to :meth:`FaceDB.get_faces_for_person`."""
        return self._faces.get_faces_for_person(person_id, limit, offset, order_by_confidence)

    def count_faces_for_person(self, person_id: int) -> int:
        """Delegate to :meth:`FaceDB.count_faces_for_person`."""
        return self._faces.count_faces_for_person(person_id)

    def get_assigned_faces(self) -> list[dict]:
        """Delegate to :meth:`FaceDB.get_assigned_faces`."""
        return self._faces.get_assigned_faces()

    def get_face_count(self) -> int:
        """Delegate to :meth:`FaceDB.get_face_count`."""
        return self._faces.get_face_count()

    def get_face_by_id(self, face_id: int) -> dict | None:
        """Delegate to :meth:`FaceDB.get_face_by_id`."""
        return self._faces.get_face_by_id(face_id)

    def save_judge_result(self, result: "JudgeResult") -> None:
        """Delegate to :meth:`JudgeDB.save_judge_result`."""
        self._judge.save_judge_result(result)

    def get_judge_result(self, file_path: str) -> dict | None:
        """Delegate to :meth:`JudgeDB.get_judge_result`."""
        return self._judge.get_judge_result(file_path)

    def get_all_judge_results(self, limit: int | None = _DEFAULT_JUDGE_RESULTS_LIMIT) -> list[dict]:
        """Delegate to :meth:`JudgeDB.get_all_judge_results`."""
        return self._judge.get_all_judge_results(limit)

    def query_judge_results(
        self,
        offset: int = 0,
        limit: int = 50,
        sort: str = "rating_desc",
        min_rating: int | None = None,
        max_rating: int | None = None,
    ) -> dict:
        """Delegate to :meth:`JudgeDB.query_judge_results`."""
        return self._judge.query_judge_results(offset, limit, sort, min_rating, max_rating)

    def is_fresh(self, file_path: Path) -> bool:
        """Delegate to :meth:`ImageDB.is_fresh`."""
        return self._images.is_fresh(file_path)

    def get_cached_result(self, file_path: Path) -> ImageResult | None:
        """Delegate to :meth:`ImageDB.get_cached_result`."""
        return self._images.get_cached_result(file_path)

    def is_complete_cached(self, file_path: Path) -> bool:
        """Delegate to :meth:`ImageDB.is_complete_cached`."""
        return self._images.is_complete_cached(file_path)

    def has_usable_model_result(self, file_path: Path) -> bool:
        """Delegate to :meth:`ImageDB.has_usable_model_result`."""
        return self._images.has_usable_model_result(file_path)

    def update_missing_fields(self, file_path: Path, result: ImageResult) -> None:
        """Delegate to :meth:`ImageDB.update_missing_fields`."""
        self._images.update_missing_fields(file_path, result)

    # --- duplicate groups (delegated to DedupDB) ---

    @_locked_iter
    def iter_paths_missing_phash(self, include_hashed: bool = False) -> "Iterator[str]":
        """Delegate to :meth:`DedupDB.iter_paths_missing_phash`."""
        return self._dedup.iter_paths_missing_phash(include_hashed)

    def set_phash(
        self,
        file_path: str,
        phash: str | None,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        """Delegate to :meth:`DedupDB.set_phash`."""
        self._dedup.set_phash(file_path, phash, width, height)

    def all_phashes(self) -> list[tuple[str, str]]:
        """Delegate to :meth:`DedupDB.all_phashes`."""
        return self._dedup.all_phashes()

    def replace_unresolved_dedup_groups(
        self,
        groups: "Sequence[tuple[str, Sequence[str]]]",
        threshold: int,
    ) -> int:
        """Delegate to :meth:`DedupDB.replace_unresolved_groups`."""
        return self._dedup.replace_unresolved_groups(groups, threshold)

    def list_dedup_groups(self, include_resolved: bool = False) -> list[dict]:
        """Delegate to :meth:`DedupDB.list_groups`."""
        return self._dedup.list_groups(include_resolved)

    def get_dedup_group(self, group_id: int) -> dict | None:
        """Delegate to :meth:`DedupDB.get_group`."""
        return self._dedup.get_group(group_id)

    def record_dedup_action(
        self,
        group_id: int,
        file_path: str,
        action: str,
        moved_to: str | None = None,
    ) -> None:
        """Delegate to :meth:`DedupDB.record_action`."""
        self._dedup.record_action(group_id, file_path, action, moved_to)

    def clear_dedup_action(self, group_id: int, file_path: str) -> None:
        """Delegate to :meth:`DedupDB.clear_action`."""
        self._dedup.clear_action(group_id, file_path)

    def set_dedup_keep_path(self, group_id: int, keep_path: str | None) -> None:
        """Delegate to :meth:`DedupDB.set_keep_path`."""
        self._dedup.set_keep_path(group_id, keep_path)

    def mark_dedup_resolved(self, group_id: int, keep_path: str) -> None:
        """Delegate to :meth:`DedupDB.mark_resolved`."""
        self._dedup.mark_resolved(group_id, keep_path)

    def undo_dedup_group(self, group_id: int) -> int:
        """Delegate to :meth:`DedupDB.undo_group`."""
        return self._dedup.undo_group(group_id)

    def get_dedup_totals(self) -> dict[str, int]:
        """Delegate to :meth:`DedupDB.totals`."""
        return self._dedup.totals()

    def __enter__(self) -> "ProgressDB":
        """Enter the context manager, returning this instance."""
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        """Exit the context manager, closing the connection via :meth:`close`."""
        self.close()

    def close(self) -> None:
        """Close the underlying SQLite connection.

        The instance must not be used afterwards.
        """
        self._conn.close()


#: Highest schema version this code knows how to read and write.
SCHEMA_VERSION: int = max(ver for ver, _ in ProgressDB._MIGRATIONS)
