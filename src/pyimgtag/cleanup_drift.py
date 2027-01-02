"""DB drift cleanup: detect ``processed_images`` rows whose backing file is gone.

The CLI and the Edit web page both use this module:

- :func:`scan_drift` walks every row in the progress DB and classifies
  each one as ``present`` / ``in_icloud`` / ``disk_missing`` /
  ``photos_missing`` / ``unreachable`` / ``not_confirmed``.
  - ``present``: file exists on disk **and** Photos.app has a media
    item with this UUID/filename. On non-macOS hosts (or when
    ``osascript`` can't return the membership map) every on-disk row
    collapses into ``present`` because Photos membership cannot be
    probed.
  - ``in_icloud``: file is not on the disk, but Photos still has the photo, or
    iCloud Drive left its placeholder. Never deleted.
  - ``disk_missing``: file is gone from a folder that is there and still
    holds other files. Inside a Photos library that is not enough, because
    "Optimise Mac Storage" takes originals away: there Photos must also have
    answered, for this very library and with no photo of it left out that is
    on the disk, that it does not know the photo.
  - ``unreachable``: nobody can tell. The folder is missing, empty or
    unreadable, or the file is a link into such a place: a drive that is not
    mounted looks exactly like this. Deleted only on explicit opt-in.
  - ``not_confirmed``: file is missing from a Photos library, and Photos did
    not answer, or its answer is about another library or has gaps. Reported
    and deleted together with ``unreachable``.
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
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pyimgtag.applescript_writer import (
    _looks_like_uuid,
    fetch_photos_membership,
    library_original,
)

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
CAT_IN_ICLOUD = "in_icloud"
CAT_NOT_CONFIRMED = "not_confirmed"


@dataclass(frozen=True)
class PhotosAnswer:
    """What Apple Photos said, and for which library it counts (:func:`_weigh_answer`).

    ``membership`` holds the case-folded ids and file names that Photos listed.
    ``libraries`` holds the library for which the list is good enough to call a
    missing photo gone; more than one path only when they lead to the same folder.
    ``incomplete`` holds a library that Photos knows, but not every photo of it that
    is on the disk. Both are empty when no library of the DB fits, or two do.
    """

    membership: frozenset[str]
    libraries: frozenset[str] = frozenset()
    incomplete: frozenset[str] = frozenset()


@dataclass
class DriftReport:
    """Summary of a drift scan over the progress DB.

    ``dead_paths`` holds every row classified as either
    ``disk_missing`` or ``photos_missing`` — these are the rows the
    prune step deletes. The CLI prints a human-readable summary; the
    web API serialises a clipped sample for the panel.
    ``unreachable_paths`` are not dead, only out of sight. They include
    ``not_confirmed_paths``, the files missing from a Photos library that
    Photos could not be asked about. ``photos`` is for :func:`prune_drift`.
    """

    total: int = 0
    disk_missing: int = 0
    photos_missing: int = 0
    unreachable: int = 0
    present: int = 0
    in_icloud: int = 0
    photos_probe_error: str | None = None
    photos: PhotosAnswer | None = field(default=None, repr=False)
    # ``dead_paths`` is the union of both categories (used by the web panel
    # sample). The per-category lists let callers prune conservatively:
    # ``disk_missing`` is unambiguous (the file is gone), while
    # ``photos_missing`` is a soft signal prone to false positives and must
    # only be deleted on explicit opt-in.
    dead_paths: list[str] = field(default_factory=list)
    disk_missing_paths: list[str] = field(default_factory=list)
    photos_missing_paths: list[str] = field(default_factory=list)
    unreachable_paths: list[str] = field(default_factory=list)
    not_confirmed_paths: list[str] = field(default_factory=list)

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
    photos_membership: Set[str] | None,
    *,
    _membership_casefolded: bool = False,
    _folder_in_use: Callable[[str], bool] = _in_use,
    _open_libraries: frozenset[str] = frozenset(),
) -> str:
    """Return the drift category for one DB row.

    ``photos_membership`` is the bulk-AppleScript output (a set of
    media-item ids and filenames). When it is ``None`` (non-macOS,
    parse error, etc.) the on-disk presence check is the only signal
    available — every existing file collapses into ``present``, and no file
    of a Photos library is ``disk_missing``. ``_open_libraries`` is
    :attr:`PhotosAnswer.libraries`.
    """
    p = Path(path)
    folded_membership = (
        photos_membership
        if photos_membership is None or _membership_casefolded
        else {entry.casefold() for entry in photos_membership}
    )
    try:
        # Not ``Path.is_file()``: it reports an unreadable folder as "no".
        found = os.stat(path)
    except FileNotFoundError:
        return _classify_missing(p, folded_membership, _open_libraries, _folder_in_use)
    except (OSError, ValueError):
        return CAT_UNREACHABLE
    if not stat.S_ISREG(found.st_mode):
        return CAT_DISK_MISSING

    if folded_membership is None:
        return CAT_PRESENT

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


def _classify_missing(
    path: Path,
    membership: Set[str] | None,
    open_libraries: frozenset[str],
    in_use: Callable[[str], bool],
) -> str:
    """Return the drift category for a *path* with no file."""
    if _has_placeholder(path):
        return CAT_IN_ICLOUD
    if os.path.islink(path):
        return CAT_UNREACHABLE
    package = photos_package(path)
    confirmed = package is None
    if package is not None:
        if not in_use(str(package)):
            return CAT_UNREACHABLE
        original = library_original(str(path))
        if original and membership is not None and original[1].casefold() in membership:
            return CAT_IN_ICLOUD
        confirmed = original is not None and original[0] in open_libraries
    if not in_use(str(path.parent)):
        return CAT_UNREACHABLE
    return CAT_DISK_MISSING if confirmed else CAT_NOT_CONFIRMED


def _weigh_answer(
    paths: Iterable[str], membership: frozenset[str], in_use: Callable[[str], bool]
) -> PhotosAnswer:
    """Return what the *membership* can prove about the Photos libraries of *paths*.

    Photos does not say which library it has open, or that it left photos out. So
    its answer confirms that a photo is gone from a library only when it knows one
    original of that library or more, and every original that is on the disk. An
    older copy of the library, or a list with gaps, fails the second part as soon as
    one newer or missing photo is on the disk. A copy on this Mac has the same ids:
    when two libraries fit, neither is certain.
    """
    known: set[str] = set()
    unknown: dict[str, list[str]] = {}
    for path in paths:
        original = library_original(path)
        if original is None:
            continue
        library, photo_id = original
        unheard_of = unknown.setdefault(library, [])
        if photo_id.casefold() in membership:
            known.add(library)
        else:
            unheard_of.append(path)
    here = [library for library in known if in_use(library)]
    if not here or not all(_same_folder(here[0], library) for library in here):
        return PhotosAnswer(membership)
    # One library can be stored under several paths: links, capitals, mount points.
    libraries = frozenset(library for library in unknown if _same_folder(here[0], library))
    if any(_may_be_on_disk(path) for library in libraries for path in unknown[library]):
        return PhotosAnswer(membership, incomplete=libraries)
    return PhotosAnswer(membership, libraries)


def _same_folder(one: str, other: str) -> bool:
    try:
        return one == other or os.path.samefile(one, other)
    except OSError:
        return False


def _may_be_on_disk(path: str) -> bool:
    """False only when there is certainly no file."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return True


def photos_package(path: Path) -> Path | None:
    """Return the Photos library package that *path* is in, or None."""
    return next((p for p in path.parents if p.suffix.lower() == ".photoslibrary"), None)


def _has_placeholder(path: Path) -> bool:
    """True when iCloud Drive took this file off the disk and left ``.<name>.icloud``."""
    return os.path.lexists(path.parent / f".{path.name}.icloud")


def _may_be_in_icloud(path: Path) -> bool:
    """True when macOS may have taken this file off the disk to save space.

    A Photos library does that to its originals with "Optimise Mac Storage", and
    iCloud Drive leaves a ``.<name>.icloud`` file in the place of the original.
    """
    return photos_package(path) is not None or _has_placeholder(path)


ICLOUD_SKIP_NOTE = "skipped, it may be only in iCloud (the file is not on this disk)"


MISSING_NOTE = "the file is missing from disk"


def missing_from_disk(path: str, *, to_sidecar: bool = False) -> bool:
    """True when there is certainly no file for a write to go to.

    With *to_sidecar* the write goes to the ``.xmp`` file of the photo; when that
    file is there, the photo is not needed. A file that may only be in iCloud is
    missing too: ask :func:`only_in_icloud` first.

    A path below a file has no file either. ``_may_be_on_disk`` does not say so,
    and must not: it guards what ``cleanup-drift`` may delete.
    """
    if to_sidecar and Path(path).with_suffix(".xmp").exists():
        return False
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False
    return False


def only_in_icloud(path: str, *, to_sidecar: bool = False) -> bool:
    """True when the file is not on the disk and macOS may have taken it off.

    A command that writes to photos skips such a file: that is no failed write. When
    the library itself is away or empty, its drive may not be connected. Then the
    write has failed. With *to_sidecar* the write goes to the ``.xmp`` file of the
    photo; when that file is there, the photo is not needed and not skipped.
    """
    if _may_be_on_disk(path) or (to_sidecar and Path(path).with_suffix(".xmp").exists()):
        return False
    package = photos_package(Path(path))
    return _has_placeholder(Path(path)) or (package is not None and _in_use(str(package)))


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

    usable: frozenset[str] | None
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
        usable = frozenset(entry.casefold() for entry in membership)

    report = DriftReport(photos_probe_error=probe_error)
    # A missing folder usually has many rows: list it once.
    in_use = functools.cache(_in_use)
    libraries: frozenset[str] = frozenset()
    if usable is not None:
        # All rows first: a photo that Photos does not know can be the last one.
        report.photos = _weigh_answer(db.iter_image_paths(), usable, in_use)
        libraries = report.photos.libraries
    started = time.monotonic()

    for path in db.iter_image_paths():
        report.total += 1
        category = _classify(
            path,
            usable,
            _membership_casefolded=True,
            _folder_in_use=in_use,
            _open_libraries=libraries,
        )
        if category == CAT_DISK_MISSING:
            report.disk_missing += 1
            report.disk_missing_paths.append(path)
            report.dead_paths.append(path)
        elif category == CAT_PHOTOS_MISSING:
            report.photos_missing += 1
            report.photos_missing_paths.append(path)
            report.dead_paths.append(path)
        elif category in (CAT_UNREACHABLE, CAT_NOT_CONFIRMED):
            report.unreachable += 1
            report.unreachable_paths.append(path)
            if category == CAT_NOT_CONFIRMED:
                report.not_confirmed_paths.append(path)
        elif category == CAT_IN_ICLOUD:
            report.in_icloud += 1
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
    still: str | None = None,
    kept: list[str] | None = None,
    photos: PhotosAnswer | None = None,
) -> int:
    """Delete every path in *paths* from ``processed_images``.

    Each batch becomes one ``DELETE … WHERE file_path IN (…)`` statement
    (see :meth:`pyimgtag.progress_db.ProgressDB.delete_image_rows`), which
    keeps the DB writer single-statement-per-batch — that matters when the
    dead set is in the thousands.

    With *still* each batch is classified once more right before its statement, and
    only rows that are still of that category go: a drive can be connected or
    disconnected, or a file come back, while a long scan runs. The others are added
    to *kept*. *photos* is ``DriftReport.photos`` of the scan; without it no row of a
    Photos library is ``disk_missing``.

    Returns the number of rows actually deleted (paths that were
    already gone are silently counted as 0).
    """
    deleted = 0
    for batch in itertools.batched(paths, batch_size):
        chosen = list(batch)
        if still is not None:
            in_use = functools.cache(_in_use)
            chosen = []
            for path in batch:
                category = _classify(
                    path,
                    photos.membership if photos else None,
                    _membership_casefolded=True,
                    _folder_in_use=in_use,
                    _open_libraries=photos.libraries if photos else frozenset(),
                )
                if category == still:
                    chosen.append(path)
                elif kept is not None:
                    kept.append(path)
        if chosen:
            deleted += db.delete_image_rows(chosen)
    return deleted
