"""Upgrade databases made by released versions, and break off the upgrade.

The old releases come from their published wheels and write their database with
their own ``run`` and ``judge``. Multilingual place names, as their geocoder
stored them, are then put into the rows by hand: without network there is
nothing to geocode with.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import subprocess  # nosec B404 — installs and starts the package in a disposable container
import sys
import time
from contextlib import closing
from pathlib import Path

from reliability_common import (
    Model,
    Report,
    child_env,
    db_state,
    kill,
    main_guard,
    make_photos,
    run,
)

HOME = Path("/tmp/work")  # nosec B108 — inside a container that is removed afterwards
SMALL = Path("/small")
WHEEL = next(Path("/dist").glob("*.whl"))
VERSION = WHEEL.name.split("-")[1]
PHOTOS = 200
#: Rows of the database that is large enough to be caught in the middle.
MANY = 100_000
PLACES = ("nearest_city", "nearest_region", "nearest_country")
NAMES = "Schweiz/Suisse/Svizzera/Svizra"
MOMENTS = {
    "during the backup": "backup",
    "before the first change": "ALTER TABLE processed_images ADD COLUMN phash",
    "between two data rewrites": "UPDATE processed_images SET nearest_region",
    "before the last version": "ALTER TABLE processed_images ADD COLUMN nearest_country_code",
    "before the upgrade is stored": "PRAGMA user_version = 19",
}
#: Stops the installed pyimgtag at one moment of the migration.
_STOP_AT = """
import sqlite3, sys, time

database, moment = sys.argv[1:]

def stop():
    print("stopped", flush=True)
    time.sleep(300)

from pyimgtag.db import progress_db

if moment == "backup":
    progress_db.os.replace = lambda *_args: stop()
else:
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(lambda sql: moment in sql and stop())
        return connection

    sqlite3.connect = traced
progress_db.ProgressDB(database).close()
print("finished", flush=True)
"""


def install(name: str, requirement: str, home: Path, report: Report, upgrade: bool = False) -> Path:
    venv = HOME / name
    if not upgrade:
        run([sys.executable, "-m", "venv", str(venv)], home)
    options = ["--upgrade"] if upgrade else []
    done = run(
        [
            str(venv / "bin" / "python"),
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            "/wheelhouse",
            *options,
            requirement,
        ],
        home,
    )
    report.check(
        f"{name}: pip install {Path(requirement).name}", done.returncode == 0, done.stderr[-1500:]
    )
    return venv


def query(db: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


def columns(db: Path) -> list[str]:
    return [row[1] for row in query(db, "PRAGMA table_info(processed_images)")]


def digest(db: Path, names: list[str]) -> str:
    """Digest of these columns of every photo row."""
    # Column names come from the database's own catalogue.
    rows = query(db, f"SELECT {', '.join(names)} FROM processed_images ORDER BY file_path")  # nosec B608
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def remove_wal(db: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{db}{suffix}").unlink(missing_ok=True)


def copy_database(source: Path, folder: Path) -> Path:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for suffix in ("", "-wal", "-shm"):
        if Path(f"{source}{suffix}").exists():
            shutil.copyfile(f"{source}{suffix}", folder / f"{source.name}{suffix}")
    return folder / source.name


def same_counts(old: dict, new: dict) -> bool:
    """Every table of the old database has as many rows as before."""
    return all(new["rows"].get(table) == count for table, count in old["rows"].items())


class Original:
    """What the database held before anything touched it."""

    def __init__(self, db: Path) -> None:
        self.db = db
        self.state = db_state(db)
        self.columns = columns(db)
        self.kept = [name for name in self.columns if name not in PLACES]
        self.all = digest(db, self.columns)
        self.unrewritten = digest(db, self.kept)

    def upgraded(self, db: Path, latest: int) -> tuple[bool, dict]:
        state = db_state(db)
        found = {
            "state": state,
            "countries": sorted(
                str(row[0])
                for row in query(db, "SELECT DISTINCT nearest_country FROM processed_images")
            ),
        }
        ok = (
            state["integrity"] == "ok"
            and state["version"] == latest
            and same_counts(self.state, state)
            and digest(db, self.kept) == self.unrewritten
            # Schema 18 rewrote the joined names; a newer database keeps what it has.
            and (NAMES in found["countries"]) == (self.state["version"] >= 18)
        )
        return ok, found

    def unchanged(self, db: Path) -> bool:
        return db_state(db) == self.state and digest(db, self.columns) == self.all


def make_old(release: str, home: Path, model: Model, report: Report) -> Path:
    venv = install(f"old-{release}", f"pyimgtag=={release}", home, report)
    cli = str(venv / "bin" / "pyimgtag")
    photos = home / "photos"
    make_photos(photos, PHOTOS, (320, 240))
    db = home / "progress.db"
    # Releases before 0.30 do not read PYIMGTAG_DB: they are given --db.
    for command in ("run", "judge"):
        options = ["--input-dir", str(photos), "--ollama-url", model.url, "--no-web"]
        done = run([cli, command, *options, "--db", str(db)], home)
        report.check(
            f"{release}: {command} writes the database", done.returncode == 0, done.stderr[-1500:]
        )
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "UPDATE processed_images SET nearest_city = 'Biel/Bienne', nearest_region = ?,"
            " nearest_country = ? WHERE rowid % 2 = 0",
            (NAMES, NAMES),
        )
        conn.commit()
    return db


def upgrade(release: str, model: Model, report: Report, latest: int) -> Path:
    """Upgrade one release's database and go back; return the old database."""
    home = HOME / f"home-{release}"
    home.mkdir(parents=True)
    db = make_old(release, home, model, report)
    original = Original(db)
    report.note(f"{release}: database", original.state)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    copy = copy_database(db, home / "copy")

    keep = install(f"keep-{release}", f"pyimgtag=={release}", home, report)
    venv = install(f"old-{release}", str(WHEEL), home, report, upgrade=True)
    cli = str(venv / "bin" / "pyimgtag")
    done = run([cli, "--version"], home)
    report.check(
        f"{release}: upgraded in place to {VERSION}",
        done.stdout.strip() == f"pyimgtag {VERSION}",
        done.stdout,
    )
    done = run([cli, "status"], home, copy)
    report.check(f"{release}: status opens the copy", done.returncode == 0, done.stderr[-1500:])
    ok, found = original.upgraded(copy, latest)
    report.check(f"{release}: the copy is upgraded, every row count equal", ok, found)
    report.check(
        f"{release}: the original file is untouched",
        hashlib.sha256(db.read_bytes()).hexdigest() == before,
    )
    backups = sorted(path.name for path in copy.parent.glob("*.bak-v*"))
    old_version = original.state["version"]
    wanted = [f"{copy.name}.bak-v{old_version}"] if old_version < latest else []
    report.check(
        f"{release}: backups are {wanted or 'none (same schema)'}", backups == wanted, backups
    )

    calls = len(model.calls)
    done = run(
        [cli, "run", "--input-dir", str(home / "photos"), "--ollama-url", model.url, "--no-web"],
        home,
        copy,
    )
    report.check(
        f"{release}: the next run asks the model about no photo again",
        done.returncode == 0 and len(model.calls) == calls,
        {"new calls": len(model.calls) - calls, "stderr": done.stderr[-800:]},
    )

    if wanted:
        backup = copy.parent / wanted[0]
        report.check(f"{release}: the backup is the old database", original.unchanged(backup))
        remove_wal(copy)
        shutil.copyfile(backup, copy)
    else:
        copy = copy_database(db, home / "back")
    done = run([str(keep / "bin" / "pyimgtag"), "status", "--db", str(copy)], home)
    report.check(
        f"{release}: {release} opens the restored database again",
        done.returncode == 0 and original.unchanged(copy),
        done.stderr[-800:],
    )
    return db


def inflate(source: Path, folder: Path) -> Path:
    db = copy_database(source, folder)
    names = columns(db)
    others = ", ".join(name for name in names if name != "file_path")
    # Column names come from the database's own catalogue.
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            f"INSERT INTO processed_images (file_path, {others}) "  # nosec B608
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n"
            f" WHERE i < {MANY // PHOTOS - 1}) "
            f"SELECT file_path || '.copy' || i, {others} FROM processed_images, n"
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return db


def recover(name: str, db: Path, original: Original, cli: str, latest: int, report: Report) -> dict:
    """Check what an interrupted upgrade left, finish it, and restore the backup."""
    home = db.parent
    backup = home / f"{db.name}.bak-v{original.state['version']}"
    # Looking at the files first: opening the database replays its log.
    left = {
        "log_bytes": Path(f"{db}-wal").stat().st_size if Path(f"{db}-wal").exists() else 0,
        "backup": backup.exists(),
        "unfinished_backups": len(list(home.glob(f"{db.name}.bak-tmp-*"))),
    }
    state = db_state(db)
    left["version"] = state["version"]
    whole = (
        original.unchanged(db)
        if state["version"] == original.state["version"]
        else original.upgraded(db, latest)[0]
    )
    report.check(f"{name}: the database is whole, old or new, never between", whole, state)
    if left["backup"]:
        report.check(f"{name}: the backup holds the old data", original.unchanged(backup))
    done = run([cli, "status"], home, db)
    ok, found = original.upgraded(db, latest)
    report.check(
        f"{name}: the next start finishes the upgrade",
        done.returncode == 0 and ok,
        {"stderr": done.stderr[-800:], **found},
    )
    report.check(
        f"{name}: one backup, still the old data",
        [p.name for p in home.glob(f"{db.name}.bak-v*")] == [backup.name]
        and original.unchanged(backup),
    )
    remove_wal(db)
    shutil.copyfile(backup, db)
    report.check(f"{name}: the restored backup is the old database", original.unchanged(db))
    return left


def interrupt(old_db: Path, report: Report, latest: int) -> None:
    home = HOME / "interrupt"
    large = inflate(old_db, home / "large")
    original = Original(large)
    report.note(
        "large_database",
        {"rows": original.state["rows"]["processed_images"], "bytes": large.stat().st_size},
    )
    venv = install("new", str(WHEEL), home, report)
    cli = str(venv / "bin" / "pyimgtag")

    trial = copy_database(large, home / "trial")
    started = time.monotonic()
    run([cli, "status"], trial.parent, trial)
    whole = time.monotonic() - started
    started = time.monotonic()
    run([cli, "status"], trial.parent, trial)
    idle = time.monotonic() - started
    report.note("upgrade_seconds", {"with_upgrade": round(whole, 2), "without": round(idle, 2)})

    outcomes = {}
    for name, moment in MOMENTS.items():
        db = copy_database(large, home / "moment")
        process = subprocess.Popen(  # nosec B603 — the installed package and a fixed script
            [str(venv / "bin" / "python"), "-c", _STOP_AT, str(db), moment],
            stdout=subprocess.PIPE,
            text=True,
            env=child_env(db.parent),
        )
        try:
            said = process.stdout.readline().strip()  # type: ignore[union-attr]
        finally:
            kill(process)
        report.check(f"killed {name}: the process reached that moment", said == "stopped", said)
        outcomes[name] = recover(f"killed {name}", db, original, cli, latest, report)

    # The real command, killed after a delay, wherever that finds it.
    for step in range(1, 13):
        delay = round(idle * 0.5 + (whole - idle * 0.5) * step / 13, 2)
        db = copy_database(large, home / "delay")
        process = subprocess.Popen(  # nosec B603 — the installed entry point
            [cli, "status"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=child_env(db.parent, db),
        )
        time.sleep(delay)
        finished = process.poll() is not None
        kill(process)
        left = recover(f"kill {step} of 12", db, original, cli, latest, report)
        outcomes[f"after {delay} s"] = {**left, "had_ended": finished}
    report.note("left_behind", outcomes)
    full_disk(large, original, cli, latest, report)


def full_disk(large: Path, original: Original, cli: str, latest: int, report: Report) -> None:
    """Upgrade on a disk with too little room, then with enough."""
    size = large.stat().st_size
    outcomes = {}
    for factor in (0.5, 1.02, 1.1, 1.3, 1.6):
        db = copy_database(large, SMALL / "db")
        ballast = SMALL / "ballast"
        spare = shutil.disk_usage(SMALL).free - int(size * factor)
        with open(ballast, "wb") as out:
            while spare > 0:
                out.write(b"\0" * min(spare, 2**20))
                spare -= 2**20
        done = run([cli, "status"], db.parent, db)
        ballast.unlink()
        name = f"disk with {factor} x the database free"
        backup = db.parent / f"{db.name}.bak-v{original.state['version']}"
        message = done.stderr.strip().splitlines()[-1:] or [""]
        outcomes[name] = {
            "exit": done.returncode,
            "message": message[0][:300],
            "backup": backup.exists(),
        }
        if done.returncode == 0:
            report.check(f"{name}: upgraded", original.upgraded(db, latest)[0])
            continue
        report.check(
            f"{name}: fails with a message and leaves the old database",
            "Traceback" not in done.stderr and "Error:" in done.stderr and original.unchanged(db),
            {"stderr": done.stderr[-1000:], "state": db_state(db)},
        )
        leftovers = sorted(p.name for p in db.parent.glob("*.bak-tmp-*"))
        report.check(
            f"{name}: no half written backup is left",
            not leftovers and (not backup.exists() or original.unchanged(backup)),
            leftovers,
        )
        done = run([cli, "status"], db.parent, db)
        report.check(
            f"{name}: upgraded once there is room",
            done.returncode == 0 and original.upgraded(db, latest)[0],
            done.stderr[-800:],
        )
    report.note("full_disk", outcomes)


def main() -> int:
    main_guard()
    HOME.mkdir(parents=True, exist_ok=True)
    report = Report(Path("/results/upgrade.json"))
    report.note("version", VERSION)
    model = Model()
    probe = install("probe", str(WHEEL), HOME, report)
    latest = int(
        run(
            [
                str(probe / "bin" / "python"),
                "-c",
                "from pyimgtag.db.progress_db import SCHEMA_VERSION as v; print(v)",
            ],
            HOME,
        ).stdout
    )
    report.note("schema_of_this_build", latest)
    old = {release: upgrade(release, model, report, latest) for release in ("0.29.2", "0.30.1")}
    interrupt(old["0.29.2"], report, latest)
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
