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
from contextlib import closing
from pathlib import Path

import pytest

from pyimgtag.db.progress_db import (
    NO_MIGRATION_BACKUP_ENV,
    SCHEMA_VERSION,
    MigrationBackupError,
    ProgressDB,
)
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
