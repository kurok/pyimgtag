"""``python -m benchmarks``: see docs/benchmarks.md."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from benchmarks import cases, report, runner

SCHEMA = 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks",
        description="Time duplicate grouping, search, face matching and events on made-up data.",
    )
    parser.add_argument("only", nargs="*", help="Run only cases whose ID contains one of these")
    parser.add_argument("--quick", action="store_true", help="Small inputs only, in seconds")
    parser.add_argument(
        "--backend",
        action="append",
        choices=sorted({*cases.GROUPERS, "current"}),
        help="Run only this implementation (repeatable; default: all)",
    )
    parser.add_argument("--samples", type=int, default=5, help="Warm samples (default: 5)")
    parser.add_argument("--json", type=Path, metavar="FILE", help="Write the report to FILE")
    parser.add_argument("--compare", type=Path, metavar="FILE", help="Compare with this report")
    parser.add_argument("--list", action="store_true", help="Print the case IDs and stop")
    parser.add_argument(
        "--photos",
        type=Path,
        metavar="DIR",
        help="Hash and group the photos in DIR instead. Reads them only, reports totals only",
    )
    parser.add_argument("--limit", type=int, default=1000, help="Most photos to use from --photos")
    parser.add_argument("--worker", metavar="ID", help=argparse.SUPPRESS)
    return parser


def _select(args: argparse.Namespace) -> list[cases.Case]:
    if args.photos:
        found = cases.photo_folder_cases(args.photos.expanduser().resolve(), args.limit)
    else:
        found = cases.quick_cases() if args.quick else cases.full_cases()
    return [
        c
        for c in found
        if (not args.only or any(text in c.id for text in args.only))
        and (not args.backend or c.backend in args.backend)
    ]


def main(argv: list[str] | None = None) -> int:
    """Run the command. 0 is fine, 1 a wrong result, 2 a wrong argument."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.samples < 1 or args.limit < 1:
        parser.error("--samples and --limit must be at least 1")
    if args.photos and not args.photos.expanduser().is_dir():
        parser.error("--photos must be a folder")

    if args.worker:
        args.only = []
        args.backend = None
        case = next(c for c in _select(args) if c.id == args.worker)
        print(json.dumps(runner.measure(case, args.samples)))
        return 0

    selected = _select(args)
    if not selected:
        parser.error("no case matches; see --list")
    if args.list:
        print("\n".join(c.id for c in selected))
        return 0
    before = None
    if args.compare:
        try:
            before = json.loads(args.compare.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            parser.error(f"--compare: cannot read {args.compare}: {exc}")
        if not isinstance(before, dict) or before.get("schema") != SCHEMA:
            parser.error(f"--compare: {args.compare} is not a report of this version")

    extra = ["--quick"] if args.quick else []
    if args.photos:
        extra = ["--photos", str(args.photos.expanduser().resolve()), "--limit", str(args.limit)]
    found = {"schema": SCHEMA, "environment": runner.environment(), "results": []}
    problems = []
    for number, case in enumerate(selected, 1):
        print(f"[{number}/{len(selected)}] {case.id}", file=sys.stderr, flush=True)
        try:
            found["results"].append(runner.measure_in_process(case, args.samples, extra))
        except runner.CheckFailed as exc:
            problems.append(str(exc))
    problems += runner.parity_problems(found["results"])

    lines = [*report.environment_lines(found["environment"]), ""]
    lines += report.results_table(found["results"])
    if before:
        lines += ["", "Before: " + report.environment_lines(before["environment"])[0], ""]
        lines += report.comparison_table(before, found)
        for text in report.environment_differences(before["environment"], found["environment"]):
            lines.append(f"\nNot the same in both runs: {text}")
    print("\n".join(lines))
    if args.json:
        args.json.write_text(json.dumps(found, indent=1) + "\n", "utf-8")
    for text in problems:
        print(f"WRONG RESULT: {text}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
