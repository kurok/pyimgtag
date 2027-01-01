"""Link tests to the rows of docs/testing/FEATURE-COVERAGE.csv.

A test in ``tests/workflows/``, or in one of the browser suites ``tests/e2e/``
and ``tests/local/``, names the row it covers::

    @pytest.mark.workflow("CLI-04", case="success", kind="real")

``case`` is ``success`` (the row's acceptance check) or ``safety`` (its failure
or safety check). ``kind`` is ``real``, or ``simulated`` when a stand-in (a fake
model server, a patched function) replaces something the row is about.

With ``PYIMGTAG_WORKFLOW_REPORT=FILE`` set, a pytest run writes the outcomes per
row as JSON without times, paths or tracebacks, so two runs of one tree give the
same bytes. The
hooks below are imported by ``tests/conftest.py``. docs/testing/LOCAL-TESTING.md
explains how to use this.
"""

from __future__ import annotations

import ast
import csv
import json
import os
import platform
import re
import sys
from pathlib import Path
from typing import Any

import pytest

CASES = ("success", "safety")
KINDS = ("real", "simulated")
STATUSES = ("Planned", "Passed", "Partial", "Failed", "Blocked")
IDS = tuple(
    f"{group}-{number:02}"
    for group, count in (("CLI", 42), ("WEB", 14), ("MCP", 14))
    for number in range(1, count + 1)
)
#: The worst outcome of several tests stands for all of them.
_WORST_FIRST = ("failed", "xfailed", "skipped", "passed")
_COVERAGE = "docs/testing/FEATURE-COVERAGE.csv"
_TESTS = ("tests/workflows/", "tests/e2e/", "tests/local/")
_EVIDENCE = re.compile(r"(success|safety) \((real|simulated)\): (\S+)")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "workflow(id, *, case, kind): the FEATURE-COVERAGE.csv row this test covers; "
        "case is success or safety, kind is real or simulated",
    )
    target = os.environ.get("PYIMGTAG_WORKFLOW_REPORT")
    if target and not hasattr(config, "workerinput"):
        path = config.invocation_params.dir / target
        # A run that dies must not leave the previous report behind.
        path.unlink(missing_ok=True)
        config.pluginmanager.register(_Report(path), "workflow-report")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    known: set[str] | None = None
    for item in items:
        for mark in item.iter_markers("workflow"):
            if known is None:
                known = {row["ID"] for row in read_coverage(config.rootpath)}
            problem = _marker_problem(item, mark, known)
            if problem:
                raise pytest.UsageError(f"{item.nodeid}: workflow marker: {problem}")
            # user_properties travel with the test report from xdist workers.
            item.user_properties.append(("workflow", [mark.args[0], mark.kwargs]))


def _marker_problem(item: pytest.Item, mark: pytest.Mark, known: set[str]) -> str | None:
    if len(mark.args) != 1 or set(mark.kwargs) != {"case", "kind"}:
        return "expected one ID, case= and kind="
    if mark.args[0] not in known:
        return f"{mark.args[0]} is not in {_COVERAGE}"
    if mark.kwargs["case"] not in CASES:
        return f"case must be one of {CASES}"
    if mark.kwargs["kind"] not in KINDS:
        return f"kind must be one of {KINDS}"
    if not item.nodeid.startswith(_TESTS):
        return f"marked tests live in one of {_TESTS}"
    return None


class _Report:
    """Collects outcomes in the main process and writes them at the end."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.tests: dict[tuple[str, str, str, str], dict[str, str]] = {}
        self.unattributed: set[str] = set()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        marks: list[Any] = [value for name, value in report.user_properties if name == "workflow"]
        outcome: str = "xfailed" if hasattr(report, "wasxfail") else report.outcome
        if not marks and outcome == "failed" and report.nodeid.startswith(_TESTS):
            # A crashed worker reports the test without its marker.
            self.unattributed.add(report.nodeid)
        if outcome == "passed" and report.when != "call":
            return  # a finished setup says nothing about the test
        for row, mark in marks:
            entry = {"test": report.nodeid, **mark, "outcome": outcome}
            if outcome == "skipped" and isinstance(report.longrepr, tuple):
                entry["reason"] = report.longrepr[2].removeprefix("Skipped: ")
            key = (row, report.nodeid, mark["case"], mark["kind"])
            # The teardown can still fail after a passed call: keep the worst.
            self.tests[key] = min(self.tests.get(key, entry), entry, key=_severity)

    def pytest_sessionfinish(self, exitstatus: int) -> None:
        rows: dict[str, Any] = {}
        for (row, *_), entry in sorted(self.tests.items()):
            rows.setdefault(row, {"tests": []})["tests"].append(entry)
        for row in rows.values():
            row["summary"] = _summary(row["tests"])
        document = {
            "schema": 1,
            "environment": {
                "platform": sys.platform,
                "python": ".".join(platform.python_version_tuple()[:2]),
            },
            "exit_status": int(exitstatus),
            "unattributed_failures": sorted(self.unattributed),
            "workflows": rows,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
        self.path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _severity(entry: dict[str, str]) -> int:
    return _WORST_FIRST.index(entry["outcome"])


def _summary(tests: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    summary: dict[str, dict[str, str]] = {}
    for kind in sorted({test["kind"] for test in tests}):
        summary[kind] = {}
        for case in CASES:
            found = [t for t in tests if t["kind"] == kind and t["case"] == case]
            summary[kind][case] = min(found, key=_severity)["outcome"] if found else "missing"
    return summary


def read_coverage(root: Path) -> list[dict[str, str]]:
    """Return the rows of the workflow checklist below *root*."""
    with open(root / _COVERAGE, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def coverage_problems(rows: list[dict[str, str]], root: Path) -> list[str]:
    """Return what is wrong with the checklist, one sentence each.

    Every ID is present, one row per ID and environment, statuses come from the
    allowed set, and a Passed row cites existing evidence for both cases as
    ``success (real): REF; safety (simulated): REF``. REF is a test whose
    workflow mark says the same (``tests/workflows/test_x.py::test_name``), or a
    heading in a document (``docs/testing/VM-RESULTS.md#docker-desktop``).
    """
    found = {row["ID"] for row in rows}
    problems = [f"missing {row_id}" for row_id in IDS if row_id not in found]
    first: dict[str, dict[str, str]] = {}
    environments: set[tuple[str, str]] = set()
    for row in rows:
        row_id, status = row["ID"], row["Workflow status"]
        if row_id not in IDS:
            problems.append(f"unknown ID {row_id}")
        original = first.setdefault(row_id, row)
        if original["Action or path"] != row["Action or path"]:
            problems.append(f"{row_id} describes another action in its second row")
        key = (row_id, row["Target environment"])
        if key in environments:
            problems.append(f"{row_id} repeats the environment {key[1]}")
        environments.add(key)
        if status not in STATUSES:
            problems.append(f"{row_id} has the status {status!r}, expected one of {STATUSES}")
        elif status == "Passed":
            problems += [f"{row_id} {p}" for p in _evidence_problems(row, root)]
        elif status == "Blocked" and not row["Notes"].strip():
            problems.append(f"{row_id} is Blocked, so Notes must name the missing prerequisite")
        elif status in ("Partial", "Failed") and not (row["Run evidence"] + row["Notes"]).strip():
            problems.append(f"{row_id} is {status} without evidence or notes")
    return problems


def _evidence_problems(row: dict[str, str], root: Path) -> list[str]:
    problems, cases = [], set()
    for part in filter(None, (p.strip() for p in row["Run evidence"].split(";"))):
        match = _EVIDENCE.fullmatch(part)
        if not match:
            problems.append(f"has evidence the checker cannot read: {part!r}")
            continue
        cases.add(match[1])
        problem = _reference_problem((row["ID"], match[1], match[2]), match[3], root)
        if problem:
            problems.append(f"cites {match[3]}: {problem}")
    problems += [f"is Passed but needs a {case} case" for case in CASES if case not in cases]
    return problems


def _reference_problem(mark: tuple[str, str, str], reference: str, root: Path) -> str | None:
    """Return why *reference* does not support *mark*, which is (ID, case, kind)."""
    file, _, target = reference.partition("#" if ".md" in reference else "::")
    path = (root / file).resolve()
    # Comparing with the resolved path refuses detours such as docs/../README.md.
    plain = path.is_relative_to(root.resolve()) and path.relative_to(root.resolve()).as_posix()
    is_document = file.startswith("docs/") and file.endswith(".md")
    if plain != file or not (is_document or (file.startswith(_TESTS) and file.endswith(".py"))):
        return f"must be a test in one of {_TESTS} or a document in docs/"
    if not path.is_file():
        return "no such file"
    if is_document:
        from tests.test_readme_links import _anchors

        found = target in _anchors(path.read_text(encoding="utf-8"))
        return None if found else "no heading has this anchor"
    marks = _marks_of_test(ast.parse(path.read_text(encoding="utf-8")), target.split("::"))
    if marks is None:
        return "no such test"
    return None if mark in marks else f"no workflow mark {mark} on this test"


def _marks_of_test(module: ast.Module, names: list[str]) -> set[tuple[Any, ...]] | None:
    """Return the workflow marks of the test, or None if there is no such test.

    *names* is the test function, after the classes around it. Marks come from
    decorators, from ``pytestmark`` and from parameters, also when these are in
    a list that has its own name in the module.
    """
    if not names[-1].startswith("test_"):
        return None
    assigned = dict(_assignments(module))
    sources = [assigned["pytestmark"]] if "pytestmark" in assigned else []
    scope: ast.Module | ast.ClassDef = module
    for depth, name in enumerate(names, 1):
        kinds = (ast.FunctionDef, ast.AsyncFunctionDef) if depth == len(names) else (ast.ClassDef,)
        found = [n for n in scope.body if isinstance(n, kinds) and n.name == name]
        if not found:
            return None
        node = found[-1]
        sources += node.decorator_list
        if isinstance(node, ast.ClassDef):
            sources += [value for key, value in _assignments(node) if key == "pytestmark"]
            scope = node
    marks: set[tuple[Any, ...]] = set()
    seen: set[str] = set()
    while sources:
        for node in ast.walk(sources.pop()):
            if isinstance(node, ast.Name) and node.id in assigned and node.id not in seen:
                seen.add(node.id)
                sources.append(assigned[node.id])
            elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "workflow":
                given = {k.arg: k.value for k in node.keywords}
                parts = [*node.args[:1], given.get("case"), given.get("kind")]
                marks.add(tuple(getattr(part, "value", None) for part in parts))
    return marks


def _assignments(scope: ast.Module | ast.ClassDef) -> list[tuple[str, ast.expr]]:
    """Return (name, value) for the plain assignments directly in *scope*."""
    return [
        (target.id, node.value)
        for node in scope.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    ]
