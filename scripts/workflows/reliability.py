#!/usr/bin/env python3
"""Local reliability runs in Docker: packages, upgrades, limits and watch.

Usage from the checkout, with Docker Desktop running::

    python3 scripts/workflows/reliability.py --lab DIR build
    python3 scripts/workflows/reliability.py --lab DIR packages upgrade limits watch

``build`` needs the network: it builds the sdist and the wheel, collects every
dependency as a wheel and builds the test image. The other steps run with no
network at all. Each writes a JSON report to ``DIR/results``. The model behind
every run is a stand-in, so no number here says anything about a model.

``build`` deletes ``DIR/pkg/dist`` and ``DIR/pkg/wheelhouse`` only if it made
them, and ``limits`` refuses a Docker volume that exists already.

Nothing of the host but the lab and the scripts is mounted. ``--search-models``
names a folder with the CLIP files; without it the search model is not tried.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess  # nosec B404 — drives the local Docker and uv
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "workflows"
#: The releases the upgrade runs start from: the last one, and the last one
#: before its schema, so that a migration really happens.
OLD_RELEASES = ("0.29.2", "0.30.1")
BASE_IMAGE = "python:3.12-slim"
STEPS = ("build", "packages", "upgrade", "limits", "watch")
#: Put into every folder that a later ``build`` may delete.
_MARKER = ".made-by-reliability"

_DOCKERFILE = f"""\
FROM {BASE_IMAGE}
RUN apt-get update \\
    && apt-get install -y --no-install-recommends libimage-exiftool-perl ffmpeg \\
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir Pillow
"""

_WHEELS = """\
apt-get update -qq && apt-get install -y -qq build-essential cmake >/dev/null
export CMAKE_BUILD_PARALLEL_LEVEL=4 MAKEFLAGS=-j4 PIP_DISABLE_PIP_VERSION_CHECK=1
pip wheel -q -w /wheelhouse "setuptools>=77" wheel "setuptools-scm>=8"
pip wheel -q -w /wheelhouse "$(ls /dist/*.whl)[all]"
for old in {old}; do
    pip wheel -q -w /wheelhouse --find-links /wheelhouse "pyimgtag[review]==$old"
done
rm /wheelhouse/pyimgtag-*.dev*
chown -R {owner} /wheelhouse
"""


def sh(*command: str, **kwargs: object) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True, **kwargs)  # nosec B603 — fixed commands


def make_own_folder(folder: Path) -> None:
    """Leave *folder* empty and marked, unless someone else put things there."""
    theirs = folder.is_symlink() or (
        folder.is_dir() and any(folder.iterdir()) and not (folder / _MARKER).is_file()
    )
    if theirs:
        raise SystemExit(f"{folder} was not made by this script and is not empty: move it away")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    (folder / _MARKER).touch()


class Lab:
    def __init__(self, path: Path, prefix: str) -> None:
        self.path = path.resolve()
        self.prefix = prefix
        self.image = f"{prefix}-img"
        self.volume = f"{prefix}-libraries"
        self.dist = self.path / "pkg" / "dist"
        self.wheelhouse = self.path / "pkg" / "wheelhouse"
        self.results = self.path / "results"

    def build(self, keep_wheels: bool) -> None:
        make_own_folder(self.dist)
        sh("uv", "build", "--out-dir", str(self.dist), str(ROOT))
        if not (keep_wheels and self.wheelhouse.is_dir()):
            make_own_folder(self.wheelhouse)
            script = _WHEELS.format(old=" ".join(OLD_RELEASES), owner=f"{os.getuid()}")
            sh(
                *self._docker_run("wheels"),
                "-v",
                f"{self.dist}:/dist:ro",
                "-v",
                f"{self.wheelhouse}:/wheelhouse",
                BASE_IMAGE,
                "sh",
                "-ec",
                script,
            )
        context = self.path / "pkg" / "image"
        context.mkdir(parents=True, exist_ok=True)
        (context / "Dockerfile").write_text(_DOCKERFILE, encoding="utf-8")
        sh("docker", "build", "-q", "-t", self.image, str(context))

    def _docker_run(self, name: str, cpus: str = "6", memory: str = "12g") -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            f"{self.prefix}-{name}",
            "--cpus",
            cpus,
            "--memory",
            memory,
            "--memory-swap",
            memory,
        ]

    def _write_load(self, done: threading.Event) -> None:
        """Keep the load of this computer where a container can read it."""
        target = self.results / "host_load"
        while True:
            partial = self.results / "host_load.part"
            partial.write_text(" ".join(f"{x:.1f}" for x in os.getloadavg()), encoding="utf-8")
            os.replace(partial, target)
            if done.wait(5):
                return

    def run_step(self, step: str, *extra: str, cpus: str, memory: str, mounts: list[str]) -> int:
        """Run ``reliability_<step>.py`` in a container with no network."""
        self.results.mkdir(parents=True, exist_ok=True)
        command = self._docker_run(step, cpus, memory) + [
            "--network",
            "none",
            # As the caller, who owns the results folder. Each step makes its
            # own home folders; HOME is for the tools that want one anyway.
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-e",
            "HOME=/tmp",
            "-v",
            f"{SCRIPTS}:/scripts:ro",
            "-v",
            f"{self.dist}:/dist:ro",
            "-v",
            f"{self.wheelhouse}:/wheelhouse:ro",
            "-v",
            f"{self.results}:/results",
        ]
        for mount in mounts:
            command += mount.split(" ", 1)
        command += [self.image, "python", f"/scripts/reliability_{step}.py", *extra]
        print(f"host load before {step}: {os.getloadavg()}", flush=True)
        started = time.monotonic()
        done = threading.Event()
        sampler = threading.Thread(target=self._write_load, args=(done,))
        sampler.start()
        try:
            code = subprocess.run(command, check=False).returncode  # nosec B603
        finally:
            done.set()
            sampler.join()
        print(
            f"{step}: exit {code} after {time.monotonic() - started:.0f} s,"
            f" host load {os.getloadavg()}",
            flush=True,
        )
        return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lab", type=Path, required=True, help="private folder for all files")
    parser.add_argument("--prefix", default="pyimgtag-reliability", help="Docker names")
    parser.add_argument("--search-models", type=Path, help="folder with the CLIP files")
    parser.add_argument("--keep-wheels", action="store_true", help="build: reuse the wheels")
    parser.add_argument("--repeats", type=int, default=3, help="limits: runs of each library")
    parser.add_argument("--large", type=int, default=2000, help="limits: photos in the large one")
    parser.add_argument("--cycles", type=int, default=600, help="watch: cycles to follow")
    parser.add_argument("steps", nargs="+", choices=STEPS)
    args = parser.parse_args()
    lab = Lab(args.lab, args.prefix)
    lab.path.mkdir(parents=True, exist_ok=True)
    codes = []
    for step in args.steps:
        mounts: list[str] = []
        if step == "build":
            lab.build(args.keep_wheels)
            continue
        if step == "packages":
            if args.search_models:
                mounts.append(f"-v {args.search_models.resolve()}:/search_models:ro")
            codes.append(lab.run_step(step, cpus="6", memory="12g", mounts=mounts))
        elif step == "upgrade":
            mounts.append("--tmpfs /small:size=128m,mode=1777")
            codes.append(lab.run_step(step, cpus="4", memory="4g", mounts=mounts))
        elif step == "limits":
            mounts.append(f"-v {lab.volume}:/libraries")
            mounts.append("--tmpfs /state:size=256m,mode=1777")
            mounts.append("--tmpfs /small:size=48m,mode=1777")
            # "create" accepts a volume that exists, and it is removed at the end.
            inspect = ["docker", "volume", "inspect", lab.volume]
            if subprocess.run(inspect, check=False, capture_output=True).returncode == 0:  # nosec B603
                raise SystemExit(
                    f"a Docker volume {lab.volume} exists already: remove it or pass --prefix"
                )
            sh("docker", "volume", "create", lab.volume, stdout=subprocess.DEVNULL)
            try:
                sh(
                    *lab._docker_run("chown"),
                    "--network",
                    "none",
                    "-v",
                    f"{lab.volume}:/libraries",
                    lab.image,
                    "chown",
                    f"{os.getuid()}:{os.getgid()}",
                    "/libraries",
                )
                codes.append(
                    lab.run_step(
                        step,
                        str(args.repeats),
                        str(args.large),
                        cpus="2",
                        memory="1g",
                        mounts=mounts,
                    )
                )
            finally:
                subprocess.run(  # nosec B603 B607 — removes the volume made above
                    ["docker", "volume", "rm", lab.volume], check=False, capture_output=True
                )
        else:
            mounts.append("--tmpfs /state:size=256m,mode=1777")
            codes.append(lab.run_step(step, str(args.cycles), cpus="2", memory="1g", mounts=mounts))
    return 1 if any(codes) else 0


if __name__ == "__main__":
    sys.exit(main())
