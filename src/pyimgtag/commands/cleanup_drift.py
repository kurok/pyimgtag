"""Handler for the ``cleanup-drift`` subcommand."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pyimgtag.cleanup_drift import PLATFORM_UNSUPPORTED, prune_drift, scan_drift
from pyimgtag.progress_db import ProgressDB

#: How many folders of ``unreachable`` rows the note names.
_FOLDERS_SHOWN = 10


def _emit(message: str) -> None:
    """Print progress to stderr so stdout stays a clean machine-readable summary."""
    print(message, file=sys.stderr, flush=True)


def cmd_cleanup_drift(args: argparse.Namespace) -> int:
    """List or prune ``processed_images`` rows whose backing file is gone.

    ``--dry-run`` (the default) only reports counts; ``--prune`` deletes
    the dead rows. The summary line at the end mirrors the wording used
    by the Edit panel so script wrappers can pin one shape:
    ``N rows in DB · K with missing file · L deleted`` (or
    ``would delete``).

    Returns:
        Always ``0``; a degraded Photos.app probe
        (``report.photos_probe_error`` set) is reported as a note on
        stderr, not signalled via the exit code.
    """
    # ``--dry-run`` is the default. ``--prune`` deletes only ``disk_missing``
    # rows — the file is genuinely gone, so removing the row is always safe.
    # ``photos_missing`` ("on disk but Apple Photos doesn't index it") is a soft
    # signal that can be wrong (filename-spelling/HEIC↔JPEG differences, or a
    # partial Photos enumeration that silently skips items) and pruning it has
    # deleted nearly-whole DBs, so it requires the explicit
    # ``--prune-photos-missing`` opt-in.
    do_prune_photos = bool(getattr(args, "prune_photos_missing", False))
    # ``unreachable`` rows look the same whether their folder was deleted or its
    # drive is not connected, so only the person can decide about those.
    do_prune_unreachable = bool(getattr(args, "prune_unreachable", False))
    do_prune = bool(getattr(args, "prune", False)) or do_prune_photos or do_prune_unreachable

    try:
        with ProgressDB(db_path=args.db, must_exist=args.db is not None) as db:
            report = scan_drift(db, progress=_emit)

            for sample in report.sample():
                print(sample)

            deleted = changed = 0
            if do_prune:
                deleted += prune_drift(db, report.disk_missing_paths, only_missing=True)
                changed = report.disk_missing - deleted
                if do_prune_photos:
                    deleted += prune_drift(db, report.photos_missing_paths)
                if do_prune_unreachable:
                    deleted += prune_drift(db, report.unreachable_paths)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if do_prune:
        verb = "deleted"
        deleted_count = deleted
    else:
        # A dry run reports what the default ``--prune`` would remove.
        verb = "would delete"
        deleted_count = report.disk_missing
    summary = (
        f"{report.total} rows in DB · "
        f"{report.dead_count} with missing file "
        f"(disk_missing={report.disk_missing}, "
        f"photos_missing={report.photos_missing}) · "
        f"{deleted_count} {verb}"
    )
    print(summary)
    if changed:
        _emit(
            f"note: {changed} row(s) kept: their folder went away, or the file came back, "
            "after the scan. Run again to see the present state."
        )
    if report.unreachable and not do_prune_unreachable:
        folders = sorted({str(Path(path).parent) for path in report.unreachable_paths})
        _emit(
            f"note: {report.unreachable} row(s) kept: their folder is missing, empty or "
            "cannot be read, as when a drive is not connected. Connect it and run again, or "
            "pass --prune-unreachable if the photos are really gone:"
        )
        for folder in folders[:_FOLDERS_SHOWN]:
            _emit(f"  {folder}")
        if len(folders) > _FOLDERS_SHOWN:
            _emit(f"  ... and {len(folders) - _FOLDERS_SHOWN} more folder(s)")
    if report.photos_probe_error not in (None, PLATFORM_UNSUPPORTED):
        _emit(
            f"note: Photos.app probe degraded ({report.photos_probe_error}); "
            "only disk_missing rows are detectable in this run."
        )
    if report.photos_missing and not do_prune_photos:
        _emit(
            f"note: {report.photos_missing} photos_missing row(s) left untouched; "
            "pass --prune-photos-missing to also delete rows whose file is on disk "
            "but absent from Apple Photos (verify the Photos probe first — a degraded "
            "or partial probe can flag live photos)."
        )
    return 0
