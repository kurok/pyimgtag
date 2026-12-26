"""Handlers for the ``tags`` subcommand group."""

from __future__ import annotations

import argparse
import json
import sys

from pyimgtag.progress_db import ProgressDB
from pyimgtag.tag_changes import TagChangeError, check_tag_change


def _refused(db: ProgressDB, source: str, target: str | None = None) -> int | None:
    """Return an exit code if the change would be a no-op, else ``None``.

    1 when the source tag does not exist; 2 for a request that can never
    change anything (empty name, or source equal to target).
    """
    try:
        check_tag_change(db.get_tag_counts(), source, target)
    except TagChangeError as exc:
        if exc.kind == "not_found":
            print(f"Error: {exc} (see 'pyimgtag tags list')", file=sys.stderr)
            return 1
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return None


def cmd_tags(args: argparse.Namespace) -> int:
    """Dispatch tags subcommands."""
    if not hasattr(args, "tags_action") or args.tags_action is None:
        print("Usage: pyimgtag tags <list|rename|delete|merge>", file=sys.stderr)
        return 1
    if args.tags_action == "list":
        return _handle_tags_list(args)
    if args.tags_action == "rename":
        return _handle_tags_rename(args)
    if args.tags_action == "delete":
        return _handle_tags_delete(args)
    if args.tags_action == "merge":
        return _handle_tags_merge(args)
    print(f"Unknown tags action: {args.tags_action}", file=sys.stderr)
    return 1


def _handle_tags_list(args: argparse.Namespace) -> int:
    """List all tags with image counts."""
    with ProgressDB(db_path=args.db, must_exist=args.db is not None) as db:
        counts = db.get_tag_counts()

    if getattr(args, "format", "table") == "json":
        print(json.dumps([{"tag": tag, "count": count} for tag, count in counts], indent=2))
        return 0
    if not counts:
        print("No tags found.", file=sys.stderr)
        return 0

    col_tag = max(len(t) for t, _ in counts)
    col_tag = max(col_tag, 4)
    print(f"{'TAG':<{col_tag}}  COUNT")
    print("-" * (col_tag + 8))
    for tag, count in counts:
        print(f"{tag:<{col_tag}}  {count}")
    print(f"\n{len(counts)} unique tag(s).")
    return 0


def _open_tags_db(args: argparse.Namespace) -> ProgressDB:
    """Open the tags DB, refusing to create a missing file on ``--dry-run``."""
    return ProgressDB(
        db_path=args.db,
        must_exist=bool(args.db is not None and getattr(args, "dry_run", False)),
    )


def _handle_tags_rename(args: argparse.Namespace) -> int:
    """Rename a tag across all images."""
    try:
        db_ctx = _open_tags_db(args)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    with db_ctx as db:
        refused = _refused(db, args.old_tag, args.new_tag)
        if refused is not None:
            return refused
        if args.dry_run:
            tag_counts = db.get_tag_counts()
            count = sum(c for t, c in tag_counts if t.lower() == args.old_tag.lower())
            print(
                f"[dry-run] Would rename '{args.old_tag}' → '{args.new_tag}' in {count} image(s).",
                file=sys.stderr,
            )
        else:
            count = db.rename_tag(args.old_tag, args.new_tag)
            print(
                f"Renamed '{args.old_tag}' → '{args.new_tag}' in {count} image(s).",
                file=sys.stderr,
            )
    return 0


def _handle_tags_delete(args: argparse.Namespace) -> int:
    """Delete a tag from all images."""
    try:
        db_ctx = _open_tags_db(args)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    with db_ctx as db:
        refused = _refused(db, args.tag, None)
        if refused is not None:
            return refused
        if args.dry_run:
            tag_counts = db.get_tag_counts()
            count = sum(c for t, c in tag_counts if t.lower() == args.tag.lower())
            print(f"[dry-run] Would delete '{args.tag}' from {count} image(s).", file=sys.stderr)
        else:
            count = db.delete_tag(args.tag)
            print(f"Deleted '{args.tag}' from {count} image(s).", file=sys.stderr)
    return 0


def _handle_tags_merge(args: argparse.Namespace) -> int:
    """Merge source tag into target tag across all images."""
    try:
        db_ctx = _open_tags_db(args)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    with db_ctx as db:
        refused = _refused(db, args.source_tag, args.target_tag)
        if refused is not None:
            return refused
        if args.dry_run:
            tag_counts = db.get_tag_counts()
            count = sum(c for t, c in tag_counts if t.lower() == args.source_tag.lower())
            print(
                f"[dry-run] Would merge '{args.source_tag}' → '{args.target_tag}' "
                f"in {count} image(s).",
                file=sys.stderr,
            )
        else:
            count = db.merge_tags(args.source_tag, args.target_tag)
            print(
                f"Merged '{args.source_tag}' → '{args.target_tag}' in {count} image(s).",
                file=sys.stderr,
            )
    return 0
