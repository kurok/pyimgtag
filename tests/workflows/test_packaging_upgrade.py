"""An upgrade of the database that stops dead part way, and the way back.

A child process opens a database of an older schema, as every command does
after an upgrade of pyimgtag. At a chosen moment of the migration it ends
without closing anything, as a killed process does. The old data has to survive
that, the next start has to finish the upgrade, and the backup written before it
has to be the old database. ``scripts/workflows/reliability.py upgrade`` kills
the installed package from outside.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess  # nosec B404 — the tests run this interpreter on a fixed script
import sys
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from pyimgtag.db import progress_db
from pyimgtag.db.progress_db import (
    NO_MIGRATION_BACKUP_ENV,
    SCHEMA_VERSION,
    DatabaseBusyError,
    MigrationBackupError,
    ProgressDB,
    SchemaTooNewError,
)
from pyimgtag.main import main
from tests.e2e_support import child_env, run_cli

#: The schema of pyimgtag 0.29, which has seven versions to go.
OLD = 12
ROWS = 40
NAMES = "Schweiz/Suisse/Svizzera/Svizra"

#: Where the child ends: "backup" is before the finished copy gets its name,
#: anything else is part of the SQL statement that is about to run.
MOMENTS = {
    "during-the-backup": "backup",
    "before-the-first-change": "ALTER TABLE processed_images ADD COLUMN phash",
    "between-two-data-rewrites": "UPDATE processed_images SET nearest_region",
    "before-the-last-version": "ALTER TABLE processed_images ADD COLUMN nearest_country_code",
    "before-the-upgrade-is-stored": f"PRAGMA user_version = {SCHEMA_VERSION}",
}

_CHILD = """
import os, sqlite3, sys

database, moment, died = sys.argv[1:]

def die():
    # No clean-up of any kind. A kill from outside would miss the process on
    # Windows, where the python of a virtual environment starts another one.
    os._exit(int(died))

from pyimgtag.db import progress_db

if moment == "backup":
    progress_db.os.replace = lambda *_args: die()
else:
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(lambda sql: moment in sql and die())
        return connection

    sqlite3.connect = traced
progress_db.ProgressDB(database).close()
"""
#: The exit code of a child that reached its moment.
_DIED = 7


def _old_database(path: Path) -> None:
    """Write a database as the older version left it: its schema and multilingual places."""
    older = tuple(step for step in ProgressDB._MIGRATIONS if step[0] <= OLD)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ProgressDB, "_MIGRATIONS", older)
        ProgressDB(path).close()
    with closing(sqlite3.connect(path)) as conn:
        conn.executemany(
            "INSERT INTO processed_images (file_path, tags, status, nearest_city,"
            " nearest_region, nearest_country) VALUES (?, '[\"a\"]', 'ok', ?, ?, ?)",
            [(f"/photos/{n:03}.jpg", "Biel/Bienne", NAMES, NAMES) for n in range(ROWS)],
        )
        conn.commit()


def _read(path: Path) -> tuple[int, str, list[tuple]]:
    """Return the schema version, the integrity verdict and the rows."""
    with closing(sqlite3.connect(path)) as conn:
        return (
            conn.execute("PRAGMA user_version").fetchone()[0],
            conn.execute("PRAGMA integrity_check").fetchone()[0],
            conn.execute(
                "SELECT file_path, tags, status, nearest_city, nearest_region, nearest_country"
                " FROM processed_images ORDER BY file_path"
            ).fetchall(),
        )


def _die_at(database: Path, moment: str) -> None:
    result = subprocess.run(  # nosec B603 — this interpreter and a fixed script
        [sys.executable, "-c", _CHILD, str(database), moment, str(_DIED)],
        capture_output=True,
        text=True,
        env=child_env(database.parent),
        timeout=60,
        check=False,
    )
    assert result.returncode == _DIED, f"did not reach {moment!r}: {result.stderr}"


@pytest.mark.parametrize("moment", MOMENTS.values(), ids=MOMENTS.keys())
def test_a_stopped_upgrade_keeps_the_old_data_and_its_backup(tmp_path, monkeypatch, moment):
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _old_database(database)
    old = _read(database)
    assert old[:2] == (OLD, "ok") and len(old[2]) == ROWS

    _die_at(database, moment)

    assert _read(database) == old

    result = run_cli("status", "--db", str(database), home=tmp_path)

    assert result.returncode == 0, result.stderr
    version, integrity, rows = _read(database)
    assert (version, integrity, len(rows)) == (SCHEMA_VERSION, "ok", ROWS)
    assert {row[5] for row in rows} == {"Schweiz"}
    backup = tmp_path / f"progress.db.bak-v{OLD}"
    assert sorted(path.name for path in tmp_path.glob("progress.db.bak-v*")) == [backup.name]
    assert _read(backup) == old

    # The way back, as the README gives it.
    for name in ("progress.db-wal", "progress.db-shm"):
        (tmp_path / name).unlink(missing_ok=True)
    shutil.copyfile(backup, database)
    assert _read(database) == old


def test_a_backup_that_runs_out_of_disk_leaves_no_file(tmp_path, monkeypatch):
    """On a full disk SQLite keeps the journal of the copy. Stood in for here:
    ``reliability.py upgrade`` fills a real disk.
    """
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _old_database(database)
    old = _read(database)
    connect = sqlite3.connect

    def full(path, *args, **kwargs):
        if ".bak-tmp-" in str(path):
            Path(f"{path}-journal").write_bytes(b"journal")
            raise sqlite3.OperationalError("database or disk is full")
        return connect(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", full)
        with pytest.raises(MigrationBackupError, match="disk is full"):
            ProgressDB(database)

    assert [path.name for path in tmp_path.iterdir() if ".bak" in path.name] == []
    assert _read(database) == old
    _write_lock(database).close()  # the failed upgrade holds nothing


def _database_of(path: Path, version: int) -> None:
    """Write a database of schema *version*; 0 is from before versions were stored."""
    if version == OLD:
        _old_database(path)
        return
    names = ("nearest_city", "nearest_region", "nearest_country") if version else ()
    with pytest.MonkeyPatch.context() as patch:
        if version:
            older = tuple(step for step in ProgressDB._MIGRATIONS if step[0] <= version)
            patch.setattr(ProgressDB, "_MIGRATIONS", older)
            ProgressDB(path).close()
    with closing(sqlite3.connect(path)) as conn:
        if not version:
            conn.execute(
                "CREATE TABLE processed_images (file_path TEXT PRIMARY KEY, file_size INTEGER,"
                " file_mtime REAL, tags TEXT, scene_summary TEXT, processed_at TEXT,"
                " status TEXT, error_message TEXT)"
            )
        columns = ", ".join(("file_path", "status", *names))
        marks = ", ".join("?" * (2 + len(names)))
        conn.executemany(
            f"INSERT INTO processed_images ({columns}) VALUES ({marks})",  # nosec B608
            [(f"/photos/{n:03}.jpg", "ok", *[NAMES] * len(names)) for n in range(ROWS)],
        )
        conn.commit()


def _everything(path: Path) -> list[tuple]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT * FROM processed_images ORDER BY file_path").fetchall()


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def _write_lock(path: Path) -> sqlite3.Connection:
    """Take the write lock, as another process in the middle of an upgrade holds it."""
    conn = sqlite3.connect(path, timeout=0, isolation_level=None, check_same_thread=False)
    conn.execute("BEGIN IMMEDIATE")
    return conn


def _on_the_first_look_at_the_steps(
    patch: pytest.MonkeyPatch, action: Callable[[], None]
) -> list[bool]:
    """Run *action* when the upgrade has read the version and turns to its steps."""
    waiting = [True]

    class Steps(tuple):
        def __iter__(self):
            if waiting:
                waiting.pop()
                action()
            return super().__iter__()

    patch.setattr(ProgressDB, "_MIGRATIONS", Steps(ProgressDB._MIGRATIONS))
    return waiting


def _after_the_second_version_read(
    patch: pytest.MonkeyPatch, action: Callable[[], None]
) -> list[bool]:
    """Run *action* just after the opener's second look at the schema version."""
    waiting = [True]
    connect = sqlite3.connect

    class Paused(sqlite3.Connection):
        reads = 0

        def execute(self, sql, *args):
            cursor = super().execute(sql, *args)
            if sql == "PRAGMA user_version":
                self.reads += 1
                if self.reads == 2 and waiting:
                    row = cursor.fetchone()
                    cursor.close()
                    waiting.pop()
                    action()
                    return SimpleNamespace(fetchone=lambda: row)
            return cursor

    def first_is_paused(*args, **kwargs):
        patch.setattr(sqlite3, "connect", connect)
        return connect(*args, factory=Paused, **kwargs)

    patch.setattr(sqlite3, "connect", first_is_paused)
    return waiting


@pytest.mark.parametrize("pause", [_on_the_first_look_at_the_steps, _after_the_second_version_read])
@pytest.mark.parametrize("start", [0, OLD, SCHEMA_VERSION - 2])
def test_two_processes_upgrading_together_keep_the_old_data_in_the_backup(
    tmp_path, monkeypatch, start, pause
):
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _database_of(database, start)
    old = _everything(database)

    with monkeypatch.context() as patch:
        waiting = pause(patch, lambda: ProgressDB(database).close())
        ProgressDB(database).close()

    assert not waiting, "the other process never ran"
    assert _version(database) == SCHEMA_VERSION
    assert len(_everything(database)) == ROWS
    backup = tmp_path / f"progress.db.bak-v{max(start, 1)}"
    assert sorted(path.name for path in tmp_path.glob("progress.db.bak-v*")) == [backup.name]
    assert _version(backup) in (start, max(start, 1))
    assert _everything(backup) == old


def test_an_upgrade_that_waited_for_a_newer_pyimgtag_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _old_database(database)

    def newer_upgrade() -> None:
        with closing(sqlite3.connect(database)) as conn:
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")

    with monkeypatch.context() as patch:
        _on_the_first_look_at_the_steps(patch, newer_upgrade)
        with pytest.raises(SchemaTooNewError):
            ProgressDB(database)

    assert _version(database) == SCHEMA_VERSION + 1
    assert list(tmp_path.glob("progress.db.bak-*")) == []
    _write_lock(database).close()


def test_opening_a_current_database_needs_no_write_lock(tmp_path, monkeypatch):
    database = tmp_path / "progress.db"
    ProgressDB(database).close()
    monkeypatch.setattr(progress_db, "_OPEN_BUSY_TIMEOUT_MS", 50, raising=False)
    monkeypatch.setattr(progress_db, "_BUSY_TIMEOUT_MS", 50)

    with closing(_write_lock(database)):
        with ProgressDB(database) as db:
            assert db.get_stats()["total"] == 0


def test_a_database_without_wal_is_backed_up_and_upgraded(tmp_path, monkeypatch):
    """Where SQLite cannot set WAL, the journal mode stays and the copy is still read."""
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _old_database(database)
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    old = _read(database)
    connect = sqlite3.connect

    class NoWal(sqlite3.Connection):
        def execute(self, sql, *args):
            return super().execute(sql.replace("journal_mode=WAL", "journal_mode=DELETE"), *args)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=NoWal, **kw))
        ProgressDB(database).close()

    assert _version(database) == SCHEMA_VERSION
    assert _read(tmp_path / f"progress.db.bak-v{OLD}") == old
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_an_upgrade_waits_longer_for_the_lock_than_a_write_does(tmp_path, monkeypatch):
    database = tmp_path / "progress.db"
    _old_database(database)
    monkeypatch.setattr(progress_db, "_BUSY_TIMEOUT_MS", 50)
    other = _write_lock(database)
    release = threading.Timer(0.5, other.close)
    release.start()
    try:
        with ProgressDB(database) as db:
            assert db._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 50
    finally:
        release.join()
    assert _version(database) == SCHEMA_VERSION


def test_a_database_held_too_long_is_reported_without_a_traceback(tmp_path, monkeypatch, capsys):
    database = tmp_path / "progress.db"
    _old_database(database)
    monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(progress_db, "_OPEN_BUSY_TIMEOUT_MS", 50, raising=False)
    monkeypatch.setattr(progress_db, "_BUSY_TIMEOUT_MS", 50)

    with closing(_write_lock(database)):
        assert main(["status", "--db", str(database)]) == 1

    error = capsys.readouterr().err
    assert "has it locked" in error and "run the command again" in error
    assert _version(database) == OLD


def test_the_switch_to_wal_waits_for_the_other_process(tmp_path):
    """SQLite gives up on this switch at once, without waiting as it does elsewhere."""
    database = tmp_path / "progress.db"
    _database_of(database, 0)
    release = threading.Timer(0.5, _write_lock(database).close)
    release.start()
    try:
        ProgressDB(database).close()
    finally:
        release.join()
    assert _version(database) == SCHEMA_VERSION


def test_a_switch_to_wal_that_never_gets_through_is_reported(tmp_path, monkeypatch):
    database = tmp_path / "progress.db"
    _database_of(database, 0)
    monkeypatch.setattr(progress_db, "_OPEN_BUSY_TIMEOUT_MS", 100)

    with closing(_write_lock(database)):
        with pytest.raises(DatabaseBusyError, match="has it locked"):
            ProgressDB(database)

    assert _version(database) == 0


def _older_backup(folder: Path) -> Path:
    backup = folder / f"progress.db.bak-v{OLD}"
    backup.write_bytes(b"the copy of the library that was here before")
    return backup


def _backups(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.glob("progress.db.bak-v*"))


@pytest.mark.parametrize("pause", [_on_the_first_look_at_the_steps, _after_the_second_version_read])
def test_two_processes_creating_a_database_keep_an_older_backup(tmp_path, monkeypatch, pause):
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    older = _older_backup(tmp_path)

    with monkeypatch.context() as patch:
        waiting = pause(patch, lambda: ProgressDB(database).close())
        ProgressDB(database).close()

    assert not waiting, "the other process never ran"
    assert _version(database) == SCHEMA_VERSION
    assert _backups(tmp_path) == [older.name]


def test_the_start_after_a_stopped_creation_keeps_an_older_backup(tmp_path, monkeypatch):
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    older = _older_backup(tmp_path)

    _die_at(database, "BEGIN IMMEDIATE")
    ProgressDB(database).close()

    assert _version(database) == SCHEMA_VERSION
    assert _backups(tmp_path) == [older.name]


@pytest.mark.parametrize("version", [0, 1])
def test_a_table_without_rows_is_not_backed_up(tmp_path, monkeypatch, version):
    """As an older pyimgtag left a database that it stopped creating."""
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _database_of(database, 0)
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("DELETE FROM processed_images")
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    older = _older_backup(tmp_path)

    ProgressDB(database).close()

    assert _version(database) == SCHEMA_VERSION
    assert _backups(tmp_path) == [older.name]


def test_rows_outside_the_image_table_are_backed_up(tmp_path, monkeypatch):
    monkeypatch.delenv(NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    _old_database(database)
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("DELETE FROM processed_images")
        conn.execute("INSERT INTO persons (label) VALUES ('Ana')")
        conn.commit()

    ProgressDB(database).close()

    with closing(sqlite3.connect(tmp_path / f"progress.db.bak-v{OLD}")) as conn:
        assert conn.execute("SELECT label FROM persons").fetchall() == [("Ana",)]


def test_an_upgrade_without_wal_waits_for_a_reader(tmp_path, monkeypatch):
    """Without WAL the upgrade can only be stored when nobody is reading."""
    database = tmp_path / "progress.db"
    _old_database(database)
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
    reader = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM processed_images").fetchall()
    release = threading.Timer(0.5, reader.close)
    connect = sqlite3.connect

    class NoWal(sqlite3.Connection):
        def execute(self, sql, *args):
            return super().execute(sql.replace("journal_mode=WAL", "journal_mode=DELETE"), *args)

    release.start()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=NoWal, **kw))
            ProgressDB(database).close()
    finally:
        release.join()

    assert _version(database) == SCHEMA_VERSION


def test_a_damaged_table_does_not_stop_the_upgrade(tmp_path, monkeypatch):
    """What cannot be read may hold rows: it is backed up, not refused."""
    monkeypatch.delenv(progress_db.NO_MIGRATION_BACKUP_ENV, raising=False)
    database = tmp_path / "progress.db"
    ProgressDB(database).close()
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'persons'").fetchone()
    with database.open("r+b") as file:
        file.seek((page[0] - 1) * page_size)
        file.write(b"\xff" * page_size)

    ProgressDB(database).close()

    assert _version(database) == SCHEMA_VERSION
    assert _backups(tmp_path) == [f"progress.db.bak-v{SCHEMA_VERSION - 1}"]
