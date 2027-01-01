"""Tag a small and a larger library under fixed limits, and fill the disk.

The container has the CPU and memory limit, ``/state`` and ``/small`` are the
disks of a fixed size, and the photos are on a Docker volume.
"""

from __future__ import annotations

import os
import shutil
import statistics
import subprocess  # nosec B404 — installs and starts the package in a disposable container
import sys
import threading
import time
from pathlib import Path

from reliability_common import (
    Model,
    Report,
    child_env,
    db_state,
    main_guard,
    make_photos,
    run,
    tree_bytes,
)

LIBRARIES = Path("/libraries")
STATE = Path("/state")
SMALL = Path("/small")
VENV = Path("/tmp/venv")  # nosec B108 — inside a container that is removed afterwards
CLI = str(VENV / "bin" / "pyimgtag")
PHOTO = (1600, 1200)


def host_load() -> list[float]:
    """The load of the computer, as the script outside writes it."""
    try:
        return [float(x) for x in Path("/results/host_load").read_text("utf-8").split()]
    except (OSError, ValueError):
        return []


def tree_rss(pid: int) -> int:
    """Resident memory of a process and its children, in bytes."""
    parents: dict[int, int] = {}
    rss: dict[int, int] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            fields = Path(f"/proc/{entry}/status").read_text("utf-8")
        except OSError:
            continue
        values = dict(line.split(":", 1) for line in fields.splitlines() if ":" in line)
        parents[int(entry)] = int(values["PPid"])
        rss[int(entry)] = int(values.get("VmRSS", "0 kB").split()[0]) * 1024
    family = {pid}
    for _ in range(3):
        family |= {child for child, parent in parents.items() if parent in family}
    return sum(rss.get(member, 0) for member in family)


class Sampler(threading.Thread):
    """Peak memory and disk use while a process runs."""

    def __init__(self, pid: int, folder: Path) -> None:
        super().__init__(daemon=True)
        self.pid, self.folder = pid, folder
        self.rss = self.cgroup = self.disk = 0
        self.done = threading.Event()

    def run(self) -> None:
        while not self.done.wait(0.1):
            self.rss = max(self.rss, tree_rss(self.pid))
            try:
                used = int(Path("/sys/fs/cgroup/memory.current").read_text("utf-8"))
            except OSError:
                used = 0
            self.cgroup = max(self.cgroup, used)
            self.disk = max(self.disk, tree_bytes(self.folder))


def tag(folder: Path, state: Path, model: Model, photos: int) -> dict:
    """One ``run`` over *folder* with its database below *state*; measure it."""
    db = state / "progress.db"
    calls = len(model.calls)
    command = [
        CLI,
        "run",
        "--input-dir",
        str(folder),
        "--ollama-url",
        model.url,
        "--no-web",
        "--jsonl-stdout",
    ]
    load = host_load()
    errors = state / "stderr.log"
    started = time.monotonic()
    with open(errors, "w", encoding="utf-8") as err:
        process = subprocess.Popen(  # nosec B603 — the installed entry point
            command,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            env=child_env(state, db),
        )
        sampler = Sampler(process.pid, state)
        sampler.start()
        # One line on stdout for each finished photo.
        arrivals = ((line, time.monotonic()) for line in process.stdout)  # type: ignore[union-attr]
        finished = [moment for line, moment in arrivals if line.strip()]
        _pid, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    wall = time.monotonic() - started
    sampler.done.set()
    sampler.join()
    gaps = sorted(b - a for a, b in zip(finished, finished[1:]))
    found = db_state(db)
    return {
        "exit": process.returncode,
        "photos": len(finished),
        "wall_seconds": round(wall, 2),
        "first_photo_seconds": round(finished[0] - started, 2) if finished else None,
        "photos_per_second": round(len(finished) / wall, 2),
        "p50_ms": round(1000 * statistics.median(gaps), 1) if gaps else None,
        "p95_ms": round(1000 * gaps[int(0.95 * (len(gaps) - 1))], 1) if gaps else None,
        "max_ms": round(1000 * gaps[-1], 1) if gaps else None,
        "process_peak_rss_mib": round(usage.ru_maxrss / 1024, 1),
        "tree_peak_rss_mib": round(sampler.rss / 2**20, 1),
        "container_peak_mib": round(sampler.cgroup / 2**20, 1),
        "disk_peak_bytes": sampler.disk,
        "disk_after_bytes": tree_bytes(state),
        "database_bytes": db.stat().st_size,
        "integrity": found["integrity"],
        "rows": found["rows"]["processed_images"],
        "model_calls": len(model.calls) - calls,
        "load_before": load,
        "load_after": host_load(),
        "complete": process.returncode == 0
        and len(finished) == photos
        and found["integrity"] == "ok"
        and found["rows"]["processed_images"] == photos
        and len(model.calls) - calls == photos,
    }


def measure(name: str, photos: int, repeats: int, model: Model, report: Report) -> None:
    folder = LIBRARIES / name
    make_photos(folder, photos, PHOTO)
    report.note(f"{name}: library", {"photos": photos, "bytes": tree_bytes(folder)})
    runs = []
    for repeat in range(1, repeats + 1):
        state = STATE / f"{name}-{repeat}"
        state.mkdir()
        result = tag(folder, state, model, photos)
        calls = len(model.calls)
        started = time.monotonic()
        again = run(
            [CLI, "run", "--input-dir", str(folder), "--ollama-url", model.url, "--no-web"],
            state,
            state / "progress.db",
        )
        result["unchanged_rerun_seconds"] = round(time.monotonic() - started, 2)
        result["unchanged_rerun_model_calls"] = len(model.calls) - calls
        runs.append(result)
        report.check(
            f"{name} run {repeat}: every photo tagged once, database sound",
            result["complete"],
            result,
        )
        report.check(
            f"{name} run {repeat}: the rerun asks the model about none",
            again.returncode == 0 and len(model.calls) == calls,
            again.stderr[-800:],
        )
        shutil.rmtree(state)
    report.note(f"{name}: runs", runs)


def full_disk(jobs: int, photos: int, model: Model, report: Report) -> None:
    """Fill the disk under the database while a run writes to it."""
    folder = LIBRARIES / "small"
    state = SMALL / f"jobs-{jobs}"
    state.mkdir()
    db = state / "progress.db"
    run([CLI, "status"], state, db)
    ballast = SMALL / "ballast"
    spare = shutil.disk_usage(SMALL).free - 1024 * 1024
    with open(ballast, "wb") as out:
        while spare > 0:
            out.write(b"\0" * min(spare, 2**20))
            spare -= 2**20
    calls = len(model.calls)
    command = [
        CLI,
        "run",
        "--input-dir",
        str(folder),
        "--ollama-url",
        model.url,
        "--no-web",
        "-j",
        str(jobs),
    ]
    done = run(command, state, db)
    stored = db_state(db)
    rows = stored["rows"]["processed_images"]
    first = len(model.calls) - calls
    message = [line for line in done.stderr.splitlines() if line.startswith("Error")]
    name = f"full disk, -j {jobs}"
    report.check(
        f"{name}: the run stops with a message and no traceback",
        done.returncode == 1 and bool(message) and "Traceback" not in done.stderr,
        {"exit": done.returncode, "stderr": done.stderr[-1500:]},
    )
    report.check(
        f"{name}: the database is sound and holds part of the library",
        stored["integrity"] == "ok" and 0 < rows < photos,
        stored,
    )
    ballast.unlink()
    done = run(command, state, db)
    after = db_state(db)
    second = len(model.calls) - calls - first
    report.check(
        f"{name}: with room again the same command finishes",
        done.returncode == 0
        and after["integrity"] == "ok"
        and after["rows"]["processed_images"] == photos,
        {"exit": done.returncode, "stderr": done.stderr[-800:], **after},
    )
    report.check(
        f"{name}: no stored photo goes to the model again",
        second == photos - rows,
        {"stored before": rows, "calls of the second run": second},
    )
    report.note(
        name,
        {
            "message": message[:1],
            "stored_before": rows,
            "calls_of_first_run": first,
            "calls_of_second_run": second,
        },
    )
    shutil.rmtree(state)


def main() -> int:
    main_guard()
    repeats, large = int(sys.argv[1]), int(sys.argv[2])
    report = Report(Path("/results/limits.json"))
    report.note(
        "limits",
        {
            "cpu": Path("/sys/fs/cgroup/cpu.max").read_text("utf-8").strip(),
            "memory": Path("/sys/fs/cgroup/memory.max").read_text("utf-8").strip(),
            "state_disk_bytes": shutil.disk_usage(STATE).total,
            "photo_pixels": PHOTO,
        },
    )
    model = Model()
    report.note("model", "a stand-in that answers at once: the numbers are pyimgtag's own")
    wheel = next(Path("/dist").glob("*.whl"))
    report.note("version", wheel.name.split("-")[1])
    run([sys.executable, "-m", "venv", str(VENV)], STATE)
    done = run(
        [
            str(VENV / "bin" / "python"),
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            "/wheelhouse",
            str(wheel),
        ],
        VENV.parent,
    )
    report.check("installs without network", done.returncode == 0, done.stderr[-1500:])
    measure("small", 200, repeats, model, report)
    measure("large", large, repeats, model, report)
    for jobs in (1, 4):
        full_disk(jobs, 200, model, report)
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
