"""Name auto-clustered people from a screenshot of Apple Photos' People view.

This is the "screen OCR" path: instead of reading the Photos library DB
(``import-photos`` / osxphotos) or a folder of labeled files
(``match-references``), it takes a *screenshot* of the People album — a grid of
face thumbnails each captioned with a name — and turns it into the same
``{name: [embedding]}`` reference map those paths produce. The face under each
tile is detected and embedded; the caption of the tile is read with macOS'
Vision OCR; the two are paired by position. The resulting references are fed to
the existing :func:`pyimgtag.face.naming.match_clusters_to_references` matcher.

Layering / testability:
  - :func:`pair_faces_with_names` is **pure** (geometry only) and unit-tested
    with synthetic boxes — it is the heart of the screenshot→name mapping.
  - :func:`recognize_text` wraps Apple's Vision framework (pyobjc, macOS only)
    and is mocked in tests; it raises :class:`OcrUnavailableError` off-macOS or
    when the ``[ocr]`` extra is missing.
  - :func:`capture_people_screenshot` drives Photos + ``screencapture`` for the
    ``--live`` mode; best-effort, macOS only, not exercised in CI.
  - :func:`build_references_from_screenshot` ties them together and additionally
    needs the ``[face]`` extra (the same detector/encoder as ``faces scan``).

All Vision bounding boxes are normalized ``[0, 1]`` with a *bottom-left* origin;
face detections come back in resized-image pixels. Everything is converted to
normalized *top-left* coordinates before pairing so the two never collide.
"""

from __future__ import annotations

import logging
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

# Where the name of a face may be, in widths and heights of the face box. Photos
# shows the face in the middle of a tile. Photos 12 prints the name over the
# picture at its lower left; a name under the tile is accepted too. On the pages
# measured, the face box takes up 0.63 to 0.76 of the width of a tile, and these
# limits hold down to 0.5. They are narrower than a tile, so that two faces side by
# side cannot both have the same text.
_MAX_NAME_BELOW = 0.8  # from the bottom of the face down to the middle of the name
_MAX_NAME_ABOVE = 0.5  # the same upwards, for a picture that is cropped tightly
_MAX_NAME_START_LEFT = 1.1  # from the middle of the face to the start of the name
_MAX_NAME_START_RIGHT = 0.25
# A single text in the last row can be the "Finding People" that Photos prints below
# it, about 1.6 text heights above the end of the tile for a name and 2.8 below it
# for that text. The end of the tile is 0.33 to 0.5 of the face box below the face,
# so the limit has a part for the face and one for the text. It is on the strict
# side: a missing name is better than a wrong one.
_MAX_SINGLE_NAME_BELOW = 0.33
_MAX_SINGLE_NAME_BELOW_TEXT = 0.4

# The next ones are in text heights. Photos prints that text about four below the
# line of the names, at every zoom level.
_SAME_LINE = 0.75
_NEXT_LINE = (2.5, 6.0)  # where that text is, seen from a name of the last row
_SAME_PLACE_IN_TILE = 1.5
_SAME_TEXT = 1.2  # a smaller gap does not separate two names
_SAME_COLUMN = 0.75  # for the start or the middle of two names

_OCR_INSTALL_HINT = (
    "Screen OCR needs macOS and the [ocr] extra. Install with: pip install 'pyimgtag[ocr]'"
)


class OcrUnavailableError(RuntimeError):
    """Raised when macOS Vision OCR (or screen capture) cannot be used."""


@dataclass
class OcrText:
    """One recognized text run, in normalized top-left ``[0, 1]`` coordinates."""

    text: str
    x: float
    y: float
    w: float
    h: float

    @property
    def center_x(self) -> float:
        return self.x + self.w / 2

    @property
    def center_y(self) -> float:
        return self.y + self.h / 2


@dataclass
class _NormBox:
    """A normalized top-left face box plus its source detection index."""

    index: int
    x: float
    y: float
    w: float
    h: float

    @property
    def center_x(self) -> float:
        return self.x + self.w / 2

    @property
    def center_y(self) -> float:
        return self.y + self.h / 2

    @property
    def bottom(self) -> float:
        return self.y + self.h


def recognize_text(image_path: str | Path, *, languages: list[str] | None = None) -> list[OcrText]:
    """Run Apple's Vision OCR over *image_path* and return recognized text runs.

    Args:
        image_path: Image to read (a PNG screenshot, typically).
        languages: Optional BCP-47 hints, e.g. ``["ru-RU", "en-US"]``. Passing
            the right languages markedly improves non-Latin (e.g. Cyrillic)
            recognition over Vision's Latin-leaning default.

    Returns:
        Text runs in normalized top-left ``[0, 1]`` coordinates, in Vision's
        order.

    Raises:
        OcrUnavailableError: Off macOS, when the ``[ocr]`` extra is missing, or
            when Vision reports an error.
        FileNotFoundError: If *image_path* does not exist.
    """
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Image not found: {path}")

    try:
        import Quartz  # noqa: F401  (imported for its side-effect of loading CoreGraphics)
        import Vision
        from Foundation import NSURL
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise OcrUnavailableError(f"{_OCR_INSTALL_HINT} ({exc})") from exc

    url = NSURL.fileURLWithPath_(str(path))
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    request = Vision.VNRecognizeTextRequest.alloc().init()
    # Accurate level + language correction: we want clean names, not speed.
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    if languages:
        request.setRecognitionLanguages_(languages)

    success, error = handler.performRequests_error_([request], None)
    if not success:
        raise OcrUnavailableError(f"Vision OCR failed: {error}")

    out: list[OcrText] = []
    for obs in request.results() or []:
        candidates = obs.topCandidates_(1)
        if not candidates:
            continue
        text = candidates[0].string()
        if not text:
            continue
        box = obs.boundingBox()  # normalized, bottom-left origin
        ox = float(box.origin.x)
        oy = float(box.origin.y)
        bw = float(box.size.width)
        bh = float(box.size.height)
        # bottom-left → top-left: y_top = 1 - (origin.y + height)
        out.append(OcrText(text=str(text), x=ox, y=1.0 - (oy + bh), w=bw, h=bh))
    return out


def _resized_dims(width: int, height: int, max_dim: int) -> tuple[float, float]:
    """Mirror :func:`pyimgtag.face.detection._load_and_resize` scaling.

    Face bboxes are stored in the *resized* image's pixel space, so to normalize
    them we need the same dimensions the detector saw.
    """
    longest = max(width, height)
    if longest > max_dim:
        scale = max_dim / longest
        return width * scale, height * scale
    return float(width), float(height)


def pair_faces_with_names(
    faces: list[tuple[float, float, float, float]],
    texts: list[OcrText],
) -> list[tuple[int, str]]:
    """Pair each face with the caption of its own tile (pure geometry).

    The caption is over the lower part of the picture or under the tile. All
    captions in a row of tiles are on one line. Other text on the page, such as the
    "Finding People" below the last row, must not become a name: a wrong name goes
    to a whole cluster. So a face gets no name when it is not clear which text is
    its caption.

    Args:
        faces: Normalized top-left ``(x, y, w, h)`` boxes, one per detected face.
        texts: Recognized text runs (normalized top-left).

    Returns:
        ``(face_index, name)`` pairs, sorted by ``face_index``. Faces with no
        caption of their own (unnamed tiles) are omitted, and so is a caption
        that could belong to two faces.
    """
    texts = [t for t in texts if t.text.strip()]
    boxes = [_NormBox(i, x, y, w, h) for i, (x, y, w, h) in enumerate(faces)]
    if not texts or not boxes:
        return []
    # Text further left belongs to the sidebar.
    grid_left = min(box.center_x - _MAX_NAME_START_LEFT * box.w for box in boxes)
    texts = [t for t in texts if t.x >= grid_left]

    rows = _rows_of_tiles(boxes)
    lines = [_name_line(row, texts) for row in rows]
    if len(lines[-1]) == 1 and not _is_name_in_last_row(rows, lines, texts):
        lines[-1] = []

    pairs: list[tuple[int, str]] = []
    for row, line in zip(rows, lines, strict=True):
        owners = [[box for box in row if _may_be_name_of(box, run[0])] for run in line]
        for box in row:
            own = [run for run, faces_of in zip(line, owners, strict=True) if faces_of == [box]]
            if len(own) == 1:
                pairs.append((box.index, " ".join(part.text.strip() for part in own[0])))
    return sorted(pairs)


def _may_be_name_of(box: _NormBox, text: OcrText) -> bool:
    below = (text.center_y - box.bottom) / box.h
    return -_MAX_NAME_ABOVE <= below <= _MAX_NAME_BELOW and _starts_in_tile_of(box, text)


def _starts_in_tile_of(box: _NormBox, text: OcrText) -> bool:
    start = (text.x - box.center_x) / box.w
    return -_MAX_NAME_START_LEFT <= start <= _MAX_NAME_START_RIGHT


def _rows_of_tiles(boxes: list[_NormBox]) -> list[list[_NormBox]]:
    """Return the faces in rows, from top to bottom."""
    rows: list[list[_NormBox]] = []
    for box in sorted(boxes, key=lambda b: b.center_y):
        if rows and box.center_y - _middle(rows[-1]) <= box.h * 0.6:
            rows[-1].append(box)
        else:
            rows.append([box])
    return rows


def _middle(row: list[_NormBox]) -> float:
    return median(box.center_y for box in row)


def _aspect(row: list[_NormBox]) -> float:
    """Return what turns a height into the same length as a width: face boxes are square."""
    return median(box.w / box.h for box in row)


def _name_line(row: list[_NormBox], texts: list[OcrText]) -> list[list[OcrText]]:
    """Return the line of text that has the names of a row of tiles.

    It is the one with the most texts, or the upper one of two. The texts of tiles
    without a face count too, such as the name of a pet. Each entry is one text, as
    a list of its parts from left to right.
    """
    top = median(box.bottom - _MAX_NAME_ABOVE * box.h for box in row)
    end = median(box.bottom + _MAX_NAME_BELOW * box.h for box in row)
    aspect = _aspect(row)
    lines: list[list[OcrText]] = []
    for text in sorted(texts, key=lambda t: t.center_y):
        if not top <= text.center_y <= end:
            continue
        if lines and text.center_y - lines[-1][0].center_y <= text.h * _SAME_LINE:
            lines[-1].append(text)
        else:
            lines.append([text])
    best: list[list[OcrText]] = []
    for line in lines:
        runs: list[list[OcrText]] = []
        for text in sorted(line, key=lambda t: t.x):
            if runs and text.x - (runs[-1][-1].x + runs[-1][-1].w) < text.h * aspect * _SAME_TEXT:
                runs[-1].append(text)
            else:
                runs.append([text])
        if len(runs) > len(best):
            best = runs
    return best


def _is_name_in_last_row(
    rows: list[list[_NormBox]], lines: list[list[list[OcrText]]], texts: list[OcrText]
) -> bool:
    """Tell the only text of the last row from a text below the tiles.

    It is a name when the text below the tiles is there too, further down. If not,
    and there are names in other rows, it has to be as far below the faces as they
    are. Under a name of the same column it has to line up with it, and otherwise it
    has to be close to the face.
    """
    ((text, *_),) = lines[-1]
    near, far = (text.center_y + text.h * part for part in _NEXT_LINE)
    if any(near <= other.center_y <= far for other in texts):
        return True
    others = [(row, line) for row, line in zip(rows[:-1], lines[:-1], strict=True) if line]
    if others:
        place = median(line[0][0].center_y - _middle(row) for row, line in others)
        if abs(text.center_y - _middle(rows[-1]) - place) > text.h * _SAME_PLACE_IN_TILE:
            return False
    slack = text.h * _aspect(rows[-1]) * _SAME_COLUMN
    for box in rows[-1]:
        if not _may_be_name_of(box, text):
            continue
        column = [
            name for _row, line in others for name, *_ in line if _starts_in_tile_of(box, name)
        ]
        if column:
            return any(
                min(abs(text.x - name.x), abs(text.center_x - name.center_x)) <= slack
                for name in column
            )
        limit = _MAX_SINGLE_NAME_BELOW * box.h + _MAX_SINGLE_NAME_BELOW_TEXT * text.h
        if text.center_y - box.bottom > limit:
            return False
    return True


def build_references_from_screenshot(
    image_path: str | Path,
    *,
    max_dim: int = 1280,
    model: str = "hog",
    num_jitters: int = 1,
    languages: list[str] | None = None,
) -> dict[str, list[np.ndarray]]:
    """Detect + embed faces in a People-view screenshot and label them by OCR.

    Returns ``{person_name: [embedding, ...]}`` ready for
    :func:`pyimgtag.face.naming.match_clusters_to_references`. Needs both the
    ``[face]`` and ``[ocr]`` extras at runtime.
    """
    from collections import defaultdict

    from pyimgtag.face.detection import _load_and_resize
    from pyimgtag.face.embedding import detect_and_encode

    path = Path(image_path)
    detections = detect_and_encode(path, max_dim=max_dim, model=model, num_jitters=num_jitters)
    if not detections:
        logger.warning("screenshot %s: no faces detected", path)
        return {}

    img = _load_and_resize(path, max_dim)
    rw, rh = float(img.width), float(img.height)

    norm_faces: list[tuple[float, float, float, float]] = []
    for det, _emb in detections:
        norm_faces.append((det.bbox_x / rw, det.bbox_y / rh, det.bbox_w / rw, det.bbox_h / rh))

    texts = recognize_text(path, languages=languages)
    pairs = pair_faces_with_names(norm_faces, texts)

    refs: dict[str, list[np.ndarray]] = defaultdict(list)
    for face_index, name in pairs:
        if not name:
            continue
        _det, embedding = detections[face_index]
        if embedding is None:
            continue
        refs[name].append(embedding)
    return dict(refs)


def _photos_window_id(quartz) -> int | None:
    """Return the window number of Apple Photos' largest normal window, or None.

    Uses the on-screen window list so we can capture by **window id** rather than
    by screen rectangle — robust on multi-display setups where the window lives
    at negative global coordinates (a rectangle capture with `screencapture -R`
    fails there). ``quartz`` is injected so the geometry is unit-testable with a
    fake module.
    """
    options = quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements
    windows = quartz.CGWindowListCopyWindowInfo(options, quartz.kCGNullWindowID) or []
    best_id: int | None = None
    best_area = -1.0
    for w in windows:
        if w.get("kCGWindowOwnerName") != "Photos":
            continue
        # Layer 0 = a normal app window; skip menubar items, panels, tooltips.
        if w.get("kCGWindowLayer", 0) != 0:
            continue
        bounds = w.get("kCGWindowBounds", {})
        area = float(bounds.get("Width", 0)) * float(bounds.get("Height", 0))
        if area > best_area and w.get("kCGWindowNumber") is not None:
            best_area = area
            best_id = int(w["kCGWindowNumber"])
    return best_id


def capture_people_screenshot(out_path: str | Path) -> Path:
    """Bring Apple Photos forward and screenshot its window (macOS, best-effort).

    Activates Photos, finds its window via CoreGraphics, and captures **that
    window by id** (`screencapture -l`) — which works regardless of which display
    the window is on, including secondary displays at negative coordinates. The
    caller is responsible for having the People album visible. Returns the
    written path.

    Raises:
        OcrUnavailableError: Off macOS, when the ``[ocr]`` extra is missing, or
            if Photos / ``screencapture`` fail (e.g. missing Screen Recording
            permission, or no Photos window open).
    """
    import sys

    if sys.platform != "darwin":
        raise OcrUnavailableError("Live capture needs macOS (Apple Photos + screencapture).")

    out = Path(out_path)
    try:
        import Quartz
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise OcrUnavailableError(f"{_OCR_INSTALL_HINT} ({exc})") from exc

    try:
        subprocess.run(  # nosec B603 B607
            ["osascript", "-e", 'tell application "Photos" to activate'],
            check=True,
            capture_output=True,
            timeout=15,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise OcrUnavailableError(f"Could not bring Apple Photos to the front: {exc}") from exc

    window_id = _photos_window_id(Quartz)
    if window_id is None:
        raise OcrUnavailableError(
            "No Apple Photos window found. Open Photos and show the People album, "
            "then retry --live (or pass --screenshot with a saved screenshot)."
        )

    try:
        # -l <id>: capture exactly that window; -o: no window shadow.
        subprocess.run(  # nosec B603 B607
            ["screencapture", "-x", "-o", "-l", str(window_id), str(out)],
            check=True,
            capture_output=True,
            timeout=30,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise OcrUnavailableError(
            f"Could not capture the Photos window: {exc}. If this persists, grant "
            "Screen Recording permission to your terminal under System Settings → "
            "Privacy & Security → Screen Recording, then retry."
        ) from exc
    if not out.is_file():
        raise OcrUnavailableError("screencapture produced no file.")
    return out
