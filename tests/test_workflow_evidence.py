"""The workflow marker, its report and the FEATURE-COVERAGE.csv checker.

The plugin is exercised the way it is used: a real pytest run, in a throwaway
project that holds a copy of the plugin, a short checklist and a few tests.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

from tests.workflow_evidence import coverage_problems, read_coverage

ROOT = Path(__file__).resolve().parent.parent

CONFTEST = """\
from tests.workflow_evidence import (  # noqa: F401
    pytest_collection_modifyitems,
    pytest_configure,
)
"""

MIXED = """\
import pytest

@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
@pytest.mark.parametrize("n", [1, 2, 3])
def test_ok(n):
    pass

@pytest.mark.workflow("CLI-02", case="safety", kind="real")
def test_bad(tmp_path):
    assert False, tmp_path

@pytest.mark.workflow("CLI-01", case="success", kind="real")
@pytest.mark.workflow("CLI-02", case="success", kind="real")
def test_two_rows():
    pass

@pytest.mark.workflow("CLI-01", case="safety", kind="real")
def test_skipped():
    pytest.skip("exiftool is not installed")

@pytest.fixture
def broken():
    raise RuntimeError("no service")

@pytest.mark.workflow("WEB-01", case="success", kind="real")
def test_setup_error(broken):
    pass

@pytest.mark.workflow("WEB-01", case="safety", kind="real")
@pytest.mark.xfail(reason="known")
def test_known_failure():
    assert False

def test_unmarked():
    pass
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tests/workflows").mkdir(parents=True)
    (root / "docs/testing").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", "utf-8")
    for package in ("tests", "tests/workflows"):
        (root / package / "__init__.py").write_text("", "utf-8")
    shutil.copy(ROOT / "tests/workflow_evidence.py", root / "tests")
    (root / "tests/conftest.py").write_text(CONFTEST, "utf-8")
    (root / "docs/testing/FEATURE-COVERAGE.csv").write_text(
        "ID,Workflow status\nCLI-01,Planned\nCLI-02,Planned\nWEB-01,Planned\n", "utf-8"
    )
    return root


def run_pytest(project: Path, *args: str, report: str = "") -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    env["PYIMGTAG_WORKFLOW_REPORT"] = report
    return subprocess.run(  # nosec B603
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def test_report_lists_every_outcome_per_row_case_and_kind(project: Path) -> None:
    (project / "tests/workflows/test_mixed.py").write_text(MIXED, "utf-8")

    result = run_pytest(project, "-n0", report="out/report.json")

    assert result.returncode == 1, result.stdout
    report = json.loads((project / "out/report.json").read_text("utf-8"))
    assert report["exit_status"] == 1
    assert report["unattributed_failures"] == []
    rows = report["workflows"]
    assert {row: entry["summary"] for row, entry in rows.items()} == {
        "CLI-01": {"real": {"success": "passed", "safety": "skipped"}},
        "CLI-02": {
            "real": {"success": "passed", "safety": "failed"},
            "simulated": {"success": "passed", "safety": "missing"},
        },
        "WEB-01": {"real": {"success": "failed", "safety": "xfailed"}},
    }
    tests = {t["test"].rpartition("::")[2]: t for t in rows["CLI-02"]["tests"]}
    assert set(tests) == {"test_ok[1]", "test_ok[2]", "test_ok[3]", "test_bad", "test_two_rows"}
    (skipped,) = [t for t in rows["CLI-01"]["tests"] if t["outcome"] == "skipped"]
    assert skipped["reason"] == "exiftool is not installed"


def test_two_parallel_runs_give_the_same_bytes(project: Path) -> None:
    (project / "tests/workflows/test_mixed.py").write_text(MIXED, "utf-8")

    run_pytest(project, "-n2", report="one.json")
    run_pytest(project, "-n3", report="two.json")
    run_pytest(project, "-n0", report="serial.json")

    one = (project / "one.json").read_bytes()
    assert b"test_two_rows" in one
    assert one == (project / "two.json").read_bytes() == (project / "serial.json").read_bytes()
    assert str(project).encode() not in one


def test_a_crashed_worker_is_visible(project: Path) -> None:
    (project / "tests/workflows/test_crash.py").write_text(
        "import os, pytest\n\n"
        '@pytest.mark.workflow("CLI-01", case="success", kind="real")\n'
        "def test_crash():\n    os._exit(3)\n",
        "utf-8",
    )
    run_pytest(project, "-n1", report="r.json")
    report = json.loads((project / "r.json").read_text("utf-8"))
    assert report["exit_status"] != 0
    assert report["unattributed_failures"] == ["tests/workflows/test_crash.py::test_crash"]
    assert report["workflows"] == {}, "a finished setup is not a passed test"


def test_an_old_report_does_not_survive_a_run_that_never_finished(project: Path) -> None:
    (project / "r.json").write_text("old", "utf-8")
    (project / "tests/conftest.py").write_text(
        CONFTEST + "\ndef pytest_sessionstart(session):\n    import os; os._exit(9)\n", "utf-8"
    )
    result = run_pytest(project, "-n0", report="r.json")
    assert result.returncode == 9, result.stdout + result.stderr
    assert not (project / "r.json").exists()


@pytest.mark.parametrize("workers", ["-n0", "-n1"])
@pytest.mark.parametrize(
    ("where", "marker", "message"),
    [
        ("workflows", '"CLI-99", case="success", kind="real"', "CLI-99 is not in"),
        ("workflows", '"CLI-01", case="happy", kind="real"', "case must be"),
        ("workflows", '"CLI-01", case="success", kind="mock"', "kind must be"),
        ("workflows", '"CLI-01", "success", "real"', "one ID"),
        (".", '"CLI-01", case="success", kind="real"', "tests/workflows/"),
    ],
    ids=["unknown-row", "case", "kind", "positional", "outside-the-directory"],
)
def test_a_wrong_marker_stops_the_run(
    project: Path, workers: str, where: str, marker: str, message: str
) -> None:
    (project / "tests" / where / "test_wrong.py").write_text(
        f"import pytest\n\n@pytest.mark.workflow({marker})\ndef test_x():\n    pass\n", "utf-8"
    )
    result = run_pytest(project, workers)
    assert result.returncode != 0
    assert message in result.stdout + result.stderr
    assert "1 passed" not in result.stdout


# FEATURE-COVERAGE.csv


def test_the_checklist_is_consistent() -> None:
    assert coverage_problems(read_coverage(ROOT), ROOT) == []


def _rows() -> list[dict[str, str]]:
    return read_coverage(ROOT)


def _passed(**changes: str) -> list[dict[str, str]]:
    rows = _rows()
    rows[1].update({"Workflow status": "Passed", **changes})
    return rows


REAL = "tests/test_workflow_evidence.py::test_the_checklist_is_consistent"


def test_missing_repeated_and_unknown_ids_are_reported() -> None:
    rows = _rows()
    removed = rows.pop()
    assert any(f"missing {removed['ID']}" in p for p in coverage_problems(rows, ROOT))
    rows = _rows()
    assert any("repeats" in p for p in coverage_problems([*rows, dict(rows[0])], ROOT))
    rows[0]["ID"] = "CLI-77"
    assert any("unknown ID CLI-77" in p for p in coverage_problems(rows, ROOT))


def test_a_second_environment_keeps_the_same_id() -> None:
    rows = _rows()
    extra = {**rows[0], "Target environment": "Windows"}
    assert coverage_problems([*rows, extra], ROOT) == []
    extra["Action or path"] = "something else"
    assert any("describes another action" in p for p in coverage_problems([*rows, extra], ROOT))


def test_status_values_are_checked() -> None:
    rows = _rows()
    rows[0]["Workflow status"] = "Done"
    assert any("status 'Done'" in p for p in coverage_problems(rows, ROOT))
    rows[0]["Workflow status"] = "Blocked"
    rows[0]["Notes"] = ""
    assert any("prerequisite" in p for p in coverage_problems(rows, ROOT))


@pytest.mark.parametrize("status", ["Failed", "Partial"])
def test_an_unfinished_row_says_what_was_seen(status: str) -> None:
    rows = _rows()
    rows[0].update({"Workflow status": status, "Run evidence": "", "Notes": ""})
    assert any("evidence or notes" in p for p in coverage_problems(rows, ROOT))


@pytest.mark.parametrize(
    ("evidence", "message"),
    [
        ("", "needs a success"),
        (f"success (real): {REAL}", "needs a safety"),
        (f"success: {REAL}; safety (real): {REAL}", "cannot read"),
        (f"success (real): tests/no_such.py::test_x; safety (real): {REAL}", "no such file"),
        (f"success (real): {REAL}x; safety (real): {REAL}", "no such test"),
        (
            "success (real): tests/test_cache.py::TestDiskCache; "
            "safety (real): docs/testing/VM-RESULTS.md",
            "does not mention CLI-02",
        ),
    ],
    ids=["empty", "no-safety", "no-kind", "no-file", "no-test", "other-row"],
)
def test_a_passed_row_needs_both_cases_and_existing_evidence(evidence: str, message: str) -> None:
    problems = coverage_problems(_passed(**{"Run evidence": evidence}), ROOT)
    assert any(message in p for p in problems), problems


def test_a_passed_row_with_both_cases_is_accepted() -> None:
    evidence = f"success (simulated): {REAL}; safety (real): docs/testing/VM-RESULTS.md"
    assert coverage_problems(_passed(**{"Run evidence": evidence}), ROOT) == []


def test_read_coverage_keeps_every_column() -> None:
    with open(ROOT / "docs/testing/FEATURE-COVERAGE.csv", encoding="utf-8", newline="") as fh:
        header = next(csv.reader(fh))
    assert list(_rows()[0]) == header
