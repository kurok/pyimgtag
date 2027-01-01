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
        (".", '"CLI-01", case="success", kind="real"', "marked tests live in"),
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


@pytest.mark.parametrize("directory", ["workflows", "e2e", "local"])
def test_browser_suites_can_use_the_marker(project: Path, directory: str) -> None:
    package = project / "tests" / directory
    package.mkdir(exist_ok=True)
    (package / "__init__.py").write_text("", "utf-8")
    (package / "test_page.py").write_text(
        'import pytest\n\n@pytest.mark.workflow("WEB-01", case="success", kind="real")\n'
        "def test_page():\n    pass\n",
        "utf-8",
    )
    result = run_pytest(project, "-n0", f"tests/{directory}", report="r.json")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((project / "r.json").read_text("utf-8"))
    assert report["workflows"]["WEB-01"]["summary"] == {
        "real": {"success": "passed", "safety": "missing"}
    }


# FEATURE-COVERAGE.csv


def test_the_checklist_is_consistent() -> None:
    assert coverage_problems(read_coverage(ROOT), ROOT) == []


def _rows() -> list[dict[str, str]]:
    return read_coverage(ROOT)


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


EVIDENCE_TESTS = """\
import pytest

CASES = [
    pytest.param(1, marks=pytest.mark.workflow("CLI-02", case="safety", kind="simulated")),
    pytest.param(2, marks=[pytest.mark.workflow("CLI-03", case="safety", kind="real")]),
]

def helper():
    pass

def test_unmarked():
    pass

@pytest.mark.workflow("CLI-02", case="success", kind="real")
def test_good():
    pass

@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
async def test_fake():
    pass

@pytest.mark.workflow("CLI-03", case="safety", kind="real")
def test_other_row():
    pass

@pytest.mark.parametrize("n", CASES)
def test_params(n):
    pass

@pytest.mark.parametrize(
    "n", [pytest.param(1, marks=pytest.mark.workflow("CLI-02", case="safety", kind="real"))]
)
def test_inline_params(n):
    pass

@pytest.mark.workflow("CLI-02", case="safety", kind="real")
class TestDecorated:
    def test_inside(self):
        pass

class TestAssigned:
    pytestmark = [pytest.mark.workflow("CLI-02", case="safety", kind="real")]

    def test_inside(self):
        pass
"""


@pytest.fixture
def evidence_root(tmp_path: Path) -> Path:
    files = {
        "tests/workflows/test_a.py": EVIDENCE_TESTS,
        "tests/workflows/test_module.py": "import pytest\n\n"
        'pytestmark = pytest.mark.workflow("CLI-02", case="safety", kind="real")\n\n'
        "def test_m():\n    pass\n",
        "tests/e2e/test_page.py": EVIDENCE_TESTS,
        "tests/local/test_shot.py": EVIDENCE_TESTS,
        "tests/test_unit.py": EVIDENCE_TESTS,
        "docs/testing/RESULTS.md": "# Results\n\n## Docker Desktop\n\n```\n## In code\n```\n",
        "README.md": "## Docker Desktop\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, "utf-8")
    return tmp_path


def _check(root: Path, evidence: str) -> list[str]:
    """Return the problems of a Passed CLI-02 row that cites *evidence*."""
    rows = _rows()
    for row in rows:
        row["Workflow status"] = "Planned"
    rows[1].update({"Workflow status": "Passed", "Run evidence": evidence})
    return coverage_problems(rows, root)


GOOD = "success (real): tests/workflows/test_a.py::test_good"
DOC = "safety (real): docs/testing/RESULTS.md#docker-desktop"


@pytest.mark.parametrize(
    "safety",
    [
        DOC,
        "safety (real): tests/workflows/test_a.py::TestDecorated::test_inside",
        "safety (real): tests/workflows/test_a.py::TestAssigned::test_inside",
        "safety (real): tests/workflows/test_a.py::test_inline_params",
        "safety (simulated): tests/workflows/test_a.py::test_params",
        "safety (real): tests/workflows/test_module.py::test_m",
        "safety (real): tests/e2e/test_page.py::TestDecorated::test_inside",
        "safety (real): tests/local/test_shot.py::TestDecorated::test_inside",
    ],
)
def test_matching_evidence_is_accepted(evidence_root: Path, safety: str) -> None:
    assert _check(evidence_root, f"{GOOD}; {safety}") == []


@pytest.mark.parametrize(
    ("evidence", "message"),
    [
        ("", "needs a success"),
        (GOOD, "needs a safety"),
        (f"success: tests/workflows/test_a.py::test_good; {DOC}", "cannot read"),
        (f"{GOOD}; safety (real): tests/workflows/test_a.py::test_good", "no workflow mark"),
        (f"{GOOD}; safety (real): tests/workflows/test_a.py::test_other_row", "no workflow mark"),
        (
            f"{GOOD}; safety (simulated): tests/workflows/test_a.py::test_inline_params",
            "no workflow",
        ),
        (f"success (real): tests/workflows/test_a.py::test_fake; {DOC}", "no workflow mark"),
        (f"success (real): tests/workflows/test_a.py::test_unmarked; {DOC}", "no workflow mark"),
        (f"success (real): tests/workflows/test_a.py::helper; {DOC}", "no such test"),
        (f"success (real): tests/workflows/test_a.py::test_goo; {DOC}", "no such test"),
        (f"success (real): tests/workflows/test_a.py::test_inside; {DOC}", "no such test"),
        (f"success (real): tests/workflows/test_a.py; {DOC}", "no such test"),
        (f"success (real): tests/workflows/test_b.py::test_good; {DOC}", "no such file"),
        (f"success (real): tests/test_unit.py::test_good; {DOC}", "must be a test in"),
        (f"success (real): tests/workflows/../test_unit.py::test_good; {DOC}", "must be a test in"),
        (f"{GOOD}; safety (real): README.md#docker-desktop", "must be a test in"),
        (f"{GOOD}; safety (real): docs/../README.md#docker-desktop", "must be a test in"),
        (f"{GOOD}; safety (real): docs/testing/RESULTS.md", "no heading"),
        (f"{GOOD}; safety (real): docs/testing/RESULTS.md#nowhere", "no heading"),
        (f"{GOOD}; safety (real): docs/testing/RESULTS.md#in-code", "no heading"),
        (f"{GOOD}; safety (real): docs/testing/NONE.md#docker-desktop", "no such file"),
    ],
)
def test_contradicting_evidence_is_rejected(
    evidence_root: Path, evidence: str, message: str
) -> None:
    problems = _check(evidence_root, evidence)
    assert any(message in p for p in problems), problems


def test_read_coverage_keeps_every_column() -> None:
    with open(ROOT / "docs/testing/FEATURE-COVERAGE.csv", encoding="utf-8", newline="") as fh:
        header = next(csv.reader(fh))
    assert list(_rows()[0]) == header
