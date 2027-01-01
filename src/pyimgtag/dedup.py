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


def compute_phash(image_path: str | Path) -> str | None:
    """Compute perceptual hash for an image file.

    Args:
        image_path: Path to the image file.

    Returns:
        Hex string of the perceptual hash, or None on error.
    """
    try:
        with Image.open(image_path) as img:
            return str(imagehash.phash(img))
    except Exception:  # noqa: BLE001 — includes PIL.Image.DecompressionBombError, zlib.error, etc.
        return None


def removal_problem(keeper: dict, loser: dict) -> str | None:
    """Why removing *loser* could lose a picture, or None when it is safe.

    The plan comes from hashes of an earlier scan. Since then the copy to keep
    may have been deleted, damaged or replaced, and the loser may have become
    another picture. So a file that no longer has the size and time recorded
    with its hash is hashed again and must give the same hash.

    Args:
        keeper: The group member that stays, from ``DedupDB.list_groups``.
        loser: The group member about to be moved or trashed.
    """
    if _is_same_file(keeper["file_path"], loser["file_path"]):
        return f"it is the same file as {keeper['file_path']}"
    for member in (keeper, loser):
        path = member["file_path"]
        try:
            found = os.stat(path)
        except OSError as exc:
            return f"{path} cannot be read ({exc.strerror or exc})"
        recorded = (member.get("file_size"), member.get("file_mtime"))
        if member.get("phash") and (found.st_size, found.st_mtime) == recorded:
            continue
        if not member.get("phash") or compute_phash(path) != member["phash"]:
            return f"{path} changed since the scan; run 'pyimgtag dedup scan' again"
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
