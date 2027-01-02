"""Measure one case, each in a process of its own."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from importlib import metadata
from pathlib import Path

from benchmarks.cases import Case

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]

#: A sample repeats a short call until it takes about this long.
MIN_SAMPLE_SECONDS = 0.02
_MAX_LOOPS = 1000


class CheckFailed(Exception):
    """A case returned something else than it must."""


def peak_rss() -> int | None:
    """The most memory this process has used so far, in bytes. None on Windows."""
    if resource is None:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def measure(case: Case, samples: int) -> dict:
    """Time *case* in this process. Times are in milliseconds for one call."""
    with tempfile.TemporaryDirectory(prefix="pyimgtag-bench-") as tmp:
        with case.build(Path(tmp)) as work:
            rss_before = peak_rss()
            start = time.perf_counter()
            out = work.call()
            first = time.perf_counter() - start
            rss = peak_rss()  # now: the checks below need memory too
            data = work.result(out)
            if not work.expect(data):
                raise CheckFailed(f"{case.id}: the result is not the expected one")
            digest = _digest(data)

            start = time.perf_counter()
            work.call()
            once = time.perf_counter() - start
            loops = min(_MAX_LOOPS, max(1, round(MIN_SAMPLE_SECONDS / max(once, 1e-7))))
            warm = []
            for _ in range(samples):
                start = time.perf_counter()
                for _ in range(loops):
                    out = work.call()
                warm.append((time.perf_counter() - start) * 1000 / loops)
            if _digest(work.result(out)) != digest:
                raise CheckFailed(f"{case.id}: the last call gave another result than the first")
    return {
        "id": case.id,
        "suite": case.suite,
        "backend": case.backend,
        "parity": case.parity,
        "counts": work.counts,
        "first_ms": round(first * 1000, 4),
        "median_ms": round(statistics.median(warm), 4),
        "min_ms": round(min(warm), 4),
        "max_ms": round(max(warm), 4),
        "samples_ms": [round(t, 4) for t in warm],
        "loops": loops,
        "rss_before_bytes": rss_before,
        "peak_rss_bytes": rss,
        "result": digest,
    }


def measure_in_process(case: Case, samples: int, extra_args: list[str]) -> dict:
    """Time *case* in a new Python process with an empty home folder."""
    with tempfile.TemporaryDirectory(prefix="pyimgtag-bench-home-") as home:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYIMGTAG_")}
        env.update(HOME=home, USERPROFILE=home)
        command = [sys.executable, "-m", "benchmarks", *extra_args]
        command += ["--samples", str(samples), "--worker", case.id]
        root = str(Path(__file__).resolve().parents[1])
        done = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
    if done.returncode:
        raise CheckFailed(f"{case.id} failed:\n{done.stderr.strip()}")
    return json.loads(done.stdout.splitlines()[-1])


def parity_problems(results: list[dict]) -> list[str]:
    """Cases whose backends do not agree."""
    by_key: dict[str, dict[str, str]] = {}
    for row in results:
        by_key.setdefault(row["parity"], {})[row["backend"]] = row["result"]
    return [
        f"{key}: {', '.join(f'{backend} gives {value}' for backend, value in found.items())}"
        for key, found in by_key.items()
        if len(set(found.values())) > 1
    ]


def _output_of(*command: str, cwd: Path | None = None) -> str | None:
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _processor() -> str:
    if sys.platform == "darwin":
        name = _output_of("sysctl", "-n", "machdep.cpu.brand_string")
        if name:
            return name
    try:
        for line in Path("/proc/cpuinfo").read_text("utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def _memory_gb() -> int | None:
    try:
        return round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30)
    except (AttributeError, ValueError, OSError):  # Windows
        return None


def _version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def environment() -> dict:
    """What the numbers depend on. No host name, user name or path."""
    import pyimgtag

    source = Path(pyimgtag.__file__).resolve().parent
    changes = _output_of("git", "status", "--porcelain", "--", ".", cwd=source)
    return {
        "revision": _output_of("git", "rev-parse", "HEAD", cwd=source),
        "source_changed": bool(changes) if changes is not None else None,
        "system": platform.system(),
        "release": platform.mac_ver()[0] or platform.release(),
        "machine": platform.machine(),
        "processor": _processor(),
        "cores": os.cpu_count(),
        "memory_gb": _memory_gb(),
        "load_average": round(os.getloadavg()[0], 1) if hasattr(os, "getloadavg") else None,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "packages": {p: _version(p) for p in ("numpy", "Pillow", "ImageHash", "scipy")},
    }
