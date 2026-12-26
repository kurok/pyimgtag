"""EXIF metadata reader with GPS and date extraction.

Uses exiftool subprocess as primary backend (handles JPEG + HEIC reliably on
macOS), exifread as a pure-Python middle tier (good for JPEG/TIFF/PNG without
system deps), and falls back to Pillow when neither is available.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess  # nosec B404
from datetime import datetime
from pathlib import Path

from PIL import Image

from pyimgtag import exiftool
from pyimgtag.models import ExifData

try:
    import exifread
except ImportError:  # pragma: no cover - exifread is a core dependency
    exifread = None  # type: ignore[assignment]

with contextlib.suppress(ImportError):
    import pillow_heif

    pillow_heif.register_heif_opener()  # pragma: no cover - only runs with the [heic] extra


def read_exif(file_path: str | Path) -> ExifData:
    """Read EXIF GPS and date from an image file.

    Tries backends in order: exiftool → exifread → Pillow.

    Args:
        file_path: Path to the image file.

    Returns:
        An :class:`ExifData`. This never raises on a bad or missing file: every
        backend degrades, and the final Pillow tier returns an empty ExifData.
        Fields are left None when nothing is recoverable. ``date_original`` is
        only ever a date recorded in the file's metadata, never the file's
        own creation or modification time: a copied screenshot would otherwise
        be dated the day it was copied, and that date would drive the date
        filters, the timeline and the event names.
    """
    path = Path(file_path)
    result = _read_exiftool(path)
    if result is not None:
        return result
    result = _read_exifread(path)
    if result is not None:
        return result
    return _read_pillow(path)


# ---------------------------------------------------------------------------
# exiftool backend
# ---------------------------------------------------------------------------


def _read_exiftool(path: Path) -> ExifData | None:
    try:
        proc = exiftool.run(
            [
                "exiftool",
                "-json",
                "-n",
                "-GPSLatitude",
                "-GPSLongitude",
                "-DateTimeOriginal",
                "-CreateDate",
                "-DateCreated",
                "-CreationTime",
                str(path),
            ],
            timeout=10,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout)
        if not data:
            return None
        info = data[0]

        lat = info.get("GPSLatitude")
        lon = info.get("GPSLongitude")
        # Capture-date tags in order of trust; a later one is used only when the
        # earlier ones are absent or unparseable. XMP/IPTC DateCreated and the
        # PNG CreationTime keep a screenshot's or an export's real date.
        date_iso = None
        for tag in ("DateTimeOriginal", "CreateDate", "DateCreated", "CreationTime"):
            date_iso = _parse_exif_date(str(info[tag])) if info.get(tag) else None
            if date_iso:
                break
        lat_f = float(lat) if lat is not None else None
        lon_f = float(lon) if lon is not None else None
        lat_val = _valid_coord(lat_f, 90.0) if lat_f is not None else None
        lon_val = _valid_coord(lon_f, 180.0) if lon_f is not None else None
        has_gps = lat_val is not None and lon_val is not None

        return ExifData(
            gps_lat=lat_val if has_gps else None,
            gps_lon=lon_val if has_gps else None,
            date_original=date_iso,
            has_gps=has_gps,
        )
    except (
        FileNotFoundError,
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
        OSError,
        ValueError,
    ):
        return None


# ---------------------------------------------------------------------------
# exifread backend (pure Python, zero system deps)
# ---------------------------------------------------------------------------


def _valid_coord(value: object, limit: float) -> float | None:
    """Return a finite float within [-limit, limit], or None."""
    import math

    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or abs(f) > limit:
        return None
    return f


def _read_exifread(path: Path) -> ExifData | None:
    """Read EXIF via exifread.  Returns None if exifread is not installed or fails."""
    if exifread is None:
        return None
    import contextlib
    import io
    import logging

    try:
        exif_logger = logging.getLogger("exifread")
        prev_level = exif_logger.level
        exif_logger.setLevel(logging.CRITICAL)
        try:
            with (
                open(path, "rb") as f,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                tags = exifread.process_file(f, details=False)
        finally:
            exif_logger.setLevel(prev_level)
        if not tags:
            return None

        lat, lon, has_gps = _exifread_gps(tags)

        date_str = None
        date_tag = tags.get("EXIF DateTimeOriginal") or tags.get("EXIF DateTimeDigitized")
        if date_tag:
            date_str = str(date_tag)
        date_iso = _parse_exif_date(date_str) if date_str else None

        return ExifData(gps_lat=lat, gps_lon=lon, date_original=date_iso, has_gps=has_gps)
    except Exception:  # noqa: BLE001 — best-effort tier; any failure falls through to Pillow
        return None


def _exifread_gps(tags: dict) -> tuple[float | None, float | None, bool]:
    """Extract GPS lat/lon from exifread tags."""
    lat_tag = tags.get("GPS GPSLatitude")
    lat_ref = tags.get("GPS GPSLatitudeRef")
    lon_tag = tags.get("GPS GPSLongitude")
    lon_ref = tags.get("GPS GPSLongitudeRef")
    if lat_tag is None or lon_tag is None:
        return None, None, False
    try:
        lat = _exifread_dms_to_decimal(lat_tag.values, str(lat_ref) if lat_ref else "N")
        lon = _exifread_dms_to_decimal(lon_tag.values, str(lon_ref) if lon_ref else "E")
        if _valid_coord(lat, 90.0) is None or _valid_coord(lon, 180.0) is None:
            return None, None, False
        return lat, lon, True
    except (TypeError, ValueError, ZeroDivisionError, IndexError, AttributeError):
        return None, None, False


def _exifread_dms_to_decimal(values: list, ref: str) -> float:
    """Convert exifread DMS Ratio values to decimal degrees."""
    d = float(values[0])
    m = float(values[1])
    s = float(values[2])
    decimal = d + m / 60.0 + s / 3600.0
    if str(ref).strip("\x00 ").upper() in ("S", "W"):
        decimal = -decimal
    return round(decimal, 6)


# ---------------------------------------------------------------------------
# Pillow backend
# ---------------------------------------------------------------------------


def _read_pillow(path: Path) -> ExifData:
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return ExifData()

            gps_ifd = exif.get_ifd(0x8825)
            lat, lon, has_gps = _parse_gps_ifd(gps_ifd)

            exif_ifd = exif.get_ifd(0x8769)
            date_str = exif_ifd.get(36867) or exif_ifd.get(36868)
            date_iso = _parse_exif_date(date_str) if date_str else None

            return ExifData(gps_lat=lat, gps_lon=lon, date_original=date_iso, has_gps=has_gps)
    except Exception:  # noqa: BLE001 — last-resort backend; degrade to an empty result
        return ExifData()


def _parse_gps_ifd(gps_ifd: dict) -> tuple[float | None, float | None, bool]:
    if not gps_ifd:
        return None, None, False
    lat_dms = gps_ifd.get(2)
    lat_ref = gps_ifd.get(1, "N")
    lon_dms = gps_ifd.get(4)
    lon_ref = gps_ifd.get(3, "E")
    if lat_dms is None or lon_dms is None:
        return None, None, False
    try:
        lat = _dms_to_decimal(lat_dms, lat_ref)
        lon = _dms_to_decimal(lon_dms, lon_ref)
        if _valid_coord(lat, 90.0) is None or _valid_coord(lon, 180.0) is None:
            return None, None, False
        return lat, lon, True
    except (TypeError, ValueError, ZeroDivisionError):
        return None, None, False


def _dms_to_decimal(dms: tuple, ref: str) -> float:
    d, m, s = (float(x) for x in dms)
    decimal = d + m / 60.0 + s / 3600.0
    if str(ref).strip("\x00 ").upper() in ("S", "W"):
        decimal = -decimal
    return round(decimal, 6)


# ---------------------------------------------------------------------------
# date helpers
# ---------------------------------------------------------------------------


#: A recorded date: ``YYYY:MM:DD`` (or ``-``), optionally a time, optionally
#: fractional seconds and a zone. The zone is dropped: EXIF dates are local
#: wall-clock time and are compared with each other as such.
_DATE_RE = re.compile(
    r"^(\d{4})[:-](\d{2})[:-](\d{2})"
    r"(?:[ T](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?$"
)


def _parse_exif_date(date_str: str | None) -> str | None:
    """Normalize a recorded date to ``YYYY-MM-DD HH:MM:SS``, or None.

    Accepts the EXIF form and the ISO form, with or without fractional seconds
    or a zone suffix (XMP dates carry both), and a bare date (IPTC/XMP
    ``DateCreated``), which is taken as midnight. A zeroed or impossible date
    (``0000:00:00 00:00:00``) is None.
    """
    if not date_str or not isinstance(date_str, str):
        return None
    match = _DATE_RE.match(date_str.strip())
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(g) if g else 0 for g in match.groups())
    try:
        return datetime(year, month, day, hour, minute, second).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
