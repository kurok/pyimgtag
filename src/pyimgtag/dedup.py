"""Perceptual hash duplicate detection using imagehash."""

from __future__ import annotations

import contextlib
import os
from collections import deque
from pathlib import Path

import imagehash
from PIL import Image

with contextlib.suppress(ImportError):
    import pillow_heif

    pillow_heif.register_heif_opener()  # pragma: no cover - only runs with the [heic] extra


def measure_image(path: str | Path) -> tuple[str | None, int | None, int | None]:
    """Return ``(phash, width, height)`` of an image, all ``None`` if it cannot be decoded."""
    try:
        with Image.open(path) as img:
            width, height = img.size
            return str(imagehash.phash(img)), width, height
    except Exception:  # noqa: BLE001 — includes PIL.Image.DecompressionBombError, zlib.error, etc.
        return None, None, None


def compute_phash(image_path: str | Path) -> str | None:
    """Compute perceptual hash for an image file.

    Args:
        image_path: Path to the image file.

    Returns:
        Hex string of the perceptual hash, or None on error.
    """
    return measure_image(image_path)[0]


_SCAN = "run 'pyimgtag dedup scan' again"
_REHASH = "run 'pyimgtag dedup scan --rehash'"


class RemovalCheck:
    """Decides, right before each move or trash, whether a copy may really go.

    The stored hashes cannot decide that. The plan is made from them, but they
    change after it (``run --dedup``, a scan that stopped early), and a group
    that was started is never planned again. So the picture to keep and the one
    to remove are decoded, and must still be like each other.

    Two photos of a group can be alike only through others between them. Make
    the object before the first copy goes, while all of those can be read.
    """

    def __init__(self, group: dict, keeper: dict) -> None:
        """Look at the group of *keeper*, both from ``DedupDB.list_groups``."""
        self._keeper = keeper
        self._kept: tuple[tuple[int, int], tuple[str | None, int | None, int | None]] | None = None
        self._threshold = int(group["threshold"])
        self._between: list[tuple[str, str | None]] = []
        members = group["members"]
        if any(
            m is not keeper and not self._alike(m, keeper.get("phash"), m.get("phash"), [])
            for m in members
        ):
            self._between = [
                (path, compute_phash(path))
                for path in (
                    m["file_path"] if os.path.exists(m["file_path"]) else m.get("moved_to")
                    for m in members
                )
                if path
            ]

    def _alike(
        self,
        loser: dict,
        kept_hash: str | None,
        lost_hash: str | None,
        between: list[tuple[str, str | None]],
    ) -> bool:
        from pyimgtag.dedup_groups import group_by_phash

        ends = {self._keeper["file_path"]: kept_hash, loser["file_path"]: lost_hash}
        groups = group_by_phash([*({**dict(between), **ends}).items()], self._threshold)
        return any(ends.keys() <= set(found.paths) for found in groups)

    def _measure(
        self, path: str, state: tuple[int, int]
    ) -> tuple[str | None, int | None, int | None]:
        """Decode *path*; the picture to keep only once while its size and time stay the same."""
        if path != self._keeper["file_path"]:
            return measure_image(path)
        if self._kept is None or self._kept[0] != state:
            self._kept = state, measure_image(path)
        return self._kept[1]

    def problem(self, loser: dict) -> str | None:
        """Why removing *loser* could lose a picture, or None when it is safe."""
        if _is_same_file(self._keeper["file_path"], loser["file_path"]):
            return f"it is the same file as {self._keeper['file_path']}"
        from pyimgtag.dedup_groups import is_photos_library_path

        hashes = []
        advice = _SCAN
        for member in (self._keeper, loser):
            path = member["file_path"]
            try:
                found = os.stat(path)
            except FileNotFoundError:
                if is_photos_library_path(path):
                    return (
                        f"{path} is not on this Mac and may be only in iCloud. Download the "
                        "original in Photos, then resolve again"
                    )
                return f"{path} does not exist"
            except OSError as exc:
                return f"{path} cannot be read ({exc.strerror or exc})"
            phash, width, height = self._measure(path, (found.st_size, found.st_mtime_ns))
            if phash is None:
                return f"{path} changed since the scan and cannot be decoded; {_SCAN}"
            as_recorded = (found.st_size, found.st_mtime) == (
                member.get("file_size"),
                member.get("file_mtime"),
            )
            same_size = (width, height) == (member.get("width"), member.get("height"))
            if as_recorded and (not same_size or phash != member.get("phash")):
                advice = _REHASH  # a plain scan would trust the stored values
            if not same_size or (not as_recorded and phash != member.get("phash")):
                return f"{path} changed since the scan; {advice}"
            hashes.append(phash)
        if not self._alike(loser, hashes[0], hashes[1], self._between):
            return f"it is not like {self._keeper['file_path']} any more; {advice}"
        return None


def _is_same_file(one: str, other: str) -> bool:
    """True for two names of one file, except hard links: each of those keeps the data."""
    try:
        if not os.path.samefile(one, other):
            return False
        return os.path.realpath(one) == os.path.realpath(other) or os.stat(one).st_nlink < 2
    except OSError:
        return False


def hamming_distance(hash1: str, hash2: str) -> int:
    """Compute hamming distance between two hex hash strings.

    Args:
        hash1: First perceptual hash as hex string.
        hash2: Second perceptual hash as hex string.

    Returns:
        Integer hamming distance between the two hashes.

    Raises:
        ValueError: If hash1 or hash2 is not a valid hex hash string parseable
            by imagehash.hex_to_hash(), or if the two hashes have different
            lengths (imagehash refuses to subtract differently shaped hashes).
    """
    try:
        h1 = imagehash.hex_to_hash(hash1)
        h2 = imagehash.hex_to_hash(hash2)
        return int(h1 - h2)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid perceptual hash: {exc}") from exc


def find_duplicate_groups(records: list[tuple[str, str]], threshold: int = 5) -> list[list[str]]:
    """Find groups of duplicate images by perceptual hash similarity.

    Uses BFS connected components to group images whose hamming distance
    is at or below the given threshold.

    Args:
        records: List of (file_path, phash_hex) tuples.
        threshold: Maximum hamming distance to consider duplicates.

    Returns:
        List of duplicate groups, where each group is a list of file paths
        with size > 1.
    """
    n = len(records)
    if n < 2:
        return []

    # Build adjacency list
    adj: dict[int, list[int]] = {i: [] for i in range(n)}
    for i in range(n):
        for j in range(i + 1, n):
            dist = hamming_distance(records[i][1], records[j][1])
            if dist <= threshold:
                adj[i].append(j)
                adj[j].append(i)

    # BFS connected components
    visited: set[int] = set()
    groups: list[list[str]] = []

    for start in range(n):
        if start in visited:
            continue
        queue: deque[int] = deque([start])
        visited.add(start)
        component: list[str] = []
        while queue:
            node = queue.popleft()
            component.append(records[node][0])
            for neighbor in adj[node]:
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append(neighbor)
        if len(component) > 1:
            groups.append(component)

    return groups
