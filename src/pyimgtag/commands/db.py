"""Handlers for the ``status``, ``reprocess``, and ``cleanup`` subcommands."""

from __future__ import annotations

import argparse
import json
import sys

from pyimgtag.progress_db import ProgressDB


def cmd_status(args: argparse.Namespace) -> int:
    """Show progress stats from the DB."""
    with ProgressDB(db_path=args.db, must_exist=args.db is not None) as db:
        stats = db.get_stats()

    total = stats["total"]
    ok = stats["ok"]
    error = stats["error"]
    pending = total - ok - error

    if getattr(args, "format", "table") == "json":
        print(json.dumps({"total": total, "ok": ok, "error": error, "pending": pending}, indent=2))
        return 0
    pct = f"{ok * 100 // total}%" if total > 0 else "0%"
    print(f"Progress: {ok} / {total} ({pct})")
    print(f"  ok:      {ok}")
    print(f"  error:   {error}")
    print(f"  pending: {pending}")
    return 0


def cmd_reprocess(args: argparse.Namespace) -> int:
    """Reset DB entries so photos get re-tagged.

    A ``--status``-scoped reset is targeted and runs immediately. The full
    reset (no ``--status``) wipes the entire ``processed_images`` table, so it
    requires explicit ``--yes`` confirmation — clearing every row by accident
    discards all tagging/geocoding progress.
    """
    with ProgressDB(db_path=args.db) as db:
        if args.status:
            count = db.reset_by_status(args.status)
        else:
            if not getattr(args, "yes", False):
                total = db.get_stats()["total"]
                print(
                    f"Refusing to reset ALL {total} processed-image row(s) without "
                    "--yes. This clears tagging/geocoding progress so every image is "
                    "re-tagged (it does not touch your photo files or already-written "
                    "tags). Re-run with --yes to confirm, or use --status error to "
                    "reset only failed images.",
                    file=sys.stderr,
                )
                return 1
            count = db.reset_all()

    print(f"Reset {count} entries for reprocessing.", file=sys.stderr)
    return 0


def _safe_tags_list(raw: object) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(t) for t in raw]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return []
        if isinstance(parsed, list):
            return [str(t) for t in parsed]
    return []


def cmd_cleanup(args: argparse.Namespace) -> int:
    """List photos flagged for cleanup and exit."""
    with ProgressDB(db_path=args.db, must_exist=args.db is not None) as db:
        candidates = db.get_cleanup_candidates(include_review=args.include_review)
        dedup_totals = db.get_dedup_totals()

    if getattr(args, "format", "table") == "json":
        doc = {
            "candidates": [
                {
                    "file_path": item["file_path"],
                    "cleanup_class": item["cleanup_class"],
                    "tags": _safe_tags_list(item.get("tags")),
                    "image_date": item.get("image_date"),
                    "nearest_city": item.get("nearest_city"),
                    "nearest_country": item.get("nearest_country"),
                }
                for item in candidates
            ],
            "duplicate_groups": dedup_totals["groups"],
            "reclaimable_bytes": dedup_totals["reclaimable_bytes"],
        }
        print(json.dumps(doc, indent=2))
        return 0

    if dedup_totals["groups"]:
        from pyimgtag.insights_report import format_bytes

        print(
            f"Duplicate groups: {dedup_totals['groups']} "
            f"({format_bytes(dedup_totals['reclaimable_bytes'])} reclaimable) — "
            "see 'pyimgtag dedup list'"
        )

    if not candidates:
        print("No cleanup candidates found.", file=sys.stderr)
        return 0

    label = "delete + review" if args.include_review else "delete"
    print(f"Cleanup candidates ({label}): {len(candidates)}")
    print()
    for item in candidates:
        tag_list = _safe_tags_list(item.get("tags"))
        tags = ", ".join(tag_list) if tag_list else "(none)"
        loc = ", ".join(p for p in (item.get("nearest_city"), item.get("nearest_country")) if p)
        parts = [f"[{item['cleanup_class']}]", item["file_path"]]
        if loc:
            parts.append(f"| {loc}")
        if item.get("image_date"):
            parts.append(f"| {item['image_date'][:10]}")
        parts.append(f"| tags: {tags}")
        print("  " + "  ".join(parts))
    return 0
