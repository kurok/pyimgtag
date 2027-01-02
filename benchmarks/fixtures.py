"""Seeded inputs. Nothing here reads a photo library, a model or the network."""

from __future__ import annotations

import random
from pathlib import Path

import numpy as np
from PIL import Image

from pyimgtag.progress_db import ProgressDB

SEED = 42
EMBEDDING_DIM = 512


def phash_rows(shape: str, count: int) -> list[tuple[str, str]]:
    """``(path, hash)`` rows.

    ``clustered``: every tenth hash is 4 bits from the one before it.
    ``equal``: all rows have one hash.
    """
    rng = random.Random(SEED)
    value = rng.getrandbits(64)
    rows = []
    for i in range(count):
        if shape == "clustered":
            value = value ^ 0b1111 if i % 10 == 9 else rng.getrandbits(64)
        elif shape != "equal":
            raise ValueError(f"unknown shape {shape!r}")
        rows.append((f"photo{i:06}.jpg", f"{value:016x}"))
    return rows


def write_jpegs(folder: Path, count: int, size: tuple[int, int]) -> list[Path]:
    """Write *count* noise photos. Every eighth one repeats the picture before it."""
    rng = np.random.default_rng(SEED)
    width, height = size
    files = []
    pixels = np.zeros((height, width, 3), dtype=np.uint8)
    for i in range(count):
        if i % 8 != 7:
            pixels = rng.integers(256, size=(height, width, 3), dtype=np.uint8)
        path = folder / f"{i:05}.jpg"
        Image.fromarray(pixels).save(path, quality=85)
        files.append(path)
    return files


def fill_hashed_photos(db: ProgressDB, folder: Path, count: int) -> None:
    """Rows of an earlier ``dedup scan`` whose (empty) files still exist, unchanged."""
    rows = []
    for name, phash in phash_rows("clustered", count):
        path = folder / name
        path.touch()
        rows.append((str(path), phash, path.stat().st_mtime))
    with db._conn as conn:
        conn.executemany(
            """INSERT INTO processed_images
                   (file_path, phash, file_mtime, file_size, width, height, status)
               VALUES (?, ?, ?, 0, 512, 384, 'ok')""",
            rows,
        )


def fill_faces(db: ProgressDB, people: int, references: int) -> dict[str, list[np.ndarray]]:
    """Two faces for each of *people* groups; returns one reference for each name."""
    rng = np.random.default_rng(SEED)
    centers = rng.normal(size=(max(references, people // 4), 128)) * 0.1
    with db._conn as conn:
        conn.executemany("INSERT INTO persons (id) VALUES (?)", [(i + 1,) for i in range(people)])
        conn.executemany(
            "INSERT INTO faces (image_path, person_id, embedding) VALUES (?, ?, ?)",
            [
                (f"photo{i}", i + 1, (centers[i % len(centers)] + noise).tobytes())
                for i in range(people)
                for noise in rng.normal(size=(2, 128)) * 0.01
            ],
        )
    return {f"name{i:03}": [center] for i, center in enumerate(centers[:references])}


def fill_embeddings(db: ProgressDB, count: int) -> np.ndarray:
    """Store *count* unit vectors as ``p0``, ``p1``...; returns the one of ``p17``."""
    rng = np.random.default_rng(SEED)
    query = None
    # In blocks: a whole matrix here would hide how much memory the search needs.
    for start in range(0, count, 1000):
        size = (min(1000, count - start), EMBEDDING_DIM)
        vectors = rng.standard_normal(size, dtype=np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        if query is None:
            query = vectors[17].copy()
        with db._conn as conn:
            conn.executemany(
                """INSERT INTO image_embeddings (file_path, model, dim, embedding, indexed_at)
                   VALUES (?, 'fixture', ?, ?, '2026-01-01')""",
                [(f"p{start + i}", EMBEDDING_DIM, row.tobytes()) for i, row in enumerate(vectors)],
            )
    assert query is not None
    return query


def event_clusters(count: int) -> list[dict]:
    """*count* events of ten photos each."""
    return [
        {
            "members": [f"p{i}_{j}" for j in range(10)],
            "started_at": "2025-01-01",
            "ended_at": "2025-01-01",
            "fallback_name": f"event{i}",
        }
        for i in range(count)
    ]
