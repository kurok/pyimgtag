"""Face detection pipeline using face_recognition (dlib)."""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from PIL import Image, ImageOps

from pyimgtag._face_dep_check import _ensure_face_dep
from pyimgtag.heic_converter import convert_heic_to_jpeg, is_heic
from pyimgtag.models import FaceDetection

logger = logging.getLogger(__name__)

_DEFAULT_MAX_DIM = 1280


def _check_face_recognition() -> None:
    """Legacy pre-flight wrapper kept for backward compatibility.

    Existing callers (notably ``pyimgtag.commands.faces``) import this
    helper to bail early with a friendly error before any face work
    starts. The real check now lives in :func:`pyimgtag._face_dep_check
    ._ensure_face_dep` and additionally surfaces a missing
    ``face_recognition_models`` install, which the old check silently
    skipped.
    """
    _ensure_face_dep()


def _load_and_resize(image_path: Path, max_dim: int) -> Image.Image:
    """Load an image, converting HEIC if needed, and resize to fit max_dim."""
    with contextlib.suppress(ImportError):
        import pillow_heif

        pillow_heif.register_heif_opener()  # pragma: no cover

    converted: Path | None = None
    path = image_path
    if is_heic(image_path):
        # convert_heic_to_jpeg with no output_dir hands us a JPEG inside a
        # fresh temp dir that *we* own — clean it up once pixels are loaded.
        # On non-macOS hosts where sips is absent, RuntimeError falls through
        # to Pillow + pillow_heif.
        with contextlib.suppress(RuntimeError):
            converted = convert_heic_to_jpeg(image_path)
            path = converted

    try:
        with Image.open(path) as raw:
            transposed = ImageOps.exif_transpose(raw) or raw
            transposed.load()
            img = transposed.copy()
    finally:
        if converted is not None:
            converted.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                converted.parent.rmdir()  # removes the owned mkdtemp dir only when empty

    # dlib's compute_face_descriptor (encoding) requires 3-channel RGB input,
    # so grayscale ("L") images must be converted too — detection is unaffected.
    if img.mode != "RGB":
        img = img.convert("RGB")  # type: ignore[assignment]

    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / max(w, h)
        new_w = max(1, int(w * scale))
        new_h = max(1, int(h * scale))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)  # type: ignore[assignment]

    return img


def detect_faces(
    image_path: str | Path,
    max_dim: int = _DEFAULT_MAX_DIM,
    model: str = "hog",
    upsample: int = 1,
    min_face_size: int = 0,
) -> list[FaceDetection]:
    """Detect faces in an image and return bounding boxes.

    Args:
        image_path: Path to the image file.
        max_dim: Maximum image dimension (longest side) before detection.
            Smaller values are faster but may miss small faces.
        model: Detection model — "hog" (fast, CPU) or "cnn" (accurate, GPU).
        upsample: How many times to upsample the image before detecting
            (dlib's ``number_of_times_to_upsample``). Higher values find
            smaller / more distant faces but cost roughly 4x time and memory
            per extra level.
        min_face_size: Drop detections whose shorter bounding-box side (in the
            resized image's pixels) is below this many pixels. ``0`` keeps all
            detections. Useful to discard tiny false positives.

    Returns:
        List of FaceDetection objects with bounding box coordinates
        in the coordinate space of the resized image.

    Raises:
        MissingFaceModelsError: If ``face_recognition_models`` is missing.
        ImportError: If face_recognition is not installed.
        FileNotFoundError: If the image file does not exist.
    """
    face_recognition = _ensure_face_dep()
    import numpy as np

    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Image not found: {path}")

    img = _load_and_resize(path, max_dim)
    img_array = np.array(img)

    # face_recognition returns (top, right, bottom, left) tuples
    locations = face_recognition.face_locations(
        img_array, number_of_times_to_upsample=upsample, model=model
    )

    results: list[FaceDetection] = []
    for top, right, bottom, left in locations:
        w = right - left
        h = bottom - top
        if min_face_size and min(w, h) < min_face_size:
            continue
        results.append(
            FaceDetection(
                image_path=str(path),
                bbox_x=left,
                bbox_y=top,
                bbox_w=w,
                bbox_h=h,
                confidence=1.0,
            )
        )

    return results
