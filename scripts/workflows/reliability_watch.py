"""Follow ``watch`` over many cycles while its folder changes, with one restart."""

from __future__ import annotations

import os
import queue
import re
import statistics
import subprocess  # nosec B404 — installs and starts the package in a disposable container
import sys
import threading
from pathlib import Path

from reliability_common import (
    Model,
    Report,
    child_env,
    db_state,
    main_guard,
    make_photos,
    run,
)

STATE = Path("/state")
PHOTOS = STATE / "photos"
DB = STATE / "progress.db"
VENV = Path("/tmp/venv")  # nosec B108 — inside a container that is removed afterwards
CLI = str(VENV / "bin" / "pyimgtag")
SIZE = (800, 600)
#: Cycles between two changes of the folder.
CHURN = 20
_CYCLE = re.compile(
    r"cycle (\d+): checked ([\d,]+) · pending (\d+) · new (\d+) · tagged (\d+) · errors (\d+)"
)


class Folder:
    """The watched photos, and how many pictures it has ever held."""

    def __init__(self, count: int) -> None:
        self.made = 0
        self.changes = {"added": 0, "changed": 0, "removed": 0}
        self.add(count)
        self.changes["added"] = 0

    def add(self, count: int) -> None:
        make_photos(PHOTOS, count, SIZE, start=self.made)
        self.made += count
        self.changes["added"] += count

    def churn(self) -> None:
        """Two new photos, one with new content, one gone."""
        files = sorted(PHOTOS.iterdir())
        # New content under an old name: a picture written elsewhere, moved over.
        staging = STATE / "staging"
        make_photos(staging, 1, SIZE, start=self.made)
        os.replace(staging / f"photo-{self.made:05}.jpg", files[len(files) // 2])
        self.made += 1
        self.changes["changed"] += 1
        files[0].unlink()
        self.changes["removed"] += 1
        self.add(2)


class Watch:
    def __init__(self, model: Model) -> None:
        self.process = subprocess.Popen(  # nosec B603 — the installed entry point
            [
                CLI,
                "watch",
                "--input-dir",
                str(PHOTOS),
                "--interval",
                "0.3",
                "--no-web",
                "--ollama-url",
                model.url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            env=child_env(STATE, DB),
        )
        self.log: list[str] = []
        self.lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.rss: list[int] = []
        self.descriptors: list[int] = []
        self.errors = 0
        self.tagged = 0

    def _read(self) -> None:
        for line in self.process.stderr:  # type: ignore[union-attr]
            self.lines.put(line)
        self.lines.put("")

    def cycle(self) -> None:
        """Wait for the next cycle to end and note what the process uses."""
        while True:
            line = self.lines.get(timeout=120)
            if not line:
                raise RuntimeError("watch ended:\n" + "".join(self.log[-30:]))
            self.log.append(line)
            found = _CYCLE.search(line)
            if found:
                break
        self.tagged += int(found.group(5))
        self.errors += int(found.group(6))
        status = Path(f"/proc/{self.process.pid}/status").read_text("utf-8")
        self.rss.append(int(re.search(r"VmRSS:\s+(\d+)", status).group(1)))  # type: ignore[union-attr]
        self.descriptors.append(len(os.listdir(f"/proc/{self.process.pid}/fd")))

    def settle(self) -> None:
        """Wait until two cycles in a row find nothing to do."""
        quiet = 0
        for _ in range(100):
            self.cycle()
            last = _CYCLE.search(self.log[-1])
            quiet = quiet + 1 if last and last.group(3) == last.group(4) == "0" else 0
            if quiet == 2:
                return
        raise RuntimeError("watch never came to rest")

    def stop(self) -> int:
        if self.process.poll() is None:
            assert self.process.pid > 1
            self.process.terminate()
        return self.process.wait(120)


def memory(watch: Watch) -> dict:
    """Resident memory of the first and the last fifth of the cycles, after a warm-up."""
    samples = watch.rss[20:]
    fifth = max(1, len(samples) // 5)
    return {
        "cycles": len(watch.rss),
        "early_median_kib": int(statistics.median(samples[:fifth])),
        "late_median_kib": int(statistics.median(samples[-fifth:])),
        "peak_kib": max(watch.rss),
        "descriptors_early": watch.descriptors[20],
        "descriptors_late": watch.descriptors[-1],
        "tagged": watch.tagged,
        "errors": watch.errors,
    }


def follow(watch: Watch, folder: Folder, cycles: int) -> None:
    for number in range(cycles):
        watch.cycle()
        # The last changes are left time to be tagged.
        if number % CHURN == CHURN - 1 and number + CHURN < cycles:
            folder.churn()
    watch.settle()


def main() -> int:
    main_guard()
    cycles = int(sys.argv[1])
    report = Report(Path("/results/watch.json"))
    model = Model()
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

    folder = Folder(40)
    watches = []
    for number in (1, 2):
        watch = Watch(model)
        try:
            follow(watch, folder, cycles // 2)
        finally:
            code = watch.stop()
        watches.append(watch)
        report.check(
            f"watch {number}: ends cleanly when asked to",
            code == 0,
            {"exit": code, "log": watch.log[-5:]},
        )
        report.check(
            f"watch {number}: no errors and no traceback",
            watch.errors == 0 and not any("Traceback" in line for line in watch.log),
            watch.log[-20:],
        )
        if number == 1:
            calls = len(model.calls)
            folder.churn()  # while nothing watches
    found = db_state(DB)
    report.note("changes", folder.changes)
    report.note("pictures_made", folder.made)
    report.note("model_calls", len(model.calls))
    report.note("memory", {f"watch {n}": memory(w) for n, w in enumerate(watches, 1)})
    report.check(
        "every picture went to the model exactly once, across the restart",
        len(model.calls) == folder.made and model.repeated() == 0,
        {"pictures": folder.made, "calls": len(model.calls), "repeated": model.repeated()},
    )
    report.check(
        "the restarted watch tags only what changed while it was down",
        watches[1].tagged == len(model.calls) - calls,
        {"tagged": watches[1].tagged, "calls": len(model.calls) - calls},
    )
    names = 40 + folder.changes["added"]
    report.check(
        "the database is sound and keeps one row for every name",
        found["integrity"] == "ok" and found["rows"]["processed_images"] == names,
        {"names": names, **found},
    )
    for number, watch in enumerate(watches, 1):
        use = memory(watch)
        report.check(
            f"watch {number}: memory does not keep growing (under 10 MiB from early to late)",
            use["late_median_kib"] - use["early_median_kib"] < 10 * 1024,
            use,
        )
        report.check(
            f"watch {number}: no open files pile up",
            use["descriptors_late"] <= use["descriptors_early"] + 2,
            use,
        )
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
