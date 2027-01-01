"""Face clustering via DBSCAN over 128-d face embeddings."""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

    from pyimgtag.progress_db import ProgressDB

logger = logging.getLogger(__name__)

_DEFAULT_EPS = 0.5
_DEFAULT_MIN_SAMPLES = 2
_EXPECTED_EMBEDDING_DIM = 128


def _validate_clustering_params(eps: float, min_samples: int) -> None:
    """Validate DBSCAN parameters before mutating any DB state."""
    if (
        isinstance(eps, bool)
        or not isinstance(eps, (int, float))
        or not math.isfinite(eps)
        or eps <= 0
    ):
        raise ValueError(f"eps must be a positive finite number, got {eps!r}")
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        raise ValueError(f"min_samples must be an integer >= 1, got {min_samples!r}")


def _import_dbscan() -> Any:
    """Import and return scikit-learn's DBSCAN class, or raise a friendly ImportError."""
    try:
        from sklearn.cluster import DBSCAN
    except ImportError:
        raise ImportError(
            "scikit-learn is not installed. Install the [face] extra: pip install pyimgtag[face]"
        ) from None
    return DBSCAN


def _filter_valid_embeddings(
    rows: list[tuple[int, np.ndarray]],
) -> tuple[list[int], np.ndarray | None]:
    """Return ``(face_ids, matrix)`` keeping only finite 128-d embeddings."""
    import numpy as np

    face_ids: list[int] = []
    vectors: list[np.ndarray] = []
    for fid, emb in rows:
        arr = np.asarray(emb, dtype=np.float64)
        if (
            arr.ndim != 1
            or arr.shape[0] != _EXPECTED_EMBEDDING_DIM
            or not bool(np.all(np.isfinite(arr)))
        ):
            logger.warning("Skipping face id=%d with invalid embedding (shape=%s)", fid, arr.shape)
            continue
        face_ids.append(fid)
        vectors.append(arr)
    if not vectors:
        return [], None
    return face_ids, np.stack(vectors)


def cluster_faces(
    db: ProgressDB,
    eps: float = _DEFAULT_EPS,
    min_samples: int = _DEFAULT_MIN_SAMPLES,
) -> dict[int, list[int]]:
    """Cluster face embeddings with DBSCAN and persist person assignments.

    Creates a new person row for each cluster and sets ``person_id`` on
    every face that belongs to that cluster.  Faces labelled as noise
    (DBSCAN label -1) are left unassigned.

    Args:
        db: ProgressDB instance with populated face/embedding rows.
        eps: DBSCAN neighbourhood radius.  Smaller values produce tighter,
            more numerous clusters.  ``0.5`` is a reasonable starting point
            for 128-d face_recognition encodings (Euclidean distance).
        min_samples: Minimum faces required to form a cluster.

    Returns:
        Mapping of ``person_id -> [face_id, ...]`` for every cluster
        created.  Noise faces are **not** included.

    Raises:
        ImportError: If scikit-learn is not installed (the [face] extra).
        ValueError: If ``eps`` is not a positive finite float or ``min_samples < 1``.
    """
    _validate_clustering_params(eps, min_samples)
    dbscan_cls = _import_dbscan()

    # Only cluster unassigned, non-ignored faces. Faces already belonging to a
    # trusted/confirmed (e.g. Photos-imported, manually named) person must not be
    # pulled into a fresh auto cluster, or the named person would be silently
    # emptied; ignored ("trash") faces must not be reclustered back into people.
    rows = db.get_clusterable_embeddings()
    if not rows:
        return {}

    face_ids, embeddings = _filter_valid_embeddings(rows)
    if embeddings is None:
        return {}

    labels = dbscan_cls(eps=eps, min_samples=min_samples, metric="euclidean").fit_predict(
        embeddings
    )

    # Group face_ids by cluster label, skipping noise (-1)
    clusters: dict[int, list[int]] = {}
    for face_id, label in zip(face_ids, labels):
        if label == -1:
            continue
        clusters.setdefault(int(label), []).append(face_id)

    # Persist: create person rows and assign faces in one batch per cluster.
    # ``faces apply`` and ``search --person`` go by label, so a number that an
    # earlier run or a confirmed person still holds is skipped. The search
    # ignores case, so the comparison does too.
    taken = {(person.label or "").casefold() for person in db.get_persons()}
    number = 0
    result: dict[int, list[int]] = {}
    for cluster_label in sorted(clusters):
        fids = clusters[cluster_label]
        number += 1
        while f"Person {number}".casefold() in taken:
            number += 1
        person_id = db.create_person(label=f"Person {number}")
        db.set_person_id_many(fids, person_id)
        result[person_id] = fids

    return result


def recluster_auto(
    db: ProgressDB,
    eps: float = _DEFAULT_EPS,
    min_samples: int = _DEFAULT_MIN_SAMPLES,
) -> dict[int, list[int]]:
    """Clear auto-clustered persons and re-run clustering from scratch.

    Trusted and confirmed persons are preserved. Use this for periodic
    background re-clustering during a scan so the faces UI stays current.

    Args:
        db: ProgressDB instance.
        eps: DBSCAN neighbourhood radius.
        min_samples: Minimum faces to form a cluster.

    Returns:
        Same as :func:`cluster_faces`.

    Raises:
        ImportError: If scikit-learn is not installed (the [face] extra).
        ValueError: If ``eps`` is not a positive finite float or ``min_samples < 1``.
    """
    _validate_clustering_params(eps, min_samples)
    _import_dbscan()
    db.clear_auto_persons()
    return cluster_faces(db, eps=eps, min_samples=min_samples)
