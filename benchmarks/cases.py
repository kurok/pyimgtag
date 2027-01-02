"""What is measured: hot functions, and the command stages around them.

A case builds its input once and then calls the product. ``result`` turns what
the call returned into plain data. Cases with the same ``parity`` key must give
the same data, whatever their backend. ``expect`` is a known fact about it.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from benchmarks import fixtures
from pyimgtag.commands.dedup import _handle_scan
from pyimgtag.commands.run import _compute_dedup_map
from pyimgtag.dedup import compute_phash, find_duplicate_groups
from pyimgtag.dedup_groups import group_by_phash
from pyimgtag.face.naming import match_clusters_to_references
from pyimgtag.progress_db import ProgressDB

Records = list[tuple[str, str]]


@dataclass
class Workload:
    """A prepared input and the call on it. The call must be repeatable."""

    call: Callable[[], Any]
    result: Callable[[Any], Any] = lambda out: out
    expect: Callable[[Any], bool] = lambda data: True
    counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Case:
    """One thing to measure. *build* gets an empty folder that it may fill."""

    suite: str
    name: str
    build: Callable[[Path], contextlib.AbstractContextManager[Workload]]
    backend: str = "current"

    @property
    def id(self) -> str:
        return f"{self.suite}/{self.name}[{self.backend}]"

    @property
    def parity(self) -> str:
        return f"{self.suite}/{self.name}"


# --- grouping backends --------------------------------------------------------

#: Every way to group hashes. Add a new implementation here: it is then measured
#: and compared with the others, and tests/test_benchmarks.py checks its results.
GROUPERS: dict[str, Callable[[Records, int], list[list[str]]]] = {
    "pairs": lambda rows, limit: sorted(sorted(g) for g in find_duplicate_groups(rows, limit)),
    "indexed": lambda rows, limit: [list(g.paths) for g in group_by_phash(rows, limit)],
}
#: ``pairs`` compares every pair, so it only gets small inputs.
PAIRS_LIMIT = 256


def _right_groups(rows: Records, shape: str, threshold: int, found: list[list[str]]) -> bool:
    """Compare *found* with the groups that the made-up rows are known to have."""
    paths = [path for path, _ in rows]
    if shape == "equal":
        return found == [paths]
    # Row 9, 19, 29... is 4 bits from the row before it.
    pairs = [paths[i - 1 : i + 1] for i in range(9, len(paths), 10)] if threshold >= 4 else []
    if threshold <= 5:
        return found == pairs
    # With 8 bits a few unrelated rows are alike too (about one pair in 100,000 rows), so
    # allow some extra members, but not rows that were put together without a reason.
    if sum(len(group) for group in found) > 2 * len(pairs) + 20:
        return False
    group_of = {path: number for number, group in enumerate(found) for path in group}
    return all(group_of.get(a, -1) == group_of.get(b, -2) for a, b in pairs)


def _group(backend: str, shape: str, count: int, threshold: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        rows = fixtures.phash_rows(shape, count)
        yield Workload(
            call=lambda: GROUPERS[backend](rows, threshold),
            expect=lambda data: _right_groups(rows, shape, threshold, data),
            counts={"hashes": count},
        )

    return Case("group", f"{shape}-{count}-t{threshold}", build, backend)


# --- command stages -----------------------------------------------------------


def _quiet(call: Callable[[], Any]) -> tuple[Any, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        return call(), out.getvalue()


def _run_dedup(count: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        files = fixtures.write_jpegs(folder, count, (512, 384))
        yield Workload(
            call=lambda: _quiet(lambda: _compute_dedup_map(files, 5))[0],
            result=lambda out: [
                sorted((Path(p).name, h) for p, h in out[0].items()),
                sorted(Path(p).name for p in out[1]),
            ],
            expect=lambda data: len(data[0]) == count and len(data[1]) == count // 8,
            counts={"photos": count},
        )

    return Case("run-dedup", f"jpeg-{count}", build)


def _hash_jpegs(count: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        files = fixtures.write_jpegs(folder, count, (2048, 1536))
        yield Workload(
            call=lambda: [compute_phash(path) for path in files],
            expect=lambda data: len(data) == count and all(data),
            counts={"photos": count},
        )

    return Case("hash", f"jpeg-3mp-{count}", build)


@contextlib.contextmanager
def _hashed_library(folder: Path, count: int) -> Iterator[ProgressDB]:
    photos = folder / "photos"
    photos.mkdir()
    with ProgressDB(folder / "progress.db") as db:
        fixtures.fill_hashed_photos(db, photos, count)
        yield db


def _plan(db: ProgressDB) -> list:
    return [
        [g["kind"], [Path(m["file_path"]).name for m in g["members"]]]
        for g in db.list_dedup_groups()
    ]


def _cached_scan(count: int, threshold: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        with _hashed_library(folder, count) as db:
            args = SimpleNamespace(db=folder / "progress.db", threshold=threshold, rehash=False)
            _quiet(lambda: _handle_scan(args))  # every timed scan replaces a plan
            yield Workload(
                call=lambda: _quiet(lambda: _handle_scan(args)),
                result=lambda out: [out[0], out[1].splitlines()[:2], _plan(db)],
                expect=lambda data: (
                    data[0] == 0
                    and data[1][0].startswith("Hashed 0 image(s)")
                    and len(data[2]) >= count // 10
                ),
                counts={"photos": count},
            )

    return Case("scan", f"cached-{count}-t{threshold}", build)


def _scan_read(count: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        with _hashed_library(folder, count) as db:
            yield Workload(
                call=lambda: list(db.all_phashes()),
                result=lambda rows: sorted((Path(row[0]).name, row[1]) for row in rows),
                expect=lambda data: len(data) == count,
                counts={"photos": count},
            )

    return Case("scan", f"read-hashes-{count}", build)


def _scan_write(count: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        with _hashed_library(folder, count) as db:
            rows = [(str(folder / "photos" / p), h) for p, h in _clustered(count)]
            plan = [(g.kind, list(g.paths)) for g in group_by_phash(rows, 5)]
            db.replace_unresolved_dedup_groups(plan, 5)  # every timed write replaces a plan
            yield Workload(
                call=lambda: db.replace_unresolved_dedup_groups(plan, 5),
                result=lambda _: _plan(db),
                expect=lambda data: len(data) == len(plan) == count // 10,
                counts={"photos": count, "groups": len(plan)},
            )

    return Case("scan", f"write-plan-{count}", build)


def _clustered(count: int) -> Records:
    return fixtures.phash_rows("clustered", count)


def _faces(people: int, references: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        with ProgressDB(folder / "progress.db") as db:
            known = fixtures.fill_faces(db, people, references)
            yield Workload(
                call=lambda: match_clusters_to_references(db, known),
                # The last digits of a distance may differ between ways to add it up.
                result=lambda out: [[m.person_id, m.name, round(m.distance, 9)] for m in out],
                expect=lambda data: len(data) > 0 and len({row[1] for row in data}) == references,
                counts={"people": people, "references": references},
            )

    return Case("faces", f"{people}-people-{references}-refs", build)


def _search(photos: int, allowed: int | None) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        with ProgressDB(folder / "progress.db") as db:
            query = fixtures.fill_embeddings(db, photos)
            paths = None if allowed is None else {f"p{i}" for i in range(allowed)}
            yield Workload(
                call=lambda: db.search_similar(query, allowed_paths=paths),
                result=lambda out: [[path, round(float(score), 5)] for path, score in out],
                expect=lambda data: data[0][0] == "p17" and len(data) == 20,
                counts={"photos": photos, "allowed": photos if allowed is None else allowed},
            )

    return Case("search", f"{photos}-photos-{'all' if allowed is None else allowed}", build)


def _events(count: int) -> Case:
    @contextlib.contextmanager
    def build(folder: Path) -> Iterator[Workload]:
        with ProgressDB(folder / "progress.db") as db:
            clusters = fixtures.event_clusters(count)
            db.reconcile_events(clusters)
            yield Workload(
                call=lambda: db.reconcile_events(clusters),
                result=lambda out: [
                    out,
                    [
                        [e["id"], e["name"], sorted(db.event_paths(e["id"]))]
                        for e in db.list_events()
                    ],
                ],
                expect=lambda data: (
                    data[0] == {"created": 0, "updated": count, "removed": 0}
                    and len(data[1]) == count
                ),
                counts={"events": count, "photos": count * 10},
            )

    return Case("events", f"repeat-{count}", build)


def _small() -> list[Case]:
    """Inputs on which a faster method for large ones may be slower."""
    return [
        *(_group(b, "clustered", n, 5) for n in (2, 16, 128, PAIRS_LIMIT) for b in GROUPERS),
        *(_group(b, "equal", 128, 5) for b in GROUPERS),
        _run_dedup(16),
        _cached_scan(100, 5),
        _faces(20, 2),
        _search(100, None),
        _search(100, 50),
        _events(10),
    ]


def quick_cases() -> list[Case]:
    """The small inputs and one of every other kind: seconds, for the tests."""
    return [
        *_small(),
        *(_group("indexed", "clustered", 1000, t) for t in (0, 5, 8)),
        _hash_jpegs(2),
        _scan_read(100),
        _scan_write(100),
    ]


def full_cases() -> list[Case]:
    """All sizes: some minutes."""
    large = [b for b in GROUPERS if b != "pairs"]
    sizes = (10_000, 50_000, 100_000)
    return [
        *_small(),
        *(_group(b, "clustered", n, t) for n in sizes for t in (0, 5, 8) for b in large),
        *(_group(b, "equal", n, t) for n in sizes for t in (0, 5, 8) for b in large),
        _hash_jpegs(16),
        _run_dedup(128),
        _run_dedup(256),
        _scan_read(50_000),
        _scan_write(50_000),
        *(_cached_scan(n, t) for n in (10_000, 50_000) for t in (5, 8)),
        _faces(1000, 25),
        _faces(1000, 250),
        *(_search(100_000, allowed) for allowed in (None, 100, 50_000)),
        _events(500),
        _events(2500),
    ]


def photo_folder_cases(folder: Path, limit: int) -> list[Case]:
    """Hash and group real photos. Only reads *folder*; no name or hash is reported."""
    from pyimgtag.scanner import scan_directory

    def hashing(_: Path) -> contextlib.AbstractContextManager[Workload]:
        files = scan_directory(folder)[:limit]
        return contextlib.nullcontext(
            Workload(
                call=lambda: [compute_phash(path) for path in files],
                result=lambda out: {"photos": len(out), "hashed": sum(h is not None for h in out)},
                counts={"photos": len(files)},
            )
        )

    def grouping(backend: str, threshold: int) -> Case:
        def build(_: Path) -> contextlib.AbstractContextManager[Workload]:
            files = scan_directory(folder)[:limit]
            # Numbers in place of names, so that the result says nothing about the photos.
            hashes = [h for p in files if (h := compute_phash(p)) is not None]
            rows = [(f"{i:07}", h) for i, h in enumerate(hashes)]
            return contextlib.nullcontext(
                Workload(
                    call=lambda: GROUPERS[backend](rows, threshold),
                    counts={"hashes": len(rows)},
                )
            )

        return Case("local", f"group-t{threshold}", build, backend)

    backends = [b for b in GROUPERS if b != "pairs"]
    return [
        Case("local", "hash", hashing),
        *(grouping(b, t) for t in (5, 8) for b in backends),
    ]
