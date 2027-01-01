"""Review UI routes as a reusable APIRouter factory."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from pyimgtag.progress_db import ProgressDB

logger = logging.getLogger(__name__)

_THUMB_DIR = Path.home() / ".cache" / "pyimgtag" / "thumbs"

_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

try:
    from pydantic import BaseModel as _BaseModel

    class _TagsBody(_BaseModel):
        file_path: str
        tags: list[str]

    class _CleanupBody(_BaseModel):
        file_path: str
        cleanup_class: Literal["keep", "review", "delete"] | None

except ImportError:  # pragma: no cover - pydantic ships with fastapi (review extra)
    _TagsBody = None  # type: ignore[assignment,misc]
    _CleanupBody = None  # type: ignore[assignment,misc]


def render_review_html(api_base: str = "") -> str:
    """Return the review UI HTML with the given API base prefix."""
    from pyimgtag.webapp.nav import NAV_STYLES, render_nav
    from pyimgtag.webapp.templating import Markup, render

    return render(
        "review.html",
        api_base=Markup(api_base),
        nav=Markup(render_nav("review")),
        nav_styles=Markup(NAV_STYLES),
    )


def _thumb_via_sips(image_path: str, size: int) -> bytes | None:
    """Render a HEIC/HEIF thumbnail via macOS ``sips`` when PIL can't decode it."""
    import subprocess  # nosec B404
    import tempfile
    from pathlib import Path as _P

    if not _P(image_path).is_file():
        return None
    try:
        import shutil

        if not shutil.which("sips"):
            return None
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            proc = subprocess.run(  # noqa: S603  # nosec B603 B607
                ["sips", "-s", "format", "jpeg", "-Z", str(size), image_path, "--out", tmp_path],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode != 0 or not _P(tmp_path).is_file():
                return None
            data = _P(tmp_path).read_bytes()
            return data if data else None
        finally:
            # Remove the temp file on every exit path — a failing sips run
            # (nonzero exit, timeout, OSError) must not leak orphaned .jpg
            # files in the temp directory.
            _P(tmp_path).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        return None


def _thumb_via_ffmpeg(video_path: str, size: int) -> bytes | None:
    """Extract a single frame from a video clip as a JPEG thumbnail via ffmpeg."""
    import shutil
    import subprocess  # nosec B404
    import tempfile
    from pathlib import Path as _P

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        from PIL import Image

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            tmp_path = tf.name
        try:
            proc = subprocess.run(  # nosec B603
                [
                    ffmpeg,
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-ss",
                    "0.5",
                    "-i",
                    video_path,
                    "-frames:v",
                    "1",
                    "-q:v",
                    "4",
                    "-y",
                    tmp_path,
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
            if (
                proc.returncode != 0
                or not _P(tmp_path).exists()
                or _P(tmp_path).stat().st_size == 0
            ):
                return None
            with Image.open(tmp_path) as img:
                img.thumbnail((size, size), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=75)
                return buf.getvalue()
        finally:
            _P(tmp_path).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        return None


def _make_thumbnail(image_path: str, size: int) -> bytes | None:
    """Return cached JPEG thumbnail bytes. Returns None on any failure."""
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        return None

    with contextlib.suppress(ImportError):
        from pillow_heif import register_heif_opener  # type: ignore[import-untyped]

        register_heif_opener()  # pragma: no cover - only runs with the [heic] extra

    cache_key = hashlib.sha256(f"{image_path}:{size}".encode()).hexdigest()
    cache_path = _THUMB_DIR / f"{cache_key}.jpg"

    try:
        if cache_path.exists():
            return cache_path.read_bytes()
    except OSError as exc:
        logger.debug("thumbnail cache read skipped for %s: %s", cache_path, exc)

    data: bytes | None = None
    try:
        with Image.open(image_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img) or raw_img
            img.thumbnail((size, size), Image.Resampling.LANCZOS)
            img_rgb = img.convert("RGB")
            buf = io.BytesIO()
            img_rgb.save(buf, format="JPEG", quality=75)
            data = buf.getvalue()
    except (OSError, UnidentifiedImageError):
        pass  # nosec B110 — fall through to sips fallback below
    except Exception as exc:  # noqa: BLE001 — catch-all for PIL/HEIC decode failures
        # Best-effort: fall through to the sips path / placeholder, but leave a
        # breadcrumb so a systemic decode regression is discoverable in debug logs.
        logger.debug("thumbnail decode failed for %s: %s", image_path, exc)

    # PIL failed (likely HEIC without pillow-heif installed, RAW, or video) —
    # try macOS sips, RAW preview extraction, or ffmpeg keyframe extraction.
    from pyimgtag.raw_converter import is_raw, raw_to_jpeg

    lower_path = image_path.lower()
    if data is None and lower_path.endswith((".heic", ".heif")):
        data = _thumb_via_sips(image_path, size)
    elif data is None and is_raw(image_path):
        try:
            tmp_raw = raw_to_jpeg(image_path)
        except Exception as exc:  # noqa: BLE001 — no picture is the documented answer
            logger.debug("no RAW preview for %s: %s", image_path, exc)
            tmp_raw = None
        if tmp_raw is not None:
            try:
                with Image.open(tmp_raw) as raw_img:
                    img = ImageOps.exif_transpose(raw_img) or raw_img
                    img.thumbnail((size, size), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    img.convert("RGB").save(buf, format="JPEG", quality=75)
                    data = buf.getvalue()
            except Exception as exc:  # noqa: BLE001
                logger.debug("RAW thumbnail decode failed for %s: %s", image_path, exc)
            finally:
                with contextlib.suppress(OSError):
                    tmp_raw.unlink(missing_ok=True)
                    tmp_raw.parent.rmdir()
    elif data is None and lower_path.endswith(tuple(_VIDEO_MIME_BY_SUFFIX)):
        data = _thumb_via_ffmpeg(image_path, size)

    if data is None:
        return None

    import os
    import tempfile

    tmp_name: str | None = None
    try:
        _THUMB_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".thumb-", suffix=".tmp", dir=_THUMB_DIR)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, cache_path)
    except OSError as exc:
        logger.debug("thumbnail cache write skipped for %s: %s", cache_path, exc)
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
    return data


def _serve_original(safe_path: str) -> tuple[bytes, str] | None:
    """Return (bytes, media_type) for the original file, or None on failure.

    Runs synchronously — always call via asyncio.to_thread from async handlers.
    """
    from pathlib import Path as _P

    try:
        p = _P(safe_path)
        if not p.is_file():
            return None
        suffix = p.suffix.lower()
        if suffix in _MIME_BY_SUFFIX:
            return p.read_bytes(), _MIME_BY_SUFFIX[suffix]
        if suffix in _VIDEO_MIME_BY_SUFFIX:
            return p.read_bytes(), _VIDEO_MIME_BY_SUFFIX[suffix]
    except OSError:
        return None
    # HEIC / RAW — decode to a high-quality JPEG the browser can render.
    data = _make_thumbnail(safe_path, 4000)
    if data is None:
        return None
    return data, "image/jpeg"


#: Media types for the clips `run --include-video` can put in the DB.
_VIDEO_MIME_BY_SUFFIX = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
}


def _read_video_range(safe_path: str, range_header: str | None) -> tuple | None:
    """Return ``(chunk, media_type, start, end, total)`` for a video read.

    Range support is not a nicety here: Safari refuses to play a ``<video>``
    source that answers a range request with the whole file, and a long clip
    served whole would buffer entirely before playing anywhere.

    ``safe_path`` must already be the DB-stored path -- see the caller.
    """
    from pathlib import Path as _P

    try:
        path = _P(safe_path)
        if not path.is_file():
            return None
        media_type = _VIDEO_MIME_BY_SUFFIX.get(path.suffix.lower())
        if media_type is None:
            return None
        total = path.stat().st_size
    except OSError:
        return None

    if total == 0:
        return b"", media_type, 0, 0, 0

    _MAX_OPEN_RANGE_CHUNK = 4 * 1024 * 1024  # 4 MiB cap on open-ended Range: bytes=N-
    start, end = 0, total - 1
    if range_header and range_header.startswith("bytes="):
        spec = range_header.removeprefix("bytes=").split(",")[0].strip()
        first, _, last = spec.partition("-")
        try:
            if first:
                start = int(first)
                if last:
                    end = int(last)
                else:
                    end = min(total - 1, start + _MAX_OPEN_RANGE_CHUNK - 1)
            elif last:
                # A suffix range ("bytes=-500") asks for the final N bytes.
                start = max(0, total - int(last))
        except ValueError:
            start, end = 0, total - 1
    # Clamp rather than reject, and always cap chunk size so a wide range
    # cannot pull a multi-GB video into memory at once.
    start = max(0, min(start, max(0, total - 1)))
    end = max(start, min(end, total - 1, start + _MAX_OPEN_RANGE_CHUNK - 1))

    try:
        with path.open("rb") as handle:
            handle.seek(start)
            chunk = handle.read(end - start + 1)
    except OSError:
        return None
    return chunk, media_type, start, end, total


def build_review_router(db: ProgressDB, api_base: str = "") -> Any:
    """Build and return a FastAPI APIRouter with all review UI routes.

    Args:
        db: An open ProgressDB instance.
        api_base: URL prefix inserted into the HTML (e.g. ``"/review"`` or ``""``).

    Returns:
        A configured APIRouter ready to be included in a FastAPI app.

    Raises:
        ImportError: If fastapi is not installed.
    """
    try:
        from fastapi import APIRouter, Body, Header, Query, Response
        from fastapi.responses import FileResponse, HTMLResponse
    except ImportError as exc:
        raise ImportError(
            "fastapi and uvicorn are required for the review UI. "
            "Install with: pip install 'pyimgtag[review]'"
        ) from exc

    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return render_review_html(api_base)

    @router.get("/api/stats")
    async def get_stats() -> dict:
        return db.get_stats()

    @router.get("/api/images")
    async def list_images(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0, le=(1 << 63) - 1),
        cleanup: str | None = Query(default=None),
        status: str | None = Query(default=None),
        sort: str = Query(default="path_asc"),
        file: str | None = Query(default=None, description="Single absolute path"),
    ) -> dict:
        # ``?file=<path>`` is used by the dashboard click-through to deep-link
        # into a single record; bypass pagination + cleanup filters in that
        # case and return either one item or an empty list.
        if file is not None:
            row = db.get_image(file)
            items = [row] if row is not None else []
            return {"items": items, "total": len(items), "limit": 1, "offset": 0}
        items = db.get_images(
            limit=limit, offset=offset, status=status, cleanup_class=cleanup, sort=sort
        )
        total = db.count_images(status=status, cleanup_class=cleanup)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @router.get("/thumbnail")
    async def get_thumbnail(
        path: str = Query(..., description="Absolute path to the image file"),
        size: int = Query(default=200, ge=50, le=4000),
    ):
        """Return a cached JPEG thumbnail for an image in the progress DB.

        ``path`` is used purely as a DB lookup key — the request value never
        reaches ``Image.open``; the read uses the DB-stored path. Returns 404
        when the row is missing or the image cannot be decoded.
        """
        # Use the request value purely as a DB lookup key; the actual
        # filesystem read uses the path the DB stored when pyimgtag
        # processed the image. This keeps user input out of Image.open().
        # Resolve via tagging OR judging tables so judged-but-untagged images
        # (the whole Judge grid, typically) still get a preview.
        safe_path = db.get_known_file_path(path)
        if safe_path is None:
            return Response(status_code=404)
        # PIL decode + JPEG encode are CPU/IO-bound; run off the event loop
        # so concurrent requests (stats, pagination) are never blocked.
        data = await asyncio.to_thread(_make_thumbnail, safe_path, size)
        if data is None:
            return Response(status_code=404)
        return Response(content=data, media_type="image/jpeg")

    @router.get("/video")
    async def get_video(
        # Taken as a header parameter rather than off a Request object:
        # this module uses `from __future__ import annotations` and imports
        # fastapi inside this factory, so a `request: Request` annotation is
        # an unresolvable string and FastAPI reads it as a query field.
        range_header: str | None = Header(default=None, alias="Range"),
        path: str = Query(..., description="Absolute path to the video file"),
    ):
        """Stream a video clip for the lightbox player.

        Exactly the rule the thumbnail and original endpoints follow: the query
        parameter is only a DB lookup key, and every filesystem operation uses
        the path pyimgtag itself stored. A path that is not in the DB is a 404,
        so this cannot read an arbitrary file.
        """
        safe_path = db.get_known_file_path(path)
        if safe_path is None:
            return Response(status_code=404)

        result = await asyncio.to_thread(_read_video_range, safe_path, range_header)
        if result is None:
            return Response(status_code=404)
        chunk, media_type, start, end, total = result

        if total == 0:
            return Response(
                content=b"",
                media_type=media_type,
                headers={"Accept-Ranges": "bytes", "Content-Length": "0"},
                status_code=200,
            )

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(len(chunk)),
            "Content-Range": f"bytes {start}-{end}/{total}",
        }
        partial = bool(range_header and range_header.startswith("bytes=")) or not (
            start == 0 and end == total - 1
        )
        return Response(
            content=chunk,
            media_type=media_type,
            headers=headers,
            status_code=206 if partial else 200,
        )

    @router.get("/original")
    async def get_original(
        path: str = Query(..., description="Absolute path to the image file"),
    ):
        """Stream the original image bytes for the lightbox / "view source" link.

        Path must already be present in the progress DB; arbitrary filesystem
        reads are refused. HEIC and RAW originals are decoded to JPEG on the
        fly because most browsers can't render them natively.

        The query parameter is used purely as a lookup key against the DB.
        All filesystem operations downstream use the path string returned
        by ``db.get_image`` (i.e. the value pyimgtag itself stored when it
        scanned the file), so the request-controlled value never reaches
        ``open()`` / ``Path.is_file()``.
        """
        # ``safe_path`` is the DB-stored path (tagging or judging table); not
        # derived from the HTTP request.
        safe_path = db.get_known_file_path(path)
        if safe_path is None:
            return Response(status_code=404)
        p = Path(safe_path)
        video_mime = _VIDEO_MIME_BY_SUFFIX.get(p.suffix.lower())
        if video_mime is not None:
            try:
                is_file = p.is_file()
            except OSError:
                return Response(status_code=404)
            if not is_file:
                return Response(status_code=404)
            return FileResponse(p, media_type=video_mime)
        # File I/O and PIL decode are blocking — run off the event loop so
        # concurrent requests (stats, pagination) are never stalled.
        result = await asyncio.to_thread(_serve_original, safe_path)
        if result is None:
            return Response(status_code=404)
        data, media_type = result
        return Response(content=data, media_type=media_type)

    @router.post("/api/open-in-photos")
    async def open_in_photos(
        path: str = Query(..., description="Absolute path to the image file"),
    ) -> dict:
        """Activate Apple Photos and reveal the matching item.

        Looks the path up in the progress DB so the request value never
        reaches the AppleScript layer; only the DB-stored path is passed
        to ``reveal_in_photos``. Returns ``{"ok": true}`` on success or
        ``{"ok": false, "error": "..."}`` with HTTP 200 so the JS can
        gracefully fall back to opening the original bytes.

        The detailed error from ``reveal_in_photos`` (which can include
        an osascript stderr line/column reference) is logged server-side
        and one of these stable category strings is returned to the
        client: ``image_not_found`` (DB lookup failed),
        ``platform_unsupported`` (non-macOS host), ``photos_timeout``
        (osascript exceeded its window), ``automation_denied`` (macOS does
        not let this program control Photos), ``accessibility_denied``,
        ``photo_not_in_library`` (the file is not in Photos.app),
        ``photos_unavailable`` (osascript / AppleScript missing), or
        ``photos_error`` (any other failure); the same mapping as the
        Edit page, from :func:`applescript_writer.categorise_error`. Downstream JS branches on the
        sentinel; the verbose stderr never reaches the browser.
        """
        safe_path = await asyncio.to_thread(db.get_known_file_path, path)
        if safe_path is None:
            return {"ok": False, "error": "image_not_found"}
        from pyimgtag.applescript_writer import reveal_in_photos

        # osascript can take up to its 15 s timeout: keep it off the loop.
        err = await asyncio.to_thread(reveal_in_photos, safe_path)
        if err is None:
            return {"ok": True}
        logger.warning("open-in-photos failed for %s: %s", safe_path, err)
        # Map verbose AppleScript errors onto a small set of stable
        # client-facing categories so a script-level trace never reaches
        # the browser.
        from pyimgtag.applescript_writer import categorise_error

        # The one shared mapping: a photo missing from Photos.app is
        # ``photo_not_in_library`` here too, not ``photos_unavailable``.
        return {"ok": False, "error": categorise_error(err)}

    @router.patch("/api/images/tags")
    async def update_tags(body: _TagsBody = Body(...)) -> dict:
        from pyimgtag.models import normalize_tags

        cleaned = normalize_tags(body.tags, max_tags=20)
        db.update_image_tags(body.file_path, cleaned)
        row = db.get_image(body.file_path)
        if row is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Image not found in DB")
        return row

    @router.patch("/api/images/cleanup")
    async def update_cleanup(body: _CleanupBody = Body(...)) -> dict:
        db.update_image_cleanup(body.file_path, body.cleanup_class)
        row = db.get_image(body.file_path)
        if row is None:
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Image not found in DB")
        return row

    return router
