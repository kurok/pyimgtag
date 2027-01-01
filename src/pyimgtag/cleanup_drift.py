"""DB drift cleanup: detect ``processed_images`` rows whose backing file is gone.

The CLI and the Edit web page both use this module:

- :func:`scan_drift` walks every row in the progress DB and classifies
  each one as ``present`` / ``disk_missing`` / ``photos_missing`` /
  ``unreachable``.
  - ``present``: file exists on disk **and** Photos.app has a media
    item with this UUID/filename. On non-macOS hosts (or when
    ``osascript`` can't return the membership map) every on-disk row
    collapses into ``present`` because Photos membership cannot be
    probed.
  - ``disk_missing``: file is gone from a folder that is there and still
    holds other files. The safest signal — no Photos lookup is needed.
  - ``unreachable``: nobody can tell. The folder is missing, empty or
    unreadable, or the file is a link into such a place: a drive that is not
    mounted looks exactly like this. Deleted only on explicit opt-in.
  - ``photos_missing``: file is on disk but Photos.app does not index
    a media item with this UUID/filename. The DB row is stale even
    though the bytes still exist.

- :func:`prune_drift` deletes the dead rows in batches (a single
  ``DELETE … WHERE file_path IN (…)`` statement per batch inside
  :meth:`pyimgtag.progress_db.ProgressDB.delete_image_rows`).

The scan is intentionally cheap: it never reads file contents, only
``os.stat``. The Photos.app membership probe is one bulk
AppleScript call (see
:func:`pyimgtag.applescript_writer.fetch_photos_membership`).
"""

from __future__ import annotations

import functools
import itertools
import logging
import os
import stat
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pyimgtag.applescript_writer import _looks_like_uuid, fetch_photos_membership

#: ``photos_probe_error`` when the host has no Apple Photos at all.
PLATFORM_UNSUPPORTED = "platform_unsupported"

if TYPE_CHECKING:
    from pyimgtag.progress_db import ProgressDB

logger = logging.getLogger(__name__)

# How often the scanner emits a heartbeat line. Mirrors the
# ``face.photos_importer`` cadence so the user sees a familiar pulse.
_PROGRESS_EVERY = 200

# Sample size returned by the web API panel — small enough to render
# inline, large enough to spot-check the upcoming prune.
DRIFT_SAMPLE_SIZE = 20

# Categories the scanner emits. Keep these as plain string literals so
# both the CLI summary and the JS panel can pin them without importing
# this module.
CAT_PRESENT = "present"
CAT_DISK_MISSING = "disk_missing"
CAT_PHOTOS_MISSING = "photos_missing"
CAT_UNREACHABLE = "unreachable"


@dataclass
class DriftReport:
    """Summary of a drift scan over the progress DB.

    ``dead_paths`` holds every row classified as either
    ``disk_missing`` or ``photos_missing`` — these are the rows the
    prune step deletes. The CLI prints a human-readable summary; the
    web API serialises a clipped sample for the panel.
    ``unreachable_paths`` are not dead, only out of sight.
    """

    total: int = 0
    disk_missing: int = 0
    photos_missing: int = 0
    unreachable: int = 0
    present: int = 0
    photos_probe_error: str | None = None
    # ``dead_paths`` is the union of both categories (used by the web panel
    # sample). The per-category lists let callers prune conservatively:
    # ``disk_missing`` is unambiguous (the file is gone), while
    # ``photos_missing`` is a soft signal prone to false positives and must
    # only be deleted on explicit opt-in.
    dead_paths: list[str] = field(default_factory=list)
    disk_missing_paths: list[str] = field(default_factory=list)
    photos_missing_paths: list[str] = field(default_factory=list)
    unreachable_paths: list[str] = field(default_factory=list)

    @property
    def dead_count(self) -> int:
        return self.disk_missing + self.photos_missing

    def sample(self, n: int = DRIFT_SAMPLE_SIZE) -> list[str]:
        return list(self.dead_paths[:n])


def _in_use(folder: str) -> bool:
    """True when *folder* can be listed and holds something: its drive is there."""
    try:
        with os.scandir(folder) as entries:
            return any(not entry.name.startswith(".") for entry in entries)
    except OSError:
        return False


def _classify(
    path: str,
    photos_membership: set[str] | None,
    *,
    _membership_casefolded: bool = False,
    _folder_in_use: Callable[[str], bool] = _in_use,
) -> str:
    """Return the drift category for one DB row.

    ``photos_membership`` is the bulk-AppleScript output (a set of
    media-item ids and filenames). When it is ``None`` (non-macOS,
    parse error, etc.) the on-disk presence check is the only signal
    available — every existing file collapses into ``present``.
    """
    p = Path(path)
    try:
        # Not ``Path.is_file()``: it reports an unreadable folder as "no".
        found = os.stat(path)
    except FileNotFoundError:
        if os.path.islink(path) or not _folder_in_use(os.path.dirname(path)):
            return CAT_UNREACHABLE
        return CAT_DISK_MISSING
    except (OSError, ValueError):
        return CAT_UNREACHABLE
    if not stat.S_ISREG(found.st_mode):
        return CAT_DISK_MISSING

    if photos_membership is None:
        return CAT_PRESENT

    folded_membership = (
        photos_membership
        if _membership_casefolded
        else {entry.casefold() for entry in photos_membership}
    )
    name = PurePosixPath(p.name).name.casefold()
    stem = PurePosixPath(p.name).stem
    # Photos exposes media item id as either the UUID stem (for items
    # imported into the system library) or a free-form filename for
    # items still on disk. Probe both spellings (case-insensitively)
    # before declaring the row stale.
    if name in folded_membership:
        return CAT_PRESENT
    if _looks_like_uuid(stem) and stem.casefold() in folded_membership:
        return CAT_PRESENT
    return CAT_PHOTOS_MISSING


def _may_be_in_icloud(path: Path) -> bool:
    """True when macOS may have taken this file off the disk to save space.

    A Photos library does that to its originals with "Optimise Mac Storage", and
    iCloud Drive leaves a ``.<name>.icloud`` file in the place of the original.
    """
    if any(parent.suffix.lower() == ".photoslibrary" for parent in path.parents):
        return True
    return os.path.lexists(path.parent / f".{path.name}.icloud")


def gone_below(root: Path, paths: Iterable[str]) -> list[str]:
    """The *paths* below *root* whose file is gone, by the rules of :func:`_classify`.

    A file of a missing, empty or unreadable folder is not reported: its drive may
    not be connected. A file that may only be in iCloud is not reported either.
    """
    in_use = functools.cache(_in_use)
    return [
        path
        for path in paths
        if Path(path).is_relative_to(root)
        and _classify(path, None, _folder_in_use=in_use) == CAT_DISK_MISSING
        and not _may_be_in_icloud(Path(path))
    ]


def scan_drift(
    db: ProgressDB,
    *,
    fetch_membership: Callable[[], tuple[set[str], str | None]] | None = None,
    progress: Callable[[str], None] | None = None,
) -> DriftReport:
    """Walk every row and classify it. Pure read; never deletes.

    Args:
        db: Open progress DB.
        fetch_membership: Test seam for the AppleScript bulk probe. Real
            callers leave it ``None`` to use
            :func:`pyimgtag.applescript_writer.fetch_photos_membership`.
            The callback returns ``(membership_set, error_or_none)``.
        progress: Optional callback receiving status strings (the probe
            banner on macOS, then a heartbeat every few thousand rows). The
            caller prints the one summary. When ``None`` nothing is emitted.

    Returns:
        :class:`DriftReport` describing the full scan.
    """
    emit = progress if progress is not None else (lambda _msg: None)
    fetcher = fetch_membership if fetch_membership is not None else fetch_photos_membership

    usable: set[str] | None
    if sys.platform == "darwin":
        emit("Probing Apple Photos library for media-item ids…")
    membership, probe_error = fetcher()
    if probe_error == PLATFORM_UNSUPPORTED:
        # No Photos.app on this host: the disk-only check is the whole story,
        # so say nothing about a probe that could never have worked.
        usable = None
    elif probe_error is not None:
        emit(f"Photos probe unavailable ({probe_error}); falling back to disk-only drift check.")
        # An empty set + no membership signal means we cannot tell
        # photos_missing from present, so collapse them — this matches
        # the CLI's documented behaviour on non-macOS hosts.
        usable = None
    elif not membership:
        # A "successful" probe that returns zero media items is almost
        # certainly a silent enumeration failure, not a genuinely empty
        # library. Treating every on-disk row as photos_missing here would
        # prune the entire DB, so refuse: degrade to the disk-only check and
        # surface it as a probe error instead of deleting everything.
        emit("Photos probe returned no media items; falling back to disk-only drift check.")
        probe_error = "empty_membership"
        usable = None
    else:
        emit(f"Photos library exposes {len(membership)} media items.")
        usable = {entry.casefold() for entry in membership}

    report = DriftReport(photos_probe_error=probe_error)
    # A missing folder usually has many rows: list it once.
    in_use = functools.cache(_in_use)
    started = time.monotonic()

    for path in db.iter_image_paths():
        report.total += 1
        category = _classify(path, usable, _membership_casefolded=True, _folder_in_use=in_use)
        if category == CAT_DISK_MISSING:
            report.disk_missing += 1
            report.disk_missing_paths.append(path)
            report.dead_paths.append(path)
        elif category == CAT_PHOTOS_MISSING:
            report.photos_missing += 1
            report.photos_missing_paths.append(path)
            report.dead_paths.append(path)
        elif category == CAT_UNREACHABLE:
            report.unreachable += 1
            report.unreachable_paths.append(path)
        else:
            report.present += 1

        if report.total % _PROGRESS_EVERY == 0:
            elapsed = int(time.monotonic() - started)
            emit(
                f"[drift] scanned {report.total} rows · "
                f"{report.dead_count} dead · elapsed {elapsed}s"
            )

    return report


def prune_drift(
    db: ProgressDB,
    paths: Iterable[str],
    *,
    batch_size: int = 500,
    only_missing: bool = False,
    kept: list[str] | None = None,
) -> int:
    """Delete every path in *paths* from ``processed_images``.

    Each batch becomes one ``DELETE … WHERE file_path IN (…)`` statement
    (see :meth:`pyimgtag.progress_db.ProgressDB.delete_image_rows`), which
    keeps the DB writer single-statement-per-batch — that matters when the
    dead set is in the thousands.

    With *only_missing* each batch is classified once more right before its
    statement, and only rows that are still ``disk_missing`` go: a drive can be
    disconnected, or a file come back, while a long scan runs. The others are added
    to *kept*.

    Returns the number of rows actually deleted (paths that were
    already gone are silently counted as 0).
    """
    deleted = 0
    for batch in itertools.batched(paths, batch_size):
        chosen = list(batch)
        if only_missing:
            in_use = functools.cache(_in_use)
            chosen = []
            for path in batch:
                if _classify(path, None, _folder_in_use=in_use) == CAT_DISK_MISSING:
                    chosen.append(path)
                elif kept is not None:
                    kept.append(path)
        if chosen:
            deleted += db.delete_image_rows(chosen)
    return deleted
