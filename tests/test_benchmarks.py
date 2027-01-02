"""The benchmark command: right results on every backend, and honest reports. No timing here."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from benchmarks import __main__ as command
from benchmarks import cases, fixtures, report, runner

QUICK = cases.quick_cases()


def _rows(seed: int, count: int) -> list[tuple[str, str]]:
    """Chains, repeats and strangers, so that groups of every kind come up."""
    rng = random.Random(seed)
    values: list[int] = []
    for _ in range(count):
        kind = rng.random()
        if not values or kind < 0.3:
            values.append(rng.getrandbits(64))
        elif kind < 0.45:
            values.append(rng.choice(values))
        else:
            flips = sum(1 << bit for bit in rng.sample(range(64), rng.randint(1, 10)))
            values.append(rng.choice(values) ^ flips)
    return [(f"{i:03}.jpg", f"{value:016x}") for i, value in enumerate(values)]


@pytest.mark.parametrize("backend", sorted(set(cases.GROUPERS) - {"pairs"}))
@pytest.mark.parametrize("threshold", [0, 1, 5, 8, 12])
def test_every_grouper_agrees_with_comparing_all_pairs(backend: str, threshold: int) -> None:
    for seed in range(6):
        rows = _rows(seed, 60)
        expected = cases.GROUPERS["pairs"](rows, threshold)
        assert expected
        assert cases.GROUPERS[backend](rows, threshold) == expected


@pytest.mark.parametrize("case", QUICK, ids=lambda c: c.id)
def test_a_case_gives_the_expected_result_each_time(
    case: cases.Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "MIN_SAMPLE_SECONDS", 0.0)
    row = runner.measure(case, samples=1)
    assert row["id"] == case.id
    assert row["counts"]
    assert len(row["samples_ms"]) == 1


def test_case_ids_are_unique_and_the_full_run_has_the_sizes_of_the_roadmap() -> None:
    for found in (QUICK, cases.full_cases()):
        ids = [c.id for c in found]
        assert len(ids) == len(set(ids))
    for count in (10_000, 50_000, 100_000):
        for name in (*(f"clustered-{count}-t{t}" for t in (0, 5, 8)), f"equal-{count}-t5"):
            assert f"group/{name}[indexed]" in ids


def test_fixtures_are_the_same_each_time() -> None:
    text = json.dumps(fixtures.phash_rows("clustered", 1000))
    assert text == json.dumps(fixtures.phash_rows("clustered", 1000))
    digest = hashlib.sha256(text.encode()).hexdigest()
    assert digest.startswith("c01fdf584369dac3"), "old reports cannot be compared with new ones"


@pytest.mark.parametrize("name", ["clustered-128-t5", "clustered-1000-t8", "equal-128-t5"])
@pytest.mark.parametrize("fault", ["nothing", "other members", "one group of all"])
def test_a_wrong_result_is_an_error(name: str, fault: str, monkeypatch: pytest.MonkeyPatch) -> None:
    right = cases.GROUPERS["indexed"]

    def wrong(rows: cases.Records, threshold: int) -> list[list[str]]:
        groups = right(rows, threshold)
        groups[0][0] = rows[1][0]  # as many groups of the same size
        everything = [sorted(path for path, _ in rows[:-1])]
        return {"nothing": [], "other members": groups}.get(fault, everything)

    monkeypatch.setitem(cases.GROUPERS, "indexed", wrong)
    case = next(c for c in QUICK if c.id == f"group/{name}[indexed]")
    with pytest.raises(runner.CheckFailed, match="not the expected one"):
        runner.measure(case, samples=1)


def test_backends_that_disagree_are_reported() -> None:
    rows = [
        {"parity": "group/a", "backend": "one", "result": "x"},
        {"parity": "group/a", "backend": "two", "result": "y"},
        {"parity": "group/b", "backend": "one", "result": "x"},
        {"parity": "group/b", "backend": "two", "result": "x"},
    ]
    assert runner.parity_problems(rows) == ["group/a: one gives x, two gives y"]


def _run(tmp_path: Path, *args: str) -> tuple[int, dict]:
    target = tmp_path / "report.json"
    code = command.main([*args, "--samples", "1", "--json", str(target)])
    return code, json.loads(target.read_text("utf-8"))


def test_the_command_measures_both_backends_and_compares(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    only = ["--quick", "group/clustered-16-t5"]
    code, first = _run(tmp_path, *only)
    assert code == 0
    assert [r["backend"] for r in first["results"]] == ["pairs", "indexed"]
    assert len({r["result"] for r in first["results"]}) == 1
    assert first["environment"]["python"] and first["environment"]["packages"]["numpy"]

    old = tmp_path / "old.json"
    old.write_text(json.dumps(first), "utf-8")
    code, second = _run(tmp_path, *only, "--backend", "indexed", "--compare", str(old))
    assert code == 0
    assert [r["backend"] for r in second["results"]] == ["indexed"]
    shown = capsys.readouterr().out
    assert "| Case | Before | After |" in shown
    assert "**different**" not in shown


def test_real_photos_are_only_read_and_only_totals_are_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    photos = tmp_path / "private-holiday"
    photos.mkdir()
    fixtures.write_jpegs(photos, 9, (64, 48))
    (photos / "broken.jpg").write_bytes(b"no picture")
    before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in photos.iterdir()}

    code, found = _run(tmp_path, "--photos", str(photos))

    assert code == 0
    assert {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in photos.iterdir()} == before
    assert [r["counts"] for r in found["results"]] == [{"photos": 10}, {"hashes": 9}, {"hashes": 9}]
    captured = capsys.readouterr()
    for text in (json.dumps(found), captured.out, captured.err):
        assert "holiday" not in text
        assert "00000" not in text


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        ([50, 51, 52], "faster"),
        ([150, 151, 152], "slower"),
        ([103, 104, 105], "no clear change"),
        ([99, 150, 151], "no clear change"),
    ],
)
def test_noise_is_not_called_a_change(samples: list[int], expected: str) -> None:
    def row(times: list[int]) -> dict:
        return {"median_ms": times[1], "min_ms": times[0], "max_ms": times[2]}

    assert report.verdict(row([98, 100, 102]), row(samples)) == expected


def test_a_changed_result_stands_out_in_a_comparison() -> None:
    row = {"id": "a", "median_ms": 1.0, "min_ms": 1.0, "max_ms": 1.0, "result": "x", "counts": {}}
    table = report.comparison_table({"results": [row]}, {"results": [{**row, "result": "y"}]})
    assert "**different**" in table[-1]


def test_other_input_is_not_compared() -> None:
    row = {"id": "a", "median_ms": 1.0, "min_ms": 1.0, "max_ms": 1.0, "result": "x"}
    table = report.comparison_table(
        {"results": [{**row, "counts": {"photos": 1}}]},
        {"results": [{**row, "counts": {"photos": 2}}]},
    )
    assert "other input" in table[-1]


@pytest.mark.parametrize("content", [None, "no json", "[]", '{"schema": 0}'])
def test_a_bad_report_to_compare_with_is_a_wrong_option(
    content: str | None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "old.json"
    if content is not None:
        target.write_text(content, "utf-8")
    with pytest.raises(SystemExit) as stopped:
        command.main(["--quick", "--compare", str(target)])
    assert stopped.value.code == 2
    assert "--compare" in capsys.readouterr().err


def test_photos_in_other_groups_of_the_same_size_give_another_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixtures.write_jpegs(tmp_path, 16, (64, 48))
    monkeypatch.setattr(runner, "MIN_SAMPLE_SECONDS", 0.0)
    case = next(
        c for c in cases.photo_folder_cases(tmp_path, 100) if c.suite == "local" and "t5" in c.id
    )
    results = []
    for groups in ([["0000006", "0000007"]], [["0000001", "0000002"]]):
        monkeypatch.setitem(cases.GROUPERS, case.backend, lambda rows, threshold, g=groups: g)
        results.append(runner.measure(case, samples=1)["result"])
    assert results[0] != results[1]
