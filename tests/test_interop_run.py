"""``scripts/interop/run-linux.py``: outcomes, exit codes and the saved reports.

``docker`` is replaced with a small script that writes what the containers would
leave in ``/results``, so this covers the bookkeeping and not the real checks.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the lab scripts need a POSIX host")

INTEROP = Path(__file__).resolve().parent.parent / "scripts/interop"
CHECKS = ("fixture", "metadata", "focus", "lint", "format", "mypy", "bandit", "full")
CATALOGS = ("default", "caption", "flag-1", "flag-2", "flag-8")

FAKE_DOCKER = """\
#!{python}
import json, os, pathlib, sys
plan = json.loads(pathlib.Path(os.environ["FAKE_PLAN"]).read_text())
args = sys.argv[1:]
with open(os.environ["FAKE_PLAN"] + ".calls", "a") as calls:
    calls.write(json.dumps(args) + "\\n")
args = args[2:] if args[:1] == ["--context"] else args
if args[0] == "version":
    print("29.0.0")
elif args[0] == "build":
    stage = "readers" if "qa/Photos.dockerfile" in args else "suite"
    if stage in plan["broken_builds"]:
        sys.exit("apt-get failed")
    pathlib.Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + stage)
elif args[0] == "run":
    mounts = [a.split(":") for a in args if a.count(":") in (1, 2) and a.startswith("/")]
    results = next(pathlib.Path(m[0]) for m in mounts if m[1] == "/results")
    stage = "readers" if "sha256:readers" in args else "suite"
    for name, text in plan[stage].items():
        target = results / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    if stage == "readers" and plan.get("touch_input"):
        photos = next(pathlib.Path(m[0]) for m in mounts if m[1] == "/photos")
        next(iter(sorted(photos.iterdir()))).write_text("changed")
    sys.exit(plan.get("exit", {{}}).get(stage, 0))
"""

JUNIT = (
    '<testsuites><testsuite time="{time}"><testcase classname="tests.test_a" name="test_x"/>'
    '<testcase classname="tests.test_a" name="test_y"><skipped message="no tool"/></testcase>'
    "{extra}</testsuite></testsuites>"
)


def catalog(match: bool) -> str:
    differences = {} if match else {"subjects": {"missing": ["Óbidos"]}}
    return json.dumps(
        {
            "match": match,
            "files": [
                {
                    "file": "a.jpg",
                    "observed": {"caption": "text", "subjects": []},
                    "differences": differences,
                },
                {
                    "file": "b.jpg",
                    "observed": {"caption": None, "subjects": []},
                    "differences": {},
                },
            ],
        }
    )


class Lab:
    """A private copy of scripts/interop with a fake docker."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "lab"
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        (self.repo / "code.py").write_text("one = 1\n")
        for args in (["init", "-q"], ["add", "code.py"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)  # nosec
        shutil.copytree(INTEROP, self.root)
        shutil.copytree(self.repo, self.root / "qa/project", ignore=shutil.ignore_patterns(".git"))
        (self.root / "snapshot.txt").write_text("HEAD abc123\n")
        (self.root / "share/updated").mkdir(parents=True)
        self.plan_file = tmp_path / "plan.json"
        self.docker = tmp_path / "docker"
        self.docker.write_text(FAKE_DOCKER.format(python=sys.executable))
        self.docker.chmod(0o755)
        self.time = 0
        self.plan = {
            "broken_builds": [],
            "suite": {
                "checks.tsv": "".join(f"{name}\t0\t3\n" for name in CHECKS),
                "versions.txt": "Python 3.12.0\n",
                "focus.xml": JUNIT.format(time=1, extra=""),
                "full.xml": JUNIT.format(time=2, extra=""),
                "workflows.json": '{"workflows": {"CLI-04": {}}}',
                "photos/pyimgtag-interop-a.jpg": "pixels",
            },
            "readers": {
                "version.txt": "darktable 5.0.1\nCopyright\n",
                "catalogs.tsv": "".join(f"{name}\t4\t0\t1\n" for name in CATALOGS),
                **{f"{name}.json": catalog(True) for name in CATALOGS},
                **{f"{name}.txt": f"rows of {name}\n" for name in CATALOGS},
            },
        }

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.plan_file.write_text(json.dumps(self.plan))
        return subprocess.run(  # nosec B603
            [sys.executable, str(self.root / "run-linux.py"), *args],
            env={**os.environ, "DOCKER": str(self.docker), "FAKE_PLAN": str(self.plan_file)},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    @property
    def runs(self) -> list[Path]:
        return sorted((self.root / "logs").iterdir())

    def saved(self, name: str = "report.json") -> dict:
        (latest,) = self.runs[-1:]
        return json.loads((latest / name).read_text("utf-8"))

    def calls(self) -> list[list[str]]:
        lines = Path(f"{self.plan_file}.calls").read_text().splitlines()
        return [json.loads(line) for line in lines]


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_clean_run_passes_and_says_what_it_used(lab: Lab) -> None:
    result = lab.run()

    assert result.returncode == 0, result.stdout + result.stderr
    report = lab.saved()
    assert report["outcome"] == "passed"
    assert report["exit_code"] == 0
    assert report["source"]["head"] == "abc123"
    assert report["source"]["files"] == 1
    assert len(report["source"]["sha256"]) == 64
    assert list(report["fixtures"]) == ["pyimgtag-interop-a.jpg"]
    assert report["versions"]["darktable"] == "darktable 5.0.1"
    assert report["versions"]["suite"] == ["Python 3.12.0"]
    assert report["images"] == {"suite": "sha256:suite", "readers": "sha256:readers"}
    assert report["checks"]["full"] == {"exit": 0, "seconds": 3}
    assert {stage["name"] for stage in report["stages"]} == {
        "suite-build",
        "suite",
        "readers-build",
        "readers",
    }
    assert all("seconds" in stage for stage in report["stages"])
    assert report["seconds"] >= 0
    assert (lab.root / "share/updated/pyimgtag-interop-a.jpg").read_text() == "pixels"


def test_check_containers_are_offline_read_only_and_removed(lab: Lab) -> None:
    lab.run()
    runs = [call for call in lab.calls() if "run" in call]
    assert len(runs) == 2
    for call in runs:
        assert {"--rm", "--read-only"} <= set(call)
        assert call[call.index("--network") + 1] == "none"
        mounts = [call[i + 1] for i, arg in enumerate(call) if arg == "-v"]
        writable = [m for m in mounts if not m.endswith(":ro")]
        assert [m.rpartition(":")[2] for m in writable] == ["/results"]
    removed = [call[-1] for call in lab.calls() if "rm" in call]
    assert removed == [call[call.index("--name") + 1] for call in runs]


def test_two_runs_give_the_same_normalized_bytes(lab: Lab) -> None:
    lab.run()
    lab.plan["suite"]["full.xml"] = JUNIT.format(time=99, extra="")
    lab.plan["suite"]["checks.tsv"] = "".join(f"{name}\t0\t7\n" for name in CHECKS)
    lab.run()
    one, two = ((run / "normalized.json").read_bytes() for run in lab.runs)
    assert one == two
    normalized = lab.saved("normalized.json")
    assert normalized["tests"]["full"] == {
        "passed": 1,
        "failed": [],
        "skipped": ["tests.test_a::test_y"],
    }
    assert normalized["workflows"] == {"CLI-04": {}}
    assert list(normalized["fixtures"]) == ["pyimgtag-interop-a.jpg"]
    assert str(lab.root) not in two.decode()


def test_a_reader_difference_keeps_every_row_and_exits_1(lab: Lab) -> None:
    lab.plan["readers"]["default.json"] = catalog(False)
    result = lab.run()
    assert result.returncode == 1
    assert lab.saved()["outcome"] == "differs"
    normalized = lab.saved("normalized.json")
    assert normalized["problems"] == []
    assert normalized["differences"] == ["darktable 5.0.1, default catalog: a.jpg differs"]
    catalogs = normalized["readers"]["darktable"]["catalogs"]
    assert list(catalogs) == sorted(CATALOGS)
    assert [row["file"] for row in catalogs["default"]["files"]] == ["a.jpg", "b.jpg"]
    for name in ("default", "caption"):
        assert f"rows of {name}" in result.stdout
    assert "The harness worked" in result.stdout


def test_a_probe_is_recorded_but_not_graded(lab: Lab) -> None:
    lab.plan["readers"]["flag-1.json"] = catalog(False)
    result = lab.run()
    assert result.returncode == 0, result.stdout
    probe = lab.saved("normalized.json")["readers"]["darktable"]["catalogs"]["flag-1"]
    assert probe["graded"] is False
    assert probe["match"] is False
    assert probe["captions"] == {"a.jpg": True, "b.jpg": False}


def test_a_failed_check_is_named_and_later_stages_still_run(lab: Lab) -> None:
    failure = '<testcase classname="tests.test_a" name="test_z"><failure/></testcase>'
    lab.plan["suite"]["full.xml"] = JUNIT.format(time=1, extra=failure)
    lab.plan["suite"]["checks.tsv"] = "".join(f"{n}\t{int(n == 'full')}\t3\n" for n in CHECKS)
    result = lab.run()
    assert result.returncode == 1
    normalized = lab.saved("normalized.json")
    assert normalized["checks"]["full"] == "failed"
    assert normalized["tests"]["full"]["failed"] == ["tests.test_a::test_z"]
    assert normalized["differences"] == ["check full failed"]
    assert normalized["readers"]["darktable"]["catalogs"]["default"]["match"] is True


@pytest.mark.parametrize("stage", ["suite", "readers"])
def test_a_failed_build_exits_2_and_is_not_hidden_by_older_results(lab: Lab, stage: str) -> None:
    assert lab.run().returncode == 0
    lab.plan["broken_builds"] = [stage]
    result = lab.run()
    assert result.returncode == 2
    assert lab.saved()["outcome"] == "broken"
    assert any(f"{stage}-build" in p for p in lab.saved()["problems"])
    assert "apt-get failed" in result.stdout
    fixture = lab.root / "share/updated/pyimgtag-interop-a.jpg"
    assert fixture.exists() is (stage == "readers")


def _without(lab: Lab, stage: str, name: str) -> None:
    del lab.plan[stage][name]


@pytest.mark.parametrize(
    ("stage", "name", "problem"),
    [
        ("suite", "checks.tsv", "check fixture left no result"),
        ("suite", "full.xml", "check full left no test results"),
        ("suite", "workflows.json", "workflow report"),
        ("readers", "caption.json", "caption catalog left no result"),
        ("readers", "catalogs.tsv", "default catalog left no result"),
        ("readers", "flag-8.json", "flag-8 catalog left no result"),
    ],
)
def test_a_missing_result_exits_2(lab: Lab, stage: str, name: str, problem: str) -> None:
    _without(lab, stage, name)
    result = lab.run()
    assert result.returncode == 2, result.stdout
    assert any(problem in p for p in lab.saved()["problems"]), lab.saved()["problems"]


def test_a_container_that_dies_exits_2(lab: Lab) -> None:
    lab.plan["exit"] = {"suite": 137}
    assert lab.run().returncode == 2
    assert any("suite exited with 137" in p for p in lab.saved()["problems"])


def test_a_failed_import_exits_2(lab: Lab) -> None:
    lab.plan["readers"]["catalogs.tsv"] = "".join(
        f"{name}\t4\t{int(name == 'caption')}\t1\n" for name in CATALOGS
    )
    assert lab.run().returncode == 2
    assert any("caption catalog: the import exited with 1" in p for p in lab.saved()["problems"])


def test_a_reader_that_changes_its_input_exits_2(lab: Lab) -> None:
    lab.plan["touch_input"] = True
    assert lab.run().returncode == 2
    assert any("changed while" in p for p in lab.saved()["problems"])


def test_another_manifest_is_used_and_recorded(lab: Lab, tmp_path: Path) -> None:
    other = tmp_path / "other.json"
    other.write_text('{"files": {}}')
    lab.run()
    usual = lab.saved("normalized.json")["expected_sha256"]
    lab.run("--expected", str(other))
    assert lab.saved("normalized.json")["expected_sha256"] != usual
    assert any(f"{other}:/expected.json:ro" in call for call in lab.calls())


def test_a_changed_harness_copy_is_recorded(lab: Lab) -> None:
    source = lab.root / "qa/project/scripts/interop/qa"
    source.mkdir(parents=True)
    shutil.copy(lab.root / "qa/checks.sh", source)
    shutil.copy(lab.root / "qa/darktable.sh", source)
    (lab.root / "qa/checks.sh").write_text("edited")
    lab.run()
    changed = lab.saved()["harness"]["differs_from_source"]
    assert "qa/checks.sh" in changed
    assert "qa/darktable.sh" not in changed


def test_runs_in_the_same_second_sort_by_start(lab: Lab) -> None:
    for exit_code in (137, 0, 137, 0):
        lab.plan["exit"] = {"suite": exit_code}
        lab.run()
        assert lab.saved()["exit_code"] == (2 if exit_code else 0)


class TestStatus:
    def test_it_repeats_the_exit_code_of_a_current_run(self, lab: Lab) -> None:
        lab.run()
        assert lab.run("--status", str(lab.repo)).returncode == 0
        lab.plan["readers"]["default.json"] = catalog(False)
        lab.run()
        assert lab.run("--status", str(lab.repo)).returncode == 1

    def test_no_run_at_all_is_not_a_pass(self, lab: Lab) -> None:
        assert lab.run("--status", str(lab.repo)).returncode == 3

    @pytest.mark.parametrize("change", ["edit", "add", "delete"])
    def test_a_changed_checkout_makes_the_result_stale(self, lab: Lab, change: str) -> None:
        lab.run()
        if change == "edit":
            (lab.repo / "code.py").write_text("one = 2\n")
        elif change == "delete":
            (lab.repo / "code.py").unlink()
        else:
            (lab.repo / "new.py").write_text("")
            subprocess.run(["git", "-C", str(lab.repo), "add", "new.py"], check=True)  # nosec
        result = lab.run("--status", str(lab.repo))
        assert result.returncode == 3
        assert "STALE" in result.stdout
        assert ("new.py" if change == "add" else "code.py") in result.stdout

    def test_an_interrupted_newest_run_hides_no_older_pass(self, lab: Lab) -> None:
        lab.run()
        newer = lab.root / "logs/99991231-000000-zzzzzz"
        newer.mkdir()
        assert lab.run("--status", str(lab.repo)).returncode == 3
        (newer / "report.json").write_text('{"outcome": "incomplete", "exit_code": null}')
        result = lab.run("--status", str(lab.repo))
        assert result.returncode == 3
        assert "incomplete" in result.stdout
