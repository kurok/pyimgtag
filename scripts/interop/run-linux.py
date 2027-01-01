"""Run the Linux checks and reader imports in Docker and save one report.

Usage, from a private copy of scripts/interop (see docs/testing/LOCAL-TESTING.md):

    run-linux.py [--expected FILE] [--run-dir DIR]   test the snapshot in qa/project
    run-linux.py --status CHECKOUT                   judge the newest saved run

Exit codes: 0 everything matched. 1 the harness worked, and a check failed, a
test was skipped or a reader differs from the manifest. 2 the harness broke or
is not the one of the tested source, so there is no usable result.
3 (--status only) the newest run does not describe the checkout.

Every run has its own directory below logs/. report.json describes the run with
hashes, versions and durations. normalized.json holds only the outcomes, so two
runs of the same source must give the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHECKS = ("fixture", "metadata", "focus", "lint", "format", "mypy", "bandit", "full")
PYTEST_CHECKS = ("focus", "full")
#: The scripts that decide a result. They must be the ones of the tested source.
HARNESS = (
    *("Linux.command", "Refresh.command", "host.zsh", "run-linux.py"),
    *("qa/Dockerfile", "qa/Photos.dockerfile", "qa/checks.sh", "qa/darktable.sh"),
    *("qa/read-darktable.py", "qa/expected.json"),
)
#: Catalog name -> (description_flag, or "" for darktable's default; whether the
#: caption must match). The other fields must match in every catalog.
CATALOGS = {
    "default": ("", True),
    "caption": ("4", True),
    "flag-1": ("1", False),
    "flag-2": ("2", False),
    "flag-8": ("8", False),
}
ISOLATION = (
    *("--rm", "--init", "--network", "none", "--read-only", "--tmpfs", "/tmp:exec"),
    *("--cap-drop", "ALL", "--security-opt", "no-new-privileges"),
)
TIMEOUT = 1800


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def hashes(directory: Path) -> dict[str, str]:
    """Return relative path -> SHA-256 for every file below *directory*."""
    files = sorted(p for p in directory.rglob("*") if p.is_file())
    return {p.relative_to(directory).as_posix(): sha256(p) for p in files}


def save(path: Path, document: object) -> None:
    text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")


def table(path: Path) -> dict[str, list[str]]:
    """Read a tab-separated file as first column -> other columns."""
    if not path.is_file():
        return {}
    rows = (line.split("\t") for line in path.read_text(encoding="utf-8").splitlines())
    return {name: rest for name, *rest in rows}


class Run:
    """One run: its directory, its report and the problems found so far."""

    def __init__(self, directory: Path, expected: Path) -> None:
        self.dir = directory
        self.expected = expected
        self.docker = [os.environ.get("DOCKER") or "docker", "--context", "desktop-linux"]
        self.prefix = os.environ.get("PYIMGTAG_LAB_PREFIX", "pyimgtag-interop")
        self.problems: list[str] = []
        self.differences: list[str] = []
        self.normalized: dict = {"expected_sha256": sha256(expected)}
        self.report: dict = {
            "schema": 1,
            "outcome": "incomplete",
            "exit_code": None,
            "started": datetime.now().astimezone().isoformat(timespec="seconds"),
            "stages": [],
            "images": {},
            "versions": {},
            "fixtures": {},
            "checks": {},
            "configuration": {
                "isolation": list(ISOLATION),
                "catalogs": {name: flag or "default" for name, (flag, _) in CATALOGS.items()},
                "captions_graded": [name for name, (_, graded) in CATALOGS.items() if graded],
                "expected_sha256": sha256(expected),
            },
        }

    def execute(self) -> int:
        """Run every stage, save the reports and return the exit code."""
        started = time.monotonic()
        try:
            self.stages()
        except Exception as exc:  # anything unexpected is a broken run, never a result
            traceback.print_exc()
            self.problems.append(f"unexpected {type(exc).__name__}: {exc}")
        code = 2 if self.problems else 1 if self.differences else 0
        verdict = {
            "outcome": ("passed", "differs", "broken")[code],
            "problems": self.problems,
            "differences": self.differences,
        }
        seconds = round(time.monotonic() - started, 1)
        self.report.update(verdict, exit_code=code, seconds=seconds)
        self.normalized.update(verdict)
        save(self.dir / "normalized.json", self.normalized)
        save(self.dir / "report.json", self.report)
        self.conclude(code)
        return code

    def stages(self) -> None:
        save(self.dir / "report.json", self.report)
        self.describe_source()
        # An older fixture must not pass for the output of this run.
        updated = ROOT / "share/updated"
        updated.mkdir(parents=True, exist_ok=True)
        for old in updated.glob("pyimgtag-interop-*"):
            old.unlink()
        photos = self.dir / "suite/photos"
        if self.suite():
            for photo in photos.iterdir():
                shutil.copy2(photo, updated)
            self.readers(photos)

    def describe_source(self) -> None:
        """Record what is tested: the files on disk, not the commit."""
        source = hashes(ROOT / "qa/project")
        listing = "".join(f"{digest}  {name}\n" for name, digest in source.items())
        (self.dir / "source.sha256").write_text(listing, encoding="utf-8")
        snapshot = ROOT / "snapshot.txt"
        first = snapshot.read_text(encoding="utf-8").split("\n", 1)[0] if snapshot.exists() else ""
        self.report["source"] = {
            "head": first[5:] if first.startswith("HEAD ") else None,
            "files": len(source),
            "sha256": hashlib.sha256(listing.encode()).hexdigest(),
        }
        harness = {name: sha256(ROOT / name) for name in HARNESS}
        changed = [n for n in HARNESS if source.get(f"scripts/interop/{n}") != harness[n]]
        self.report["harness"] = {"files": harness, "differs_from_source": changed}
        if changed:
            self.problems.append(
                f"the harness is not the one of the tested source: {', '.join(changed)}"
            )
        command = [*self.docker, "version", "--format", "{{.Server.Version}}"]
        version = subprocess.run(command, capture_output=True, text=True, check=False)
        self.report["versions"]["docker"] = version.stdout.strip()

    def stage(self, name: str, command: list[str], cleanup: list[str] | None = None) -> bool:
        """Run one docker command, log it and note a failure."""
        print(f"{name} ...", flush=True)
        log = self.dir / f"{name}.log"
        started = time.monotonic()
        code: int | str
        try:
            with open(log, "wb") as out:
                code = subprocess.run(
                    [*self.docker, *command],
                    cwd=ROOT,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    timeout=TIMEOUT,
                    check=False,
                ).returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
        finally:
            if cleanup:  # --rm did this already unless the run was interrupted
                subprocess.run([*self.docker, *cleanup], capture_output=True, check=False)
        seconds = round(time.monotonic() - started, 1)
        self.report["stages"].append({"name": name, "exit": code, "seconds": seconds})
        if code != 0:
            self.problems.append(f"{name} exited with {code}, see {log.name}")
            print("\n".join(log.read_text("utf-8", "replace").splitlines()[-20:]))
        return code == 0

    def container(self, name: str, dockerfile: str, mounts: dict[str, Path], *command: str) -> bool:
        """Build the image for *name*, then run *command* in it without network."""
        iid = self.dir / f"{name}.iid"
        tag = f"{self.prefix}:{name}"
        build = ["build", "--progress=plain", "--iidfile", str(iid), "-t", tag, "-f", dockerfile]
        if not self.stage(f"{name}-build", [*build, "qa"]):
            return False
        image = iid.read_text(encoding="utf-8").strip()
        self.report["images"][name] = image
        results = self.dir / name
        results.mkdir()
        container = f"{self.prefix}-{name}-{self.dir.name}"
        volumes = [f"{path}:{target}:ro" for target, path in mounts.items()]
        arguments = ["run", "--name", container, *ISOLATION]
        arguments += ["--user", f"{os.getuid()}:{os.getgid()}"]
        for volume in (*volumes, f"{results}:/results"):
            arguments += ["-v", volume]
        return self.stage(name, [*arguments, image, *command], cleanup=["rm", "-f", container])

    def suite(self) -> bool:
        """Run the project checks. Return whether the fixture can be imported."""
        mounts = {"/check": ROOT / "qa/project", "/checks.sh": ROOT / "qa/checks.sh"}
        self.container("suite", "qa/Dockerfile", mounts, "sh", "/checks.sh")
        results = self.dir / "suite"
        if not results.is_dir():
            return False
        versions = results / "versions.txt"
        if versions.is_file():
            self.report["versions"]["suite"] = versions.read_text("utf-8").splitlines()
        rows = table(results / "checks.tsv")
        outcomes = self.normalized["checks"] = {}
        tests = self.normalized["tests"] = {}
        for name in CHECKS:
            if name not in rows:
                self.problems.append(f"check {name} left no result")
                continue
            code, seconds = (int(value) for value in rows[name])
            self.report["checks"][name] = {"exit": code, "seconds": seconds}
            # The shell reports 126, 127 and 128 + signal when a command could not run.
            broken = code >= 126 or code < 0
            outcomes[name] = "broken" if broken else "failed" if code else "passed"
            print(f"  {name}: {outcomes[name]} ({seconds} s)")
            if broken:
                self.problems.append(f"check {name} did not run properly (exit {code})")
            elif code:
                self.differences.append(f"check {name} failed")
            if name in PYTEST_CHECKS:
                tests[name] = self.test_results(results / f"{name}.xml", name)
        try:
            workflows = json.loads((results / "workflows.json").read_text("utf-8"))
            self.normalized["workflows"] = workflows["workflows"]
            self.normalized["workflow_run"] = {
                key: workflows[key] for key in ("exit_status", "unattributed_failures")
            }
        except (OSError, ValueError, KeyError):
            self.problems.append("the full check left no workflow report")
        if outcomes.get("fixture") != "passed" or not (results / "photos").is_dir():
            self.problems.append("no fixture, so no reader was tested")
            return False
        self.report["fixtures"] = self.normalized["fixtures"] = hashes(results / "photos")
        return True

    def test_results(self, path: Path, check: str) -> dict | None:
        """Count a JUnit file. Failed and skipped tests are listed by name."""
        try:
            cases = list(ET.parse(path).getroot().iter("testcase"))
        except (OSError, ET.ParseError):
            self.problems.append(f"check {check} left no test results")
            return None
        failed, skipped = [], []
        for case in cases:
            name = f"{case.get('classname')}::{case.get('name')}"
            kinds = {child.tag for child in case}
            if kinds & {"failure", "error"}:
                failed.append(name)
            elif "skipped" in kinds:
                skipped.append(name)
        passed = len(cases) - len(failed) - len(skipped)
        print(f"    {passed} passed, {len(failed)} failed, {len(skipped)} skipped")
        if skipped:  # the image has every tool, so nothing has a reason to skip
            self.differences.append(f"check {check} skipped {len(skipped)} test(s)")
        return {"passed": passed, "failed": sorted(failed), "skipped": sorted(skipped)}

    def readers(self, photos: Path) -> None:
        """Import the photos into one new darktable catalog per setting."""
        mounts = {
            "/photos": photos,
            "/expected.json": self.expected,
            "/darktable.sh": ROOT / "qa/darktable.sh",
            "/read-darktable.py": ROOT / "qa/read-darktable.py",
        }
        settings = [f"{name}={flag}" for name, (flag, _) in CATALOGS.items()]
        self.container("readers", "qa/Photos.dockerfile", mounts, "sh", "/darktable.sh", *settings)
        results = self.dir / "readers"
        if not results.is_dir():
            return
        version_file = results / "version.txt"
        lines = version_file.read_text("utf-8").splitlines() if version_file.is_file() else []
        version = lines[0].strip() if lines else "darktable (unknown version)"
        self.report["versions"]["darktable"] = version
        catalogs: dict[str, dict] = {}
        self.normalized["readers"] = {"darktable": {"version": version, "catalogs": catalogs}}
        rows = table(results / "catalogs.tsv")
        timings = self.report["catalogs"] = {}
        for name, (_, captions_graded) in CATALOGS.items():
            found = results / f"{name}.json"
            if name not in rows or not found.is_file():
                self.problems.append(f"{version}, {name} catalog left no result")
                continue
            flag, code, seconds = rows[name]
            timings[name] = {"import_exit": int(code), "seconds": int(seconds)}
            if code != "0":
                self.problems.append(f"{version}, {name} catalog: the import exited with {code}")
            catalog = json.loads(found.read_text("utf-8"))
            files = catalog["files"]
            catalogs[name] = {
                "description_flag": flag,
                "captions_graded": captions_graded,
                "captions": {f["file"]: exact_caption(f) for f in files},
                **catalog,
            }
            for file in files:
                fields = set(file["differences"]) - (set() if captions_graded else {"caption"})
                if fields:
                    self.differences.append(
                        f"{version}, {name} catalog: {file['file']} differs in "
                        + ", ".join(sorted(fields))
                    )
            if captions_graded:
                print(f"\n{version}, {name} catalog, description_flag={flag}")
                print((results / f"{name}.txt").read_text("utf-8"), end="")
        print(f"\nEffect of description_flag in {version}")
        for name, catalog in catalogs.items():
            count = sum(catalog["captions"].values())
            total = len(catalog["captions"])
            print(f"  {name} ({catalog['description_flag']}): {count} of {total} exact captions")
        if hashes(photos) != self.report["fixtures"]:
            self.problems.append("the input photos changed while a reader used them")

    def conclude(self, code: int) -> None:
        print()
        for problem in self.problems:
            print(f"BROKEN   {problem}")
        for difference in self.differences:
            print(f"DIFFERS  {difference}")
        if self.expected != ROOT / "qa/expected.json":
            print(f"Note: this run used another manifest: {self.expected.name}")
        print(
            (
                "All checks passed and every reader matched.",
                "The harness worked. The results above differ from what is expected.",
                "The harness did not finish its work. Do not use this as a result.",
            )[code]
        )
        print(f"Report: {self.dir / 'report.json'}")


def exact_caption(file: dict) -> bool:
    """Return whether the reader stored the caption that the manifest expects."""
    seen, differences = file["observed"], file["differences"]
    known = differences.get("file") != "unexpected"
    return bool(seen and seen["caption"] and known and "caption" not in differences)


def status(checkout: Path) -> int:
    """Judge the newest run. Anything but a finished, current run exits 3."""
    runs = sorted(p for p in (ROOT / "logs").glob("*") if p.is_dir())
    if not runs:
        print("No run yet.")
        return 3
    print(runs[-1])
    path = runs[-1] / "report.json"
    report = json.loads(path.read_text("utf-8")) if path.exists() else {"exit_code": None}
    if report["exit_code"] is None:
        print("The newest run is incomplete.")
        return 3
    listing = (runs[-1] / "source.sha256").read_text("utf-8")
    tested = {name: digest for digest, name in (x.split("  ", 1) for x in listing.splitlines())}
    command = ["git", "-C", str(checkout), "ls-files", "-z"]
    tracked = subprocess.run(command, capture_output=True, check=True).stdout.decode().split("\0")
    now = {n: sha256(checkout / n) for n in {*tested, *tracked} if n and (checkout / n).is_file()}
    changed = sorted(n for n in {*tested, *now} if tested.get(n) != now.get(n))
    # The run may have used older scripts than the snapshot that it tested.
    used = report["harness"]["files"]
    outdated = [n for n in HARNESS if used.get(n) != now.get(f"scripts/interop/{n}")]
    manifest = now.get("scripts/interop/qa/expected.json")
    stale = []
    if changed:
        stale.append(f"{len(changed)} file(s) changed since this run, such as {changed[0]}")
    if outdated:
        stale.append(f"the run used other scripts than the checkout: {', '.join(outdated)}")
    if report["configuration"]["expected_sha256"] != manifest:
        stale.append("the run used another manifest than qa/expected.json of the checkout")
    if stale:
        print("\n".join(f"STALE: {reason}" for reason in stale))
        return 3
    print(f"The checkout is unchanged since this run. Outcome: {report['outcome']}")
    for line in (*report["problems"], *report["differences"]):
        print(f"  {line}")
    return report["exit_code"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--status", type=Path, metavar="CHECKOUT")
    parser.add_argument("--expected", type=Path, default=ROOT / "qa/expected.json")
    parser.add_argument("--run-dir", type=Path, help="an existing directory for this run")
    args = parser.parse_args()
    try:
        if args.status:
            return status(args.status.resolve())
        if not (ROOT / "qa/project").is_dir():
            print("No snapshot in qa/project: run Refresh.command with the checkout path first.")
            return 2
        os.umask(0o077)
        (ROOT / "logs").mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f-")
        directory = args.run_dir or Path(tempfile.mkdtemp(prefix=stamp, dir=ROOT / "logs"))
        return Run(directory.resolve(), args.expected.resolve()).execute()
    except Exception:  # Python would exit with 1, which means "a result differs"
        traceback.print_exc()
        return 3 if args.status else 2


if __name__ == "__main__":
    sys.exit(main())
