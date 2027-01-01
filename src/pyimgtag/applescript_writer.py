"""Write tags and description back to Apple Photos.

Uses the osascript subprocess path by default. The in-process photoscript
path is faster but imports photoscript in the main process, which can
trigger a macOS hiservices crash on some systems — opt in via the
``PYIMGTAG_USE_PHOTOSCRIPT`` env var when you know the host is stable.
Only available on macOS.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import time
from functools import lru_cache
from pathlib import PurePosixPath

from pyimgtag import child_process

_IS_MACOS = sys.platform == "darwin"


@lru_cache(maxsize=None)
def _has_photoscript() -> bool:
    """Return True if photoscript is installed (checked via find_spec, cached).

    Uses importlib.util.find_spec() to avoid triggering module execution.
    On some macOS configurations importing photoscript can crash the process;
    find_spec only inspects the package metadata, making it safe to call anywhere.
    """
    import importlib.util

    return importlib.util.find_spec("photoscript") is not None


def _use_photoscript() -> bool:
    """Return True if the in-process photoscript path should be used.

    Default is False — the safer osascript subprocess path is used. Set
    ``PYIMGTAG_USE_PHOTOSCRIPT=1`` to opt in on hosts where importing
    photoscript is known to be stable. The env var is read on every call
    so tests and users can flip it without restarting the process.
    """
    if not _has_photoscript():
        return False
    return os.environ.get("PYIMGTAG_USE_PHOTOSCRIPT", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


# Standard UUID pattern: 8-4-4-4-12 hex digits.
# Photos uses the filename stem as media item id only when it matches this format.
# Non-matching stems go straight to the O(n) filename scan, avoiding a slow
# AppleScript timeout that occurs when media item id is called with an unknown id.
_UUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)


def _looks_like_uuid(stem: str) -> bool:
    """Return True if *stem* matches the 8-4-4-4-12 hex UUID format used by Photos."""
    return bool(_UUID_RE.match(stem))


def is_applescript_available() -> bool:
    """Return True if AppleScript write-back is available (macOS only).

    AppleScript functionality requires:
    1. Running on macOS
    2. osascript being available on the system path
    """
    if not _IS_MACOS:
        return False
    return shutil.which("osascript") is not None


def _escape_applescript_string(value: str) -> str:
    """Escape a string for safe embedding in an AppleScript string literal.

    Strips NUL bytes, replaces backslashes first, then double-quotes, then
    replaces newlines with spaces.
    """
    value = value.replace("\x00", "")
    value = value.replace("\\", "\\\\")
    value = value.replace('"', '\\"')
    # Newlines are not valid inside AppleScript string literals; replace with a space.
    value = value.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return value


def photos_library_id(file_path: str) -> str | None:
    """Return the Photos id of *file_path*, or None when the path does not give one.

    Only an original in a ``.photoslibrary`` package has its id as file name. The
    name of every other file says nothing certain: Photos can have a different
    picture of the same name.
    """
    path = PurePosixPath(file_path)
    in_library = any(part.lower().endswith(".photoslibrary") for part in path.parts[:-1])
    if in_library and ".." not in path.parts and _looks_like_uuid(path.stem):
        return path.stem
    return None


def _filename_scan_block(safe_file_name: str, indent: str = "    ") -> str:
    """Return an AppleScript fragment that takes the first photo of that filename."""
    i = indent
    return (
        f'{i}set _results to (every media item whose filename = "{safe_file_name}")\n'
        f"{i}if (count of _results) is 0 then\n"
        f'{i}    error "Photo not found: {safe_file_name}"\n'
        f"{i}end if\n"
        f"{i}set theItem to item 1 of _results\n"
    )


def _id_lookup_block(uuid: str, otherwise: str, indent: str = "    ") -> str:
    """Return AppleScript that binds ``theItem`` to the media item with that id.

    It tries in order, and runs the script lines *otherwise* when nothing matches:

    1. ``<UUID>/L0/001`` — the full PHAsset localIdentifier; the form that
       resolves reliably across Photos versions (the bare UUID does not on
       some builds, which is what made "open in Photos" fail).
    2. the bare ``<UUID>`` — kept for versions where it works.
    3. ``every media item whose id begins with <UUID>`` — catches edited /
       burst renditions whose suffix is not ``/L0/001`` (best-effort; wrapped
       so unsupported builds fall through). They are renditions of the *same*
       asset, so taking the first is safe.
    """
    i = indent
    return (
        f"{i}set theItem to missing value\n"
        f"{i}try\n"
        f'{i}    set theItem to media item id "{uuid}/L0/001"\n'
        f"{i}end try\n"
        f"{i}if theItem is missing value then\n"
        f"{i}    try\n"
        f'{i}        set theItem to media item id "{uuid}"\n'
        f"{i}    end try\n"
        f"{i}end if\n"
        f"{i}if theItem is missing value then\n"
        f"{i}    set _results to {{}}\n"
        f"{i}    try\n"
        f'{i}        set _results to (every media item whose id begins with "{uuid}")\n'
        f"{i}    end try\n"
        f"{i}    if (count of _results) > 0 then\n"
        f"{i}        set theItem to item 1 of _results\n"
        f"{i}    else\n"
        f"{otherwise}"
        f"{i}    end if\n"
        f"{i}end if\n"
    )


def _lookup_block(file_name: str, indent: str = "    ") -> str:
    """Return AppleScript that binds ``theItem`` to the matching media item.

    The tricky case is an Apple Photos *library* original, whose on-disk path
    is ``.../originals/X/<UUID>.<ext>``. There the stem is the asset's
    localIdentifier prefix — but Photos' ``filename`` property is the photo's
    *original* import name (e.g. ``IMG_1234.HEIC``), so scanning for
    ``<UUID>.<ext>`` never matches. A UUID stem is therefore resolved by
    media-item id first (:func:`_id_lookup_block`), then by a filename scan.

    Non-UUID stems go straight to the filename scan, avoiding the slow
    AppleScript timeout that ``media item id`` incurs for an unknown id.

    The name can belong to another photo, so a deletion must not use this.
    """
    stem = PurePosixPath(file_name).stem
    safe_file_name = _escape_applescript_string(file_name)
    if not _looks_like_uuid(stem):
        return _filename_scan_block(safe_file_name, indent)
    return _id_lookup_block(stem, _filename_scan_block(safe_file_name, indent + "        "), indent)


def _build_applescript(
    file_name: str,
    tags: list[str],
    summary: str | None,
    title: str | None = None,
) -> str:
    """Build the AppleScript source to set keywords, description, and title on a photo.

    Args:
        file_name: The bare filename (no directory path) used to locate the photo.
        tags: List of keyword strings to set.
        summary: Optional description string. Omitted from the script when None.
        title: Optional title string. Omitted from the script when None.

    Returns:
        AppleScript source string ready to pass to ``osascript -e``.
    """
    escaped_tags = [f'"{_escape_applescript_string(t)}"' for t in tags]
    tag_list = "{" + ", ".join(escaped_tags) + "}"

    description_line = ""
    if summary is not None:
        safe_summary = _escape_applescript_string(summary)
        description_line = f'\n    set description of theItem to "{safe_summary}"'

    title_line = ""
    if title is not None:
        safe_title = _escape_applescript_string(title)
        title_line = f'\n    set name of theItem to "{safe_title}"'

    lookup = _lookup_block(file_name)

    return (
        'tell application "Photos"\n'
        + lookup
        + f"    set keywords of theItem to {tag_list}"
        + description_line
        + title_line
        + "\nend tell"
    )


def _write_via_photoscript(
    file_name: str,
    tags: list[str],
    summary: str | None,
    title: str | None = None,
) -> str | None:
    """Write to Photos using photoscript library."""
    import photoscript as _ps

    try:
        photos_app = _ps.PhotosLibrary()
        stem = PurePosixPath(file_name).stem
        if not _looks_like_uuid(stem):
            # Non-UUID filename: skip photoscript UUID lookup to avoid a slow timeout.
            # The caller will fall through to osascript filename scan.
            return f"No Photos item found with filename: {file_name}"
        try:
            photo = photos_app.photo(uuid=stem)
        except Exception:
            return f"No Photos item found with filename: {file_name}"
        photo.keywords = tags
        if summary is not None:
            photo.description = summary
        if title is not None:
            photo.title = title
        return None
    except Exception as exc:
        return f"photoscript error: {exc}"


class PhotosError(str):
    """An Apple Photos / osascript failure that is still a plain message.

    A ``str`` subclass, so every caller that prints or compares the returned
    error keeps working, with two extra attributes:

    Attributes:
        category: One of the stable labels from :func:`categorise_error`
            (what the web UI shows instead of raw AppleScript text).
        detail: The underlying stderr or exception text, without the
            "AppleScript error (exit N):" framing; may be empty.
        kind: How the failure happened, set by :func:`_run_osascript`:
            ``"timeout"``, ``"launch"`` (osascript could not be started) or
            ``"exit"`` (non-zero exit); ``"other"`` for errors raised before
            osascript runs. Callers branch on this, never on the wording.
    """

    category: str
    detail: str
    kind: str

    def __new__(cls, message: str, detail: str = "", kind: str = "other") -> PhotosError:
        obj = super().__new__(cls, message)
        # A timeout is a timeout whatever its wording; everything else is
        # classified from the message.
        obj.category = "photos_timeout" if kind == "timeout" else categorise_error(message)
        obj.detail = detail
        obj.kind = kind
        return obj


_CODE_ONLY_2700_RE = re.compile(r"^applescript error(?:\s*\(exit \d+\))?:\s*\(-2700\)$")
_OSASCRIPT_STDIN_THRESHOLD = 65536

_OSASCRIPT = "/usr/bin/osascript"


def categorise_error(err: str) -> str:
    """Collapse a verbose Photos/AppleScript error onto a stable category.

    The browser only ever sees one of: ``platform_unsupported``,
    ``photos_timeout``, ``automation_denied``, ``accessibility_denied``,
    ``photo_not_in_library``, ``not_in_photos_library`` (a file that is no
    original of a Photos library), ``photos_unavailable`` or ``photos_error``;
    ``osascript`` line/column references stay server-side. The one copy of this mapping is shared by
    the Review and Edit endpoints.
    """
    low = err.lower()
    # Check our own explicit AppleScript error prefixes before generic
    # substring probes ("macos", "timeout", "accessibility") so filenames
    # containing those words are never misclassified.
    if "photo not found" in low or _CODE_ONLY_2700_RE.match(low.strip()):
        return "photo_not_in_library"
    if low.startswith("not in a photos library:"):
        return "not_in_photos_library"
    if "not deleted:" in low:
        return "photos_error"
    # The question "... wants to control Photos" was answered with Don't Allow.
    if "(-1743)" in err:
        return "automation_denied"
    if "macos" in low:
        return "platform_unsupported"
    if "timed out" in low or "timeout" in low:
        return "photos_timeout"
    # System Events accessibility-denied must be checked BEFORE the generic
    # ``applescript``/``osascript`` mention because that stderr always begins
    # with ``AppleScript error …``. Markers: AppleEvent codes ``(-1719)`` /
    # ``(-25204)``, "assistive access" (System Events' own wording), or any
    # explicit mention of accessibility.
    if "(-1719)" in err or "(-25204)" in err or "assistive access" in low or "accessibility" in low:
        return "accessibility_denied"
    if "osascript" in low or "applescript" in low:
        return "photos_unavailable"
    return "photos_error"


def _run_osascript(
    script: str, timeout: float, *, timeout_message: str | None = None, finish: bool = True
) -> tuple[str, PhotosError | None]:
    """Run *script* with ``/usr/bin/osascript``; the only place that does.

    Args:
        script: AppleScript source, passed with ``-e`` (or via stdin when large
            enough to approach ``ARG_MAX``).
        timeout: Seconds before the call is abandoned.
        timeout_message: Message for a timeout; defaults to
            ``"osascript timed out after <timeout> seconds"``.
        finish: Let the script end when Ctrl-C is pressed, and raise that
            afterwards. Pass False for a script that only reads.

    Returns:
        ``(stdout, None)`` on success, or ``(stdout, PhotosError)`` when the
        call timed out, could not be launched or exited non-zero.
    """
    use_stdin = len(script.encode("utf-8")) > _OSASCRIPT_STDIN_THRESHOLD
    try:
        with child_process.ctrl_c_waits("Photos", timeout) if finish else contextlib.nullcontext():
            proc = subprocess.run(  # noqa: S603  # nosec B603 B607
                [_OSASCRIPT, *(["-"] if use_stdin else ["-e", script])],
                **({"input": script} if use_stdin else {"stdin": subprocess.DEVNULL}),
                capture_output=True,
                text=True,
                timeout=timeout,
                **child_process.own_group(),
            )
    except subprocess.TimeoutExpired:
        message = timeout_message or f"osascript timed out after {timeout:g} seconds"
        return "", PhotosError(message, kind="timeout")
    except OSError as exc:
        return "", PhotosError(f"Failed to launch osascript: {exc}", detail=str(exc), kind="launch")
    stdout = proc.stdout or ""
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        message = (
            f"AppleScript error (exit {proc.returncode}): {stderr}"
            if stderr
            else f"AppleScript failed with exit code {proc.returncode}"
        )
        return stdout, PhotosError(message, detail=stderr, kind="exit")
    return stdout, None


def _write_via_osascript(
    file_name: str,
    tags: list[str],
    summary: str | None,
    title: str | None = None,
) -> str | None:
    """Write to Photos using raw osascript subprocess."""
    if not is_applescript_available():
        return PhotosError("osascript is not available on this system")

    script = _build_applescript(file_name, tags, summary, title=title)
    _out, err = _run_osascript(script, 30)
    return err


def _build_read_applescript(file_name: str) -> str:
    """Build AppleScript to read keywords list from a photo, returning newline-separated."""
    lookup = _lookup_block(file_name)

    return (
        'tell application "Photos"\n'
        + lookup
        + "    set kws to keywords of theItem\n"
        # Photos returns `missing value` (not an empty list) for a photo with
        # no keywords; coercing it to text would yield a literal "missing
        # value" keyword, so return empty output instead.
        + '    if kws is missing value then return ""\n'
        + "    set AppleScript's text item delimiters to (ASCII character 10)\n"
        + "    return kws as text\n"
        + "end tell"
    )


def _read_via_photoscript(file_name: str) -> list[str] | None:
    """Read keywords from Photos using photoscript library."""
    import photoscript as _ps

    try:
        photos_app = _ps.PhotosLibrary()
        stem = PurePosixPath(file_name).stem
        if not _looks_like_uuid(stem):
            return None
        try:
            photo = photos_app.photo(uuid=stem)
        except Exception:
            return None  # photo not found — cannot safely append
        return list(photo.keywords or [])
    except Exception:
        return None


def _read_via_osascript(file_name: str) -> list[str] | None:
    """Read keywords from Photos via raw osascript subprocess."""
    if not is_applescript_available():
        return None
    script = _build_read_applescript(file_name)
    out, err = _run_osascript(script, 30, finish=False)
    if err is not None:
        return None
    raw = out.strip()
    if not raw:
        return []
    return [k.strip() for k in raw.split("\n") if k.strip()]


# Cold-start retry policy for the very first AppleScript / photoscript
# call into Photos.app: the bridge returns None until Photos finishes
# launching, so a one-shot retry after a short sleep turns "append mode:
# failed to read existing keywords" on the first image into a successful
# read for everything that follows.
_READ_RETRY_DELAY_SECONDS = 1.5
_READ_RETRY_ATTEMPTS = 2  # initial call + one retry


def read_keywords_from_photos(file_path: str) -> list[str] | None:
    """Read the current keyword list for a photo from Apple Photos.

    **macOS only.** Returns ``None`` on non-macOS or on any error.
    Returns ``[]`` when the photo exists but has no keywords.

    The first call into the Photos AppleScript bridge often fails on
    a cold-started Photos.app — append-mode write-back used to print
    "failed to read existing keywords, write aborted" for the very
    first image even when subsequent calls worked. This wrapper
    retries once after a short sleep so the cold-start failure no
    longer aborts the first write.

    Args:
        file_path: Full path to the image (only the basename is used for lookup).

    Returns:
        List of keyword strings, ``[]`` if no keywords, or ``None`` on failure.
    """
    if not _IS_MACOS:
        return None
    file_name = PurePosixPath(file_path).name
    use_ps = _use_photoscript()

    last: list[str] | None = None
    for attempt in range(_READ_RETRY_ATTEMPTS):
        if use_ps:
            last = _read_via_photoscript(file_name)
            if last is None:
                # Mirror write_to_photos: fall back to osascript for non-UUID
                # filenames or whenever photoscript cannot find the item.
                last = _read_via_osascript(file_name)
        else:
            last = _read_via_osascript(file_name)
        if last is not None:
            return last
        # The first call hit Photos before it was ready; pause briefly
        # before retrying. Skip the sleep on the final attempt.
        if attempt < _READ_RETRY_ATTEMPTS - 1:
            time.sleep(_READ_RETRY_DELAY_SECONDS)
    return last


def write_to_photos(
    file_path: str,
    tags: list[str],
    summary: str | None,
    title: str | None = None,
    mode: str = "overwrite",
) -> str | None:
    """Set keywords, description, and title on a photo in Apple Photos.

    **macOS only.** Returns an error on non-macOS systems.

    Args:
        file_path: Full path to the image (only the basename is used for lookup).
        tags: List of keyword strings to assign to the photo.
        summary: Optional description/caption text. Skipped when ``None``.
        title: Optional title text. Skipped when ``None``.
        mode: ``"overwrite"`` (default) replaces all keywords; ``"append"`` reads
            existing keywords, removes any ``score:*`` entry, then merges with *tags*.

    Returns:
        ``None`` on success, or an error message string on failure.
    """
    if not _IS_MACOS:
        return "Apple Photos write-back is only available on macOS"

    file_name = PurePosixPath(file_path).name

    final_tags = tags
    if mode == "append":
        existing = read_keywords_from_photos(file_path)
        if existing is None:
            return "append mode: failed to read existing keywords, write aborted"
        writing_score = any(t.lower().startswith("score:") for t in tags)
        cleaned_existing = (
            [k for k in existing if not k.lower().startswith("score:")]
            if writing_score
            else list(existing)
        )
        seen: set[str] = set(t.lower() for t in tags)
        merged = list(tags)
        for k in cleaned_existing:
            if k.lower() not in seen:
                seen.add(k.lower())
                merged.append(k)
        final_tags = merged

    if _use_photoscript():
        result = _write_via_photoscript(file_name, final_tags, summary, title=title)
        if result is None:
            return None
    return _write_via_osascript(file_name, final_tags, summary, title=title)


def _build_reveal_applescript(file_name: str) -> str:
    """Build AppleScript that activates Photos and reveals the matching item."""
    lookup = _lookup_block(file_name)

    return (
        'tell application "Photos"\n'
        + "    activate\n"
        + lookup
        + "    spotlight theItem\n"
        + "end tell"
    )


def _build_album_applescript(album_name: str, file_names: list[str]) -> str:
    """AppleScript that ensures an album exists and adds photos to it.

    Deliberately additive. The script creates the album when it is missing and
    adds membership; it never removes a photo from an album, moves it, or
    deletes anything. An album the user has curated by hand only ever gains
    the photos this event contains. When Photos has none of them, no empty
    album is made.
    """
    safe_album = _escape_applescript_string(album_name)
    lookups = "\n".join(
        "  set theItem to missing value\n"
        "  try\n"
        f"{_lookup_block(name, indent='    ')}"
        "  end try\n"
        "  if theItem is not missing value then set end of matches to theItem"
        for name in file_names
    )
    return f"""tell application "Photos"
  count of media items -- an error here if Photos may not be controlled
  set matches to {{}}
{lookups}
  if (count of matches) is 0 then return 0
  set albumName to "{safe_album}"
  set targetAlbum to missing value
  repeat with a in albums
    if name of a is albumName then
      set targetAlbum to a
      exit repeat
    end if
  end repeat
  if targetAlbum is missing value then
    set targetAlbum to make new album named albumName
  end if
  add matches to targetAlbum
  return (count of matches)
end tell"""


def add_to_album(
    album_name: str, file_paths: list[str], *, dry_run: bool = False
) -> tuple[bool, int]:
    """Add photos to a (possibly new) Apple Photos album.

    **macOS only.** Membership is the only thing written: nothing is moved,
    renamed or deleted, so running this against a curated library is safe.

    Args:
        album_name: Album to create or reuse.
        file_paths: Full paths; only the basenames are used for lookup, the
            same way :func:`write_to_photos` finds a photo.
        dry_run: Build the script and report what would happen without
            running osascript.

    Returns:
        ``(ok, photos_added)``. *ok* is False when osascript failed; the
        error has already been printed.
    """
    if not file_paths:
        return True, 0
    if not _IS_MACOS:
        return False, 0

    names = [PurePosixPath(p).name for p in file_paths]
    script = _build_album_applescript(album_name, names)
    if dry_run:
        return True, len(names)

    if not is_applescript_available():
        print("osascript is not available on this system", file=sys.stderr)
        return False, 0

    out, err = _run_osascript(
        script, 120, timeout_message=f"osascript timed out adding to album {album_name!r}"
    )
    if err is not None:
        if err.kind == "exit":
            print(f"AppleScript error for album {album_name!r}: {err.detail}", file=sys.stderr)
        else:
            print(err, file=sys.stderr)
        return False, 0
    try:
        return True, int(out.strip() or 0)
    except ValueError:
        return True, 0


def reveal_in_photos(file_path: str) -> str | None:
    """Activate Apple Photos and reveal the matching item.

    **macOS only.** Returns ``None`` on success, or an error message string
    on failure (non-macOS, osascript missing, photo not found, AppleScript
    error). Photo lookup mirrors the writer path: UUID stems try ``media
    item id`` first, then fall back to a filename scan; non-UUID stems go
    straight to the filename scan.
    """
    if not _IS_MACOS:
        return PhotosError("Apple Photos reveal is only available on macOS")
    if not is_applescript_available():
        return PhotosError("osascript is not available on this system")

    file_name = PurePosixPath(file_path).name
    script = _build_reveal_applescript(file_name)
    _out, err = _run_osascript(
        script, 15, timeout_message="osascript timed out while revealing photo"
    )
    return err


def _build_membership_applescript() -> str:
    """Bulk AppleScript that returns the full ``id\\tfilename`` membership map.

    Fetches ``id`` and ``filename`` lists in two bulk AppleEvents and joins
    them in O(N) using ``text item delimiters``, avoiding per-item IPC and
    O(N²) string concatenation on 20k+ photo libraries.
    """
    return (
        'tell application "Photos"\n'
        "    set ids to id of every media item\n"
        "    set names to filename of every media item\n"
        "    set lf to ASCII character 10\n"
        "    set ht to ASCII character 9\n"
        "    set rows to {}\n"
        "    set n to count of ids\n"
        "    repeat with i from 1 to n\n"
        "        try\n"
        "            set end of rows to (item i of ids) & ht & (item i of names)\n"
        "        end try\n"
        "    end repeat\n"
        "    set AppleScript's text item delimiters to lf\n"
        "    set out to rows as text\n"
        '    set AppleScript\'s text item delimiters to ""\n'
        "    return out\n"
        "end tell"
    )


# Cap the bulk membership scan generously — Apple Photos can take many
# minutes to enumerate a 20k+ library. Aligns with the ceiling used by
# the faces import flow (see face.photos_importer).
_MEMBERSHIP_TIMEOUT_SECONDS = 1800


def _parse_membership_output(stdout: str) -> set[str]:
    """Parse ``<id>\\t<filename>`` lines into a membership lookup set.

    Each media item contributes up to three keys so a drift check can match a
    DB row's on-disk path however it is spelled:

    - the full media-item id (the PHAsset localIdentifier ``<UUID>/L0/001``);
    - the bare ``<UUID>`` prefix of that id — a photo stored inside the library
      lives on disk at ``originals/X/<UUID>.<ext>``, whose stem is the bare
      UUID, **not** the ``/L0/001`` localIdentifier. Without this prefix every
      library original looks absent from Photos and the drift prune deletes the
      entire DB;
    - the original ``filename`` (e.g. ``IMG_1234.HEIC``), for rows whose path
      basename matches the import name rather than a UUID.
    """
    membership: set[str] = set()
    for line in stdout.splitlines():
        if not line or "\t" not in line:
            continue
        item_id, filename = line.split("\t", 1)
        item_id = item_id.strip()
        filename = filename.strip()
        if item_id:
            membership.add(item_id)
            prefix = item_id.split("/", 1)[0]
            if prefix:
                membership.add(prefix)
        if filename:
            membership.add(filename)
    return membership


def fetch_photos_membership(
    timeout: int = _MEMBERSHIP_TIMEOUT_SECONDS,
) -> tuple[set[str], str | None]:
    """Return a set of every Photos.app media-item id + filename.

    The set conflates UUIDs with bare filenames so the caller can
    answer "is this DB row's file known to Photos?" with a single
    ``in`` test no matter whether the on-disk stem is a UUID
    (``ABCD-…-EF.jpg``) or a free-form name (``IMG_1234.HEIC``).

    Args:
        timeout: Subprocess timeout in seconds. Defaults to 30 minutes
            so very large libraries do not trip a spurious failure.

    Returns:
        Tuple of ``(membership, error)``. ``membership`` is the union
        of media-item ids and filenames the script returned. ``error``
        is ``None`` on success and a short category string on failure
        — ``"platform_unsupported"`` (non-macOS), ``"osascript_missing"``,
        ``"timeout"``, ``"parse_error"`` (the ``-2741`` flake), or
        ``"applescript_failed"`` for any other non-zero exit.

        On any non-``None`` error the membership set is empty and the
        caller should degrade to the disk-only check.
    """
    if not _IS_MACOS:
        return set(), "platform_unsupported"
    if not is_applescript_available():
        return set(), "osascript_missing"

    script = _build_membership_applescript()

    out, err = _run_osascript(script, timeout, finish=False)
    if err is not None and err.kind == "timeout":
        return set(), "timeout"
    if err is not None and err.kind == "launch":
        return set(), "osascript_missing"
    if err is not None:
        stderr = err.detail
        # The ``-2741`` parse flake is the Photos.app dictionary issue
        # the user has hit before; surface a dedicated category so the
        # drift command can degrade rather than spinning forever.
        if "(-2741)" in stderr or "syntax error" in stderr.lower():
            return set(), "parse_error"
        return set(), "applescript_failed"

    return _parse_membership_output(out), None


def _build_delete_applescript(photo_id: str) -> str:
    """Build AppleScript that deletes the media item with that id from Photos.

    Apple Photos.app's ``delete`` AppleScript verb is declared in the
    dictionary but has been broken since Catalina — it consistently
    returns ``-10000 AppleEvent handler failed``. The reliable
    workaround is UI scripting: spotlight the item, then send
    ``Cmd+Delete`` via System Events so the Photos UI itself performs
    the deletion. The item then routes through Photos' standard flow
    into the *Recently Deleted* album (30-day undo).

    A keystroke reports nothing, so the script looks before and after it.
    It is sent only while Photos is the front app and has just this item
    selected: otherwise it would delete another photo, or a file in Finder.
    The script succeeds only when Photos no longer has the item. Every other
    end is an error that starts with ``Not deleted:``.

    The terminal/IDE running pyimgtag needs Accessibility permission
    (System Settings → Privacy & Security → Accessibility).
    """
    # By id only: a photo that merely has the same file name must stay.
    lookup = _id_lookup_block(photo_id, f'            error "Photo not found: {photo_id}"\n')

    return (
        # The Info panel is a window of its own, in front of the main one.
        "on hasDialog()\n"
        + '    tell application "System Events" to tell process "Photos"\n'
        + "        repeat with w in windows\n"
        + "            if exists sheet 1 of w then return true\n"
        + "        end repeat\n"
        + "    end tell\n"
        + "    return false\n"
        + "end hasDialog\n"
        + 'tell application "Photos"\n'
        + "    activate\n"
        # The lookup hides its errors. Without this, a refused permission would
        # look like a photo that Photos does not have.
        + "    count of media items\n"
        + lookup
        + "    set itemId to id of theItem\n"
        + "    spotlight theItem\n"
        + "    set chosen to false\n"
        + "    repeat 20 times\n"
        + "        delay 0.25\n"
        + "        if (count of (get selection)) is 1 then\n"
        # Photos 12 (macOS 27) names the selected item in a form that it
        # cannot read itself. Its error message still holds the id.
        + "            try\n"
        + "                set found to id of item 1 of (get selection)\n"
        + "            on error message\n"
        + "                set found to message\n"
        + "            end try\n"
        + "            if found contains itemId then\n"
        + "                set chosen to true\n"
        + "                exit repeat\n"
        + "            end if\n"
        + "        end if\n"
        + "    end repeat\n"
        + '    if not chosen then error "Not deleted: Photos did not select the photo"\n'
        + "end tell\n"
        + 'tell application "System Events"\n'
        + '    tell process "Photos"\n'
        + '        if not frontmost then error "Not deleted: Photos is not the front app"\n'
        # Return would answer a dialog that was open before.
        + "        if my hasDialog() then\n"
        + '            error "Not deleted: Photos shows a dialog"\n'
        + "        end if\n"
        # 51 is the Delete key. A typed ASCII 127 is ignored by macOS 27.
        + "        key code 51 using command down\n"
        + "    end tell\n"
        + "end tell\n"
        + "set gone to false\n"
        + "repeat 20 times\n"
        + "    delay 0.25\n"
        # Photos may ask first, or explain Recently Deleted after the first
        # delete. Return (36) presses the default button; without a question it
        # would open the photo editor.
        + '    tell application "System Events"\n'
        + '        tell process "Photos"\n'
        + "            try\n"
        + "                if frontmost and my hasDialog() then key code 36\n"
        + "            end try\n"
        + "        end tell\n"
        + "    end tell\n"
        # One more round after the item is gone, for a late explanation.
        + "    if gone then return\n"
        + '    tell application "Photos" to set gone to not (exists media item id itemId)\n'
        + "end repeat\n"
        + 'if not gone then error "Not deleted: Photos still has the photo"'
    )


def delete_from_photos(file_path: str) -> str | None:
    """Delete a media item from Apple Photos (moves to Recently Deleted).

    **macOS only.** Photos.app automatically routes the deletion to its
    *Recently Deleted* album, where it stays recoverable for 30 days —
    this helper deliberately does **not** empty that bin.

    Unlike the other Photos helpers it never looks for a file name, because
    another photo can have the same one. The library that is open in Photos
    must have the id of the file.

    Args:
        file_path: Full path of an original in a ``.photoslibrary`` package.

    Returns:
        ``None`` on success, or an error message string on failure
        (not an original of a Photos library, non-macOS host, ``osascript``
        unavailable, photo not found, still there afterwards, or any
        AppleScript error).
    """
    photo_id = photos_library_id(file_path)
    if photo_id is None:
        return PhotosError(f"Not in a Photos library: {file_path}")
    if not _IS_MACOS:
        return PhotosError("Apple Photos delete is only available on macOS")
    if not is_applescript_available():
        return PhotosError("osascript is not available on this system")

    script = _build_delete_applescript(photo_id)
    # The script itself waits up to 10 s. The rest is for a slow Photos.app
    # launch (cold start, big library), so that it is no spurious timeout.
    _out, err = _run_osascript(
        script, 45, timeout_message="osascript timed out while deleting photo"
    )
    return err
