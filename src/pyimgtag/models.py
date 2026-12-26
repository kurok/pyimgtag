"""Data models for pyimgtag."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pyimgtag.place_names import distinct_place_parts

if TYPE_CHECKING:
    import numpy as np

DEFAULT_MAX_TAGS = 5


def normalize_tags(
    tags: list[str],
    max_tags: int = DEFAULT_MAX_TAGS,
) -> list[str]:
    """Normalize a list of tags: lowercase, strip whitespace, deduplicate, cap count.

    Args:
        tags: Raw tag strings from model output.
        max_tags: Maximum number of tags to return.

    Returns:
        Cleaned, deduplicated, capped list preserving original order.
    """
    if max_tags <= 0:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for t in tags:
        if not t:
            continue
        cleaned = str(t).lower().strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= max_tags:
            break
    return result


@dataclass
class ExifData:
    """EXIF metadata extracted from an image."""

    gps_lat: float | None = None
    gps_lon: float | None = None
    date_original: str | None = None
    has_gps: bool = False


@dataclass
class TagResult:
    """Result from Ollama vision model."""

    tags: list[str] = field(default_factory=list)
    summary: str | None = None
    raw_response: str | None = None
    error: str | None = None
    scene_category: str | None = None
    emotional_tone: str | None = None
    cleanup_class: str | None = None
    has_text: bool = False
    text_summary: str | None = None
    event_hint: str | None = None
    significance: str | None = None


@dataclass
class GeoResult:
    """Result from reverse geocoding."""

    nearest_place: str | None = None
    nearest_city: str | None = None
    nearest_region: str | None = None
    nearest_country: str | None = None
    #: Lowercase ISO 3166-1 alpha-2 code from Nominatim (``"ke"``), so a
    #: ``--country KE`` filter needs no name table.
    nearest_country_code: str | None = None
    error: str | None = None


@dataclass
class ImageResult:
    """Complete result for one processed image."""

    file_path: str = ""
    file_name: str = ""
    source_type: str = ""
    is_local: bool = True
    image_date: str | None = None
    tags: list[str] = field(default_factory=list)
    scene_summary: str | None = None
    gps_lat: float | None = None
    gps_lon: float | None = None
    nearest_place: str | None = None
    nearest_city: str | None = None
    nearest_region: str | None = None
    nearest_country: str | None = None
    nearest_country_code: str | None = None
    processing_status: str = "ok"
    error_message: str | None = None
    phash: str | None = None
    scene_category: str | None = None
    emotional_tone: str | None = None
    cleanup_class: str | None = None
    has_text: bool = False
    text_summary: str | None = None
    event_hint: str | None = None
    significance: str | None = None
    #: ``"image"`` or ``"video"``. Videos reach the DB as an aggregate over
    #: sampled keyframes; see :mod:`pyimgtag.video`.
    media_type: str = "image"
    #: Clip length in seconds; None for a still.
    duration_sec: float | None = None

    def build_description(self) -> str | None:
        """Build a human-readable description from summary, location, and date.

        Example: "Golden hour sunset over the Pacific. San Francisco, California, US. April 2026."
        Returns None if no summary is available. A malformed image_date is silently ignored
        (the date segment is omitted), so this never raises on a bad date.
        """
        summary = (self.scene_summary or "").strip()
        if not summary:
            return None

        parts = [summary.rstrip(".") + "."]

        loc_parts = distinct_place_parts(
            self.nearest_city, self.nearest_region, self.nearest_country
        )
        if loc_parts:
            parts.append(", ".join(loc_parts) + ".")

        if self.image_date:
            with contextlib.suppress(ValueError, TypeError):
                from datetime import datetime

                date_part = self.image_date[:10].replace(":", "-")
                dt = datetime.strptime(date_part, "%Y-%m-%d")
                parts.append(dt.strftime("%B %Y") + ".")

        return " ".join(parts)


@dataclass
class FaceDetection:
    """A single face detected in an image."""

    image_path: str = ""
    bbox_x: int = 0
    bbox_y: int = 0
    bbox_w: int = 0
    bbox_h: int = 0
    confidence: float = 0.0


@dataclass
class FaceEmbedding:
    """128-d face encoding associated with a detected face."""

    face_id: int = 0
    image_path: str = ""
    embedding: np.ndarray | None = None


@dataclass
class PersonCluster:
    """A cluster of faces representing one person."""

    person_id: int = 0
    label: str = ""
    confirmed: bool = False
    face_ids: list[int] = field(default_factory=list)
    source: str = "auto"
    trusted: bool = False


@dataclass
class JudgeScores:
    """Rubric scores from the photo-judge prompt (integer 1-10).

    ``reason`` carries the natural-language justification the model returns.
    It is shown in ``--verbose`` CLI output and on the web UI, but never
    written to image tags or EXIF metadata.
    """

    score: int = 0
    verdict: str = ""
    reason: str = ""


@dataclass
class JudgeResult:
    """Complete judge output for one image. Score is an integer in 1-10."""

    file_path: str = ""
    file_name: str = ""
    scores: JudgeScores = field(default_factory=JudgeScores)
    weighted_score: int = 0
    core_score: int = 0
    visible_score: int = 0
