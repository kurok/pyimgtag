"""Turn results into Markdown, alone or next to an earlier run."""

from __future__ import annotations

#: Smaller differences are not called faster or slower.
NOTABLE = 0.20


def _ms(value: float) -> str:
    return f"{value:,.3f}" if value < 10 else f"{value:,.1f}"


def _mb(value: int | None) -> str:
    return "-" if value is None else f"{value / 1e6:,.0f}"


def environment_lines(env: dict) -> list[str]:
    """One line on the code and one on the machine."""
    changed = " with local changes" if env["source_changed"] else ""
    memory = f"{env['memory_gb']} GB, " if env["memory_gb"] else ""
    packages = ", ".join(f"{k} {v}" for k, v in env["packages"].items() if v)
    return [
        f"pyimgtag {(env['revision'] or 'unknown revision')[:12]}{changed}",
        f"{env['processor']}, {env['cores']} cores, {memory}{env['machine']}, "
        f"{env['system']} {env['release']}, load {env['load_average']}, Python {env['python']}, "
        f"SQLite {env['sqlite']}, {packages}",
    ]


def results_table(results: list[dict]) -> list[str]:
    """Times in ms for one call, memory in MB."""
    lines = [
        "| Case | First call | Median | Min to max | Peak memory | Before the call |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r['id']} | {_ms(r['first_ms'])} | {_ms(r['median_ms'])} "
            f"| {_ms(r['min_ms'])} to {_ms(r['max_ms'])} "
            f"| {_mb(r['peak_rss_bytes'])} | {_mb(r['rss_before_bytes'])} |"
        )
    return lines


def verdict(before: dict, after: dict) -> str:
    """``faster`` or ``slower`` only when the samples of the two runs do not overlap."""
    change = after["median_ms"] / before["median_ms"] - 1
    if change <= -NOTABLE and after["max_ms"] < before["min_ms"]:
        return "faster"
    if change >= NOTABLE and after["min_ms"] > before["max_ms"]:
        return "slower"
    return "no clear change"


def comparison_table(before: dict, after: dict) -> list[str]:
    """Both reports case by case, slower ones first."""
    old = {r["id"]: r for r in before["results"]}
    rows = []
    for new in after["results"]:
        was = old.get(new["id"])
        if was is None:
            rows.append(
                (1, 0.0, f"| {new['id']} | - | {_ms(new['median_ms'])} | - | new case | - |")
            )
            continue
        if was["counts"] != new["counts"]:
            text = f"| {new['id']} | - | {_ms(new['median_ms'])} | - | other input | - |"
            rows.append((1, 0.0, text))
            continue
        kind = verdict(was, new)
        ratio = new["median_ms"] / was["median_ms"]
        same = "same" if was["result"] == new["result"] else "**different**"
        rows.append(
            (
                {"slower": 0, "faster": 2}.get(kind, 1),
                -ratio,
                f"| {new['id']} | {_ms(was['median_ms'])} | {_ms(new['median_ms'])} "
                f"| {ratio:.2f} | {kind} | {same} |",
            )
        )
    lines = [
        "| Case | Before | After | After / before | Verdict | Result |",
        "|---|---:|---:|---:|---|---|",
    ]
    return lines + [text for _, _, text in sorted(rows)]


def environment_differences(before: dict, after: dict) -> list[str]:
    """What else changed between the runs, other than the code and the load."""
    ignored = ("revision", "source_changed", "load_average")
    return [
        f"{key}: {before[key]} then {after[key]}"
        for key in after
        if key not in ignored and before.get(key) != after[key]
    ]
