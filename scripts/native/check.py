"""Check pyimgtag against the real Apple Photos, Trash, Vision and launchd.

Run it in the disposable guest, never on a Mac that somebody uses::

    python scripts/native/check.py --list
    python scripts/native/check.py --out results.json write-back albums edit

The tagging model is the fake server of the test suite. Everything else is real.
docs/testing/LOCAL-TESTING.md names what each scenario needs in the guest.
Exit code: 0 when every claim holds, 1 when one does not, 2 on any other
machine, 3 when a scenario could not run because the guest lacks something.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import traceback
from pathlib import Path

import guest
import photos_checks
import system_checks

SCENARIOS = {
    scenario.name: scenario for scenario in (*photos_checks.SCENARIOS, *system_checks.SCENARIOS)
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenario", nargs="*", choices=[[], *SCENARIOS])
    parser.add_argument("--list", action="store_true", help="name the scenarios and their rows")
    parser.add_argument("--out", type=Path, help="write the findings as JSON")
    args = parser.parse_args()
    if args.list:
        for scenario in SCENARIOS.values():
            print(f"{scenario.name:<18} {', '.join(scenario.rows):<18} {scenario.about}")
        return 0
    guest.require_guest()

    results: dict[str, dict[str, object]] = {}
    for name in args.scenario:
        print(f"{name}", flush=True)
        scenario, checks = SCENARIOS[name], guest.Checks()
        status = "passed"
        before = guest.originals()
        try:
            with tempfile.TemporaryDirectory(prefix=f"pyimgtag-{name}-") as folder:
                scenario.run(Path(folder).resolve(), checks)
        except guest.Blocked as exc:
            print(f"  blocked: {exc}")
            status = "blocked"
            checks.found.append({"claim": "the guest has what it needs", "needs": str(exc)})
        except Exception:  # noqa: BLE001 — the other scenarios still run
            checks("the scenario ran to its end", False, traceback.format_exc())
        after = guest.originals()
        changed = sorted(name for name, digest in before.items() if after.get(name) != digest)
        checks("no original in the library changed or went away", not changed, changed)
        if not all(entry.get("holds", True) for entry in checks.found):
            status = "failed"
        results[name] = {"rows": scenario.rows, "status": status, "checks": checks.found}
    if args.out:
        document = {"schema": 1, "versions": guest.versions(), "scenarios": results}
        text = json.dumps(document, indent=2, ensure_ascii=False)
        args.out.write_text(text + "\n", encoding="utf-8")
    statuses = {result["status"] for result in results.values()}
    print("\n" + "\n".join(f"{name}: {result['status']}" for name, result in results.items()))
    return 1 if "failed" in statuses else 3 if "blocked" in statuses else 0


if __name__ == "__main__":
    sys.exit(main())
