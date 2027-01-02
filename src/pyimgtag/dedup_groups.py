"""Library-wide duplicate / burst grouping and best-pick ranking.

Two independent pieces live here, both pure functions over plain data so
they can be unit-tested without touching SQLite or the filesystem:

**Grouping** (:func:`group_by_phash`) turns ``(file_path, phash)`` records
into connected components of visually similar photos. A naive pairwise
sweep is O(n²) — 100 k rows would be five billion comparisons — so
candidates are found with *multi-index hashing* instead: the 64-bit hash is
split into ``b`` bands (chosen per library size and threshold by a small cost
model), each indexed in its own bucket table. Pigeonhole guarantees recall: a
pair within ``threshold`` bits differs in at most ``threshold`` bit positions
spread over ``b`` bands, so at least one band differs by at most
``threshold // b`` bits — and every bucket within that radius of each band
value is probed. Every candidate pair is still verified
with a real Hamming distance, so there are no false positives either.
Matches are merged with union-find, which gives the transitive closure for
free.

**Ranking** (:func:`rank_candidates`) orders the members of a group so the
first one is the copy worth keeping. The default order is documented in
:data:`DEFAULT_PREFER` and every criterion is a separate, individually
testable key function; ``--prefer`` reorders them.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from math import comb
from pathlib import Path, PurePath

from pyimgtag.db.dedup_db import ACTION_MOVE, ACTION_TAG, ACTION_TRASH
from pyimgtag.raw_converter import RAW_EXTENSIONS as _RAW_DOT_EXTENSIONS

#: Default Hamming distance for ``pyimgtag dedup scan`` (matches ``run --dedup-threshold``).
DEFAULT_THRESHOLD = 5

#: Groups whose members are all within this distance are exact-ish duplicates;
#: anything looser is a burst (a sequence of similar but distinct frames).
DUPLICATE_MAX_DISTANCE = 5

KIND_DUPLICATE = "duplicate"
KIND_BURST = "burst"

# Computing the max pairwise distance of a group is O(m²) in its distinct
# hashes. Groups bigger than this are labelled from the scan threshold alone
# rather than paying for the full matrix.
_MAX_PAIRWISE_HASHES = 64

#: RAW extensions preferred over every rendered format when picking the keeper.
RAW_EXTENSIONS: frozenset[str] = frozenset(ext.lstrip(".") for ext in _RAW_DOT_EXTENSIONS)

# Lower rank == more preferred.
_FORMAT_RANK: dict[str, int] = {
    **{ext: 0 for ext in RAW_EXTENSIONS},
    "heic": 1,
    "heif": 1,
    "jpg": 2,
    "jpeg": 2,
    "tif": 3,
    "tiff": 3,
    "png": 4,
}
_FORMAT_FALLBACK_RANK = 5

#: Ranking criteria, in their default priority order.
DEFAULT_PREFER: tuple[str, ...] = ("score", "resolution", "size", "format", "mtime")

#: Alias kept for readability at call sites that validate user input.
CRITERIA: tuple[str, ...] = DEFAULT_PREFER


@dataclass(frozen=True)
class GroupCandidate:
    """One connected component produced by :func:`group_by_phash`."""

    kind: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class PhotoCandidate:
    """The facts :func:`rank_candidates` needs about one photo in a group."""

    file_path: str
    judge_score: float | None = None
    width: int | None = None
    height: int | None = None
    file_size: int | None = None
    file_mtime: float | None = None


def format_rank(file_path: str) -> int:
    """Return the format-preference rank of *file_path* (lower is better).

    RAW (0) beats HEIC/HEIF (1) beats JPEG (2) beats TIFF (3) beats PNG (4);
    anything else ranks last.
    """
    ext = PurePath(file_path).suffix.lstrip(".").lower()
    return _FORMAT_RANK.get(ext, _FORMAT_FALLBACK_RANK)


# Each key function returns a value where *smaller is better*, so a plain
# ascending sort over the tuple of active criteria yields the ranking.
_CRITERION_KEYS: dict[str, Callable[[PhotoCandidate], float]] = {
    # A missing judge score sorts as -1, i.e. below every real 1-10 score.
    "score": lambda c: -(c.judge_score if c.judge_score is not None else -1.0),
    "resolution": lambda c: -float((c.width or 0) * (c.height or 0)),
    "size": lambda c: -float(c.file_size or 0),
    "format": lambda c: float(format_rank(c.file_path)),
    # Oldest capture/modification time wins.
    "mtime": lambda c: c.file_mtime if c.file_mtime is not None else float("inf"),
}


def parse_prefer(value: str | None) -> tuple[str, ...]:
    """Parse a ``--prefer`` comma list into a full criteria order.

    The named criteria take priority in the order given; every criterion the
    caller did not name is appended afterwards in its default order, so the
    ranking is always total.

    Args:
        value: Comma-separated criteria names, or ``None``/empty for the default.

    Returns:
        The full criteria order, always a permutation of :data:`DEFAULT_PREFER`.

    Raises:
        ValueError: If a name is unknown or repeated.
    """
    if not value or not value.strip():
        return DEFAULT_PREFER
    names = [part.strip().lower() for part in value.split(",") if part.strip()]
    if not names:
        raise ValueError("--prefer needs at least one criterion")
    seen: set[str] = set()
    for name in names:
        if name not in CRITERIA:
            raise ValueError(
                f"unknown ranking criterion {name!r} (choose from: {', '.join(CRITERIA)})"
            )
        if name in seen:
            raise ValueError(f"duplicate ranking criterion {name!r}")
        seen.add(name)
    return tuple(names) + tuple(c for c in DEFAULT_PREFER if c not in seen)


def _order(prefer: Sequence[str] | None) -> tuple[str, ...]:
    if prefer is None:
        return DEFAULT_PREFER
    order = tuple(prefer)
    unknown = [name for name in order if name not in _CRITERION_KEYS]
    if unknown:
        raise ValueError(f"unknown ranking criterion {unknown[0]!r}")
    return order


def rank_candidates(
    candidates: Iterable[PhotoCandidate],
    prefer: Sequence[str] | None = None,
) -> list[PhotoCandidate]:
    """Return *candidates* ordered best-first.

    Args:
        candidates: Photos belonging to one duplicate group.
        prefer: Criteria order; defaults to :data:`DEFAULT_PREFER`. Use
            :func:`parse_prefer` to build one from a ``--prefer`` string.

    Returns:
        A new list, best pick first. The file path is the final tie-break, so
        the order is fully deterministic.

    Raises:
        ValueError: If *prefer* names an unknown criterion.
    """
    order = _order(prefer)
    keys = [_CRITERION_KEYS[name] for name in order]
    return sorted(
        candidates,
        key=lambda c: (tuple(key(c) for key in keys), c.file_path),
    )


def best_pick(
    candidates: Iterable[PhotoCandidate],
    prefer: Sequence[str] | None = None,
) -> PhotoCandidate | None:
    """Return the copy worth keeping, or ``None`` for an empty group."""
    ranked = rank_candidates(candidates, prefer)
    return ranked[0] if ranked else None


def best_pick_reasons(
    candidates: Iterable[PhotoCandidate],
    prefer: Sequence[str] | None = None,
) -> list[str]:
    """Return the criteria on which the best pick beats *every* other member.

    These are the badges the ``/dedup`` page shows next to the highlighted
    keeper ("resolution", "size", …). A criterion where the winner merely ties
    is not a reason, so a group of identical copies yields an empty list.
    """
    order = _order(prefer)
    ranked = rank_candidates(candidates, order)
    if len(ranked) < 2:
        return []
    winner, others = ranked[0], ranked[1:]
    return [
        name
        for name in order
        if all(_CRITERION_KEYS[name](winner) < _CRITERION_KEYS[name](other) for other in others)
    ]


def is_photos_library_path(file_path: str) -> bool:
    """Return True if *file_path* points inside an Apple Photos library bundle.

    Originals managed by Photos are never touched on disk — moving or trashing
    one corrupts the library — so the resolve flow only ever records a keyword
    action for these rows.
    """
    return ".photoslibrary" in file_path.replace("\\", "/").lower()


def quarantine_destination(file_path: str, dest_dir: str) -> Path:
    """Map a source path into the quarantine directory, preserving structure.

    ``/a/b/c.jpg`` with ``dest_dir=/q`` becomes ``/q/a/b/c.jpg``; the
    filesystem root (or the Windows drive) and any ``..`` traversal segments
    are dropped/normalized so the result always stays inside *dest_dir*.
    """
    norm = os.path.normpath(file_path)
    src = Path(norm)
    # ``anchor`` covers "/" on POSIX and "C:\\", "\\" or "\\\\server\\share\\" on
    # Windows; dropping it and stripping any leading ".." parts keeps the result
    # strictly inside *dest_dir*.
    rel = src.relative_to(src.anchor) if src.anchor else src
    safe_parts = [part for part in rel.parts if part not in ("", ".", "..")]
    return Path(dest_dir).expanduser().joinpath(*safe_parts)


def action_never_completed(member: dict) -> bool:
    """True for a recorded move/trash whose original is still in its place.

    Moves and trashes are recorded *before* they run, and a move removes the
    original only as its very last step, so an original that still exists
    means the action never finished, whatever is at the destination (an
    interrupted cross-device copy can leave a partial file there). A different
    photo that took the name after a finished move is not that original, also
    when the destination is out of sight.
    """
    if member.get("action") not in (ACTION_MOVE, ACTION_TRASH):
        return False
    if not Path(member["file_path"]).exists():
        return False
    moved_to = member.get("moved_to")
    if moved_to and Path(moved_to).exists():
        return is_leftover_of(moved_to, member["file_path"])
    return is_recorded_original(member)


def is_recorded_original(member: dict) -> bool:
    """True when the file at the old path is the one that was to be moved or trashed.

    It has the recorded size and time, and that record is older than the action:
    a later ``run`` may have stored another photo under the same name.
    """
    stored, acted = member.get("processed_at"), member.get("acted_at")
    if not stored or not acted or stored > acted:
        return False
    try:
        found = os.stat(member["file_path"])
    except OSError:
        return False
    return (found.st_size, found.st_mtime) == (member.get("file_size"), member.get("file_mtime"))


def lacks_dimensions(group: dict) -> list[str]:
    """Copies in their place whose size in pixels is unknown, so the best is unknown too."""
    return [
        m["file_path"]
        for m in group["members"]
        if in_place(m) and not m.get("action") and not (m.get("width") and m.get("height"))
    ]


def is_leftover_of(copy: str | Path, original: str | Path) -> bool:
    """True when *copy* holds nothing that *original* does not.

    It is then the whole original, or the beginning of it: a copy that was
    interrupted half-way.
    """
    try:
        with open(copy, "rb") as part, open(original, "rb") as whole:
            while chunk := part.read(1 << 20):
                if chunk != whole.read(len(chunk)):
                    return False
    except OSError:
        return False
    return True


def in_place(member: dict) -> bool:
    """True when this copy is still in the library (not moved, trashed or deleted)."""
    return Path(member["file_path"]).exists()


def pick_keeper(group: dict) -> str | None:
    """The copy to keep for a summarized group (members best-first).

    The keeper stored on the group's first action wins while that copy is in
    place, so a re-run never switches to another copy. Otherwise the best copy
    in place, preferring one without a Photos duplicate tag: a file that is gone
    must not be "kept" while the good copies are removed. ``None`` when no copy
    is in place at all: the group must not be acted on again.
    """
    present = [m for m in group["members"] if in_place(m)]
    stored = group.get("keep_path")
    if stored and any(m["file_path"] == stored for m in present):
        return str(stored)
    untagged = [m for m in present if m.get("action") != ACTION_TAG]
    for member in untagged or present:
        return str(member["file_path"])
    return None


def free_destination(dest: Path) -> Path:
    """*dest*, or ``name~1.ext``, ``name~2.ext``... when something is there.

    A leftover from an interrupted earlier run is never overwritten or
    deleted; the new copy goes next to it.
    """
    candidate, n = dest, 0
    while os.path.lexists(candidate):
        n += 1
        candidate = dest.with_name(f"{dest.stem}~{n}{dest.suffix}")
    return candidate


def safe_move(src: str | Path, dst: str | Path, *, create_parents: bool = True) -> None:
    """Move a file so that *dst* is never a partial copy and never overwritten.

    A rename is atomic. Across devices the file is copied to a temporary name
    next to *dst*, flushed to disk, renamed into place, and only then is *src*
    removed, so an interruption or power loss leaves either the original alone
    or two complete copies. An existing *dst* is never replaced.

    Raises:
        FileExistsError: *dst* already exists; nothing was moved.
        OSError: The move failed; *src* is still in place.
    """
    target = Path(dst)
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, "destination already exists", str(target))
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    partial = target.with_name(target.name + ".pyimgtag-partial")
    try:
        shutil.copy2(src, partial)
        _fsync_file(partial)
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, "destination already exists", str(target))
        os.replace(partial, target)
        _fsync_dir(target.parent)
    finally:
        partial.unlink(missing_ok=True)
    try:
        os.unlink(src)
    except OSError:
        # The original stays; do not leave an untracked second copy behind
        # (copy2 kept a read-only bit, which Windows would refuse to delete).
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            target.unlink(missing_ok=True)
        except OSError:
            # Best effort: the original is intact, and the error below is the
            # one the caller needs to see.
            pass
        raise


def _fsync_file(path: Path) -> None:
    """Flush a written file to disk (best effort: some filesystems refuse).

    POSIX can fsync a read-only descriptor, so a read-only copy is flushed
    too; Windows needs a writable handle.
    """
    try:
        if os.name == "posix":
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        else:
            with open(path, "rb+") as fh:
                os.fsync(fh.fileno())
    except OSError:
        # Some filesystems refuse fsync; the copy is still complete, just not
        # guaranteed on disk before a power loss.
        pass


def _fsync_dir(path: Path) -> None:
    """Persist a rename on POSIX (directories cannot be opened on Windows)."""
    if os.name != "posix":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        # Some filesystems (exFAT, SMB, NFS, FUSE) reject directory fsync.
        pass


def candidates_from_members(members: Sequence[dict]) -> list[PhotoCandidate]:
    """Build :class:`PhotoCandidate` objects from ``DedupDB.list_groups`` members."""
    return [
        PhotoCandidate(
            file_path=m["file_path"],
            judge_score=m.get("judge_score"),
            width=m.get("width"),
            height=m.get("height"),
            file_size=m.get("file_size"),
            file_mtime=m.get("file_mtime"),
        )
        for m in members
    ]


def summarize_group(group: dict, prefer: Sequence[str] | None = None) -> dict:
    """Return a group dict enriched with the ranking decision.

    Adds ``best_path``, ``best_reasons``, ``reclaimable_bytes`` (the total size
    of every copy except the best pick) and re-orders ``members`` best-first,
    flagging each with ``is_best``. The stored ``keep_path`` of an already
    resolved group wins over the freshly computed ranking so the UI shows what
    actually happened.
    """
    order = _order(prefer)
    ranked = rank_candidates(candidates_from_members(group.get("members", [])), order)
    by_path = {m["file_path"]: m for m in group.get("members", [])}
    best_path = group.get("keep_path") or (ranked[0].file_path if ranked else None)
    reasons = best_pick_reasons(ranked, order) if not group.get("keep_path") else []
    members = []
    for candidate in ranked:
        member = dict(by_path[candidate.file_path])
        member["is_best"] = candidate.file_path == best_path
        member["photos_library"] = is_photos_library_path(candidate.file_path)
        members.append(member)
    reclaimable = sum(int(m.get("file_size") or 0) for m in members if not m["is_best"])
    enriched = dict(group)
    enriched["members"] = members
    enriched["count"] = len(members)
    enriched["best_path"] = best_path
    enriched["best_reasons"] = reasons
    enriched["reclaimable_bytes"] = reclaimable
    return enriched


class _UnionFind:
    """Minimal union-find with path halving and union by size."""

    def __init__(self, size: int) -> None:
        self._parent = list(range(size))
        self._size = [1] * size

    def find(self, item: int) -> int:
        parent = self._parent
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self._size[ra] < self._size[rb]:
            ra, rb = rb, ra
        self._parent[rb] = ra
        self._size[ra] += self._size[rb]


# Largest per-band search radius we are willing to enumerate (C(w, 3) probes).
_MAX_RADIUS = 3


def _plan_bands(bits: int, threshold: int, count: int) -> tuple[int, int]:
    """Pick ``(bands, radius)`` minimising the expected probe + candidate work.

    With ``b`` bands of ``w = bits // b`` bits, pigeonhole means two hashes
    within ``threshold`` bits agree on some band to within ``r = threshold // b``
    bits. Fewer, wider bands mean sparser buckets (fewer false candidates) but
    more probes per band (``sum C(w, k) for k <= r``); the cost model below
    balances the two for the library size at hand.
    """
    best: tuple[float, int, int] | None = None
    for bands in range(1, min(8, bits) + 1):
        width = bits // bands
        radius = threshold // bands
        if radius > _MAX_RADIUS:
            continue
        probes = sum(comb(width, k) for k in range(radius + 1))
        density = count / float(1 << width)
        cost = bands * probes * (1.0 + density)
        if best is None or cost < best[0]:
            best = (cost, bands, radius)
    if best is None:  # pragma: no cover - bands=8 always has radius <= 3 for threshold <= 31
        raise ValueError(f"threshold {threshold} too large for {bits}-bit hashes")
    return best[1], best[2]


def _flip_masks(width: int, radius: int) -> list[list[int]]:
    """Return XOR masks for exactly 1, 2, … ``radius`` bit flips in ``width`` bits."""
    singles = [1 << i for i in range(width)]
    out: list[list[int]] = []
    if radius >= 1:
        out.append(singles)
    if radius >= 2:
        out.append([singles[i] | singles[j] for i in range(width) for j in range(i + 1, width)])
    if radius >= 3:
        out.append(
            [
                singles[i] | singles[j] | singles[k]
                for i in range(width)
                for j in range(i + 1, width)
                for k in range(j + 1, width)
            ]
        )
    return out


def _candidate_pairs(
    values: Sequence[int],
    bits: int,
    indices: Sequence[int],
    threshold: int,
) -> Iterable[tuple[int, int]]:
    """Yield candidate index pairs via multi-index hashing.

    The ``bits``-wide value is split into bands (see :func:`_plan_bands`),
    each indexed in its own bucket table. Hashes are inserted in order and
    each one is first probed against everything inserted before it — every
    band value within the per-band radius is looked up — so each true pair is
    found at least once and the caller verifies it with the exact Hamming
    distance.
    """
    try:
        bands, radius = _plan_bands(bits, threshold, len(indices))
    except ValueError:
        # Very large threshold (e.g. >= 32 for 64-bit hashes): fall back to
        # direct pairwise comparison instead of crashing.
        for pos, idx in enumerate(indices):
            for other in indices[:pos]:
                yield other, idx
        return
    widths = [(bits // bands) + (1 if b < bits % bands else 0) for b in range(bands)]
    shifts = [sum(widths[:b]) for b in range(bands)]
    masks = [(1 << w) - 1 for w in widths]
    flips = [_flip_masks(widths[b], radius) for b in range(bands)]
    buckets: list[dict[int, list[int]]] = [{} for _ in range(bands)]

    for idx in indices:
        value = values[idx]
        band_vals = [(value >> shifts[b]) & masks[b] for b in range(bands)]
        for b in range(bands):
            bucket = buckets[b]
            band_value = band_vals[b]
            get = bucket.get
            hits = get(band_value)
            if hits:
                for other in hits:
                    yield other, idx
            for level in flips[b]:
                for mask in level:
                    hits = get(band_value ^ mask)
                    if hits:
                        for other in hits:
                            yield other, idx
        for b in range(bands):
            buckets[b].setdefault(band_vals[b], []).append(idx)


def _kind_for(values: Sequence[int], threshold: int) -> str:
    """Classify a component as a duplicate set or a burst."""
    if threshold <= DUPLICATE_MAX_DISTANCE:
        return KIND_DUPLICATE
    if len(values) > _MAX_PAIRWISE_HASHES:
        # Too big to measure exactly; the loose scan threshold is the only
        # signal we have, and it is above the duplicate ceiling.
        return KIND_BURST
    for i in range(len(values)):
        for j in range(i + 1, len(values)):
            if (values[i] ^ values[j]).bit_count() > DUPLICATE_MAX_DISTANCE:
                return KIND_BURST
    return KIND_DUPLICATE


# The optional wheel handles a single batch of canonical 64-bit hashes.
# Match its allocation cap and avoid loading it for small jobs.
_NATIVE_MIN = 512
_NATIVE_MAX = 1 << 20
_HASH64 = re.compile(r"[0-9a-f]{16}")


def _component_ids(hashes: list[str], values: list[int], threshold: int) -> Iterable[int]:
    """Choose one backend for the batch. Both return one root index per distinct hash."""
    # At distance two even small batches need a 16 MiB table. Amortize its setup.
    minimum = 2048 if threshold == 2 else _NATIVE_MIN
    if (
        minimum <= len(values) <= _NATIVE_MAX
        and 2 <= threshold <= 31
        and os.environ.get("PYIMGTAG_RUST_DEDUP") == "1"
        and all(_HASH64.fullmatch(key) for key in hashes)
    ):
        bands, _ = _plan_bands(64, threshold, len(values))
        if bands >= 3:  # at most 22 bits per dense bucket table
            try:
                from pyimgtag_phash import group64_v1
            except (ImportError, OSError):
                pass  # missing or incompatible optional wheel
            else:
                # Never silently retry a failed native computation before a plan write.
                roots = group64_v1(values, threshold, bands)
                if len(roots) != len(values) or any(not 0 <= r < len(values) for r in roots):
                    raise ValueError("Invalid pHash component indices from native extension")
                return roots

    uf = _UnionFind(len(hashes))

    # Hashes of different hex widths are not comparable (imagehash refuses to
    # subtract differently shaped hashes), so band each width separately.
    by_width: dict[int, list[int]] = {}
    for idx, value in enumerate(hashes):
        by_width.setdefault(len(value), []).append(idx)

    for hex_width, indices in by_width.items():
        if len(indices) < 2:
            continue
        for a, b in _candidate_pairs(values, hex_width * 4, indices, threshold):
            if uf.find(a) == uf.find(b):
                continue
            if (values[a] ^ values[b]).bit_count() <= threshold:
                uf.union(a, b)

    return (uf.find(idx) for idx in range(len(hashes)))


def group_by_phash(
    records: Iterable[tuple[str, str | None]],
    threshold: int = DEFAULT_THRESHOLD,
) -> list[GroupCandidate]:
    """Group photos whose perceptual hashes are within *threshold* bits.

    Args:
        records: ``(file_path, phash_hex)`` pairs. Rows with a missing or
            non-hex hash are ignored.
        threshold: Maximum Hamming distance for two photos to be linked.
            Grouping is the transitive closure of that relation.

    Returns:
        Groups of two or more paths, each tagged ``duplicate`` or ``burst``.
        Paths inside a group and the groups themselves are sorted, so the
        result is stable across runs.
    """
    threshold = max(0, int(threshold))
    by_hash: dict[str, list[str]] = {}
    for file_path, phash in records:
        if not phash:
            continue
        key = phash.strip().lower()
        try:
            int(key, 16)
        except ValueError:
            continue
        by_hash.setdefault(key, []).append(file_path)
    if not by_hash:
        return []

    hashes = sorted(by_hash)
    values = [int(h, 16) for h in hashes]
    roots = _component_ids(hashes, values, threshold)
    components: dict[int, list[int]] = {}
    for idx, root in enumerate(roots):
        components.setdefault(root, []).append(idx)

    groups: list[GroupCandidate] = []
    for member_indices in components.values():
        paths = sorted(path for idx in member_indices for path in by_hash[hashes[idx]])
        if len(paths) < 2:
            continue
        kind = _kind_for([values[idx] for idx in member_indices], threshold)
        groups.append(GroupCandidate(kind=kind, paths=tuple(paths)))
    groups.sort(key=lambda g: g.paths[0])
    return groups
