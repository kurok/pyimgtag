"""Output writers for JSON, CSV, and JSONL."""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from pyimgtag.models import ImageResult

_CSV_FIELDS = [
    "file_path",
    "file_name",
    "source_type",
    "is_local",
    "image_date",
    "tags",
    "scene_summary",
    "gps_lat",
    "gps_lon",
    "nearest_place",
    "nearest_city",
    "nearest_region",
    "nearest_country",
    "nearest_country_code",
    "processing_status",
    "error_message",
    "phash",
    "scene_category",
    "emotional_tone",
    "cleanup_class",
    "has_text",
    "text_summary",
    "event_hint",
    "significance",
    # Video rows carry these; a still exports "image" and an empty duration,
    # so the column set stays the same shape for every row.
    "media_type",
    "duration_sec",
]


def output_path_problem(output_path: str | Path) -> str | None:
    """Why *output_path* cannot be written, or None when it looks writable.

    Asked before the work starts, so a typing mistake in the path does not cost
    the results of a long run.
    """
    path = Path(output_path)
    if path.is_dir():
        reason = "it is a folder"
    elif not path.parent.is_dir():
        reason = f"the folder {path.parent} does not exist"
    elif not os.access(path if path.exists() else path.parent, os.W_OK):
        reason = "permission denied"
    else:
        return None
    return f"cannot write {output_path}: {reason}"


def write_json(results: list[ImageResult], output_path: str | Path) -> None:
    """Write results as a pretty-printed JSON array to output_path.

    Raises:
        OSError: If writing the file fails.
    """
    try:
        Path(output_path).write_text(
            json.dumps([asdict(r) for r in results], indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except OSError as e:
        raise OSError(f"Failed to write JSON to {output_path}: {e}") from e


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv_cell(value: object) -> object:
    """Neutralize spreadsheet formula injection on string cells only."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _safe_csv_row(row: dict) -> dict:
    return {k: _safe_csv_cell(v) for k, v in row.items()}


def write_csv(results: list[ImageResult], output_path: str | Path) -> None:
    """Write results as CSV to output_path using only the fixed _CSV_FIELDS columns.

    Tags are serialized as a ';'-joined string.

    Raises:
        OSError: If writing the file fails.
    """
    try:
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=_CSV_FIELDS)
            writer.writeheader()
            for r in results:
                row = asdict(r)
                row["tags"] = ";".join(row.get("tags") or [])
                writer.writerow(_safe_csv_row(row))
    except OSError as e:
        raise OSError(f"Failed to write CSV to {output_path}: {e}") from e


def write_rows_csv(rows: list[dict], output_path: str | Path, fields: Sequence[str]) -> None:
    """Write dict rows as CSV using *fields* as the column order.

    The row-based twin of :func:`write_csv`. ``pyimgtag export`` carries
    columns an :class:`~pyimgtag.models.ImageResult` has no field for -- the
    judge score and the event a photo belongs to both come from their own
    tables -- so it cannot go through the dataclass writers. Keeping it here
    means both paths still agree on what a pyimgtag CSV looks like: same
    ``';'``-joined tags, same quoting, same newline handling.

    Raises:
        OSError: If writing the file fails.
    """
    try:
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                flat = dict(row)
                value = flat.get("tags")
                if isinstance(value, (list, tuple)):
                    flat["tags"] = ";".join(str(v) for v in value)
                writer.writerow(_safe_csv_row(flat))
    except OSError as e:
        raise OSError(f"Failed to write CSV to {output_path}: {e}") from e


def write_rows_json(rows: list[dict], output_path: str | Path) -> None:
    """Write dict rows as a pretty-printed JSON array.

    Tags stay a list here, unlike the CSV: JSON can represent one.

    Raises:
        OSError: If writing the file fails.
    """
    try:
        Path(output_path).write_text(
            json.dumps(rows, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except OSError as e:
        raise OSError(f"Failed to write JSON to {output_path}: {e}") from e


def result_to_jsonl(result: ImageResult) -> str:
    """Serialize one ImageResult as a single JSON line (no trailing newline; caller adds it)."""
    return json.dumps(asdict(result), ensure_ascii=False, default=str)
