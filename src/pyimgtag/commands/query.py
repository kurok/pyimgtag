"""Handler for the ``query`` subcommand."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from pyimgtag.progress_db import ProgressDB
from pyimgtag.text_fit import elide_path, pad, shorten


def _rollup_tags(args: argparse.Namespace) -> list[str] | None:
    """Expand ``--tag`` into itself + vocabulary descendants for ``--include-children``.

    Returns ``None`` when roll-up is not requested. Raises
    :class:`pyimgtag.vocabulary.VocabularyError` on a bad vocabulary file.
    """
    if not getattr(args, "include_children", False):
        return None
    from pyimgtag.vocabulary import load_vocabulary

    path = getattr(args, "vocabulary", None) or os.environ.get("PYIMGTAG_VOCABULARY") or ""
    vocabulary = load_vocabulary(str(path))  # path presence is enforced by the parser
    return vocabulary.descendants(args.tag)


#: How many place names a "no match" hint lists before summarizing the rest.
_PLACES_SHOWN = 15


def suggest_places(args: argparse.Namespace) -> None:
    """After a miss on --country/--city, list the names the library has.

    Places are stored under one native name ("Schweiz"), so a guess in another
    language can miss; this shows what would match instead of leaving the user
    to guess again. Shared by ``query`` and ``search``.

    Args:
        args: Parsed arguments carrying ``db`` and optional ``country``/``city``.
    """
    asked: list[tuple[str, str]] = [
        (kind, str(getattr(args, kind)))
        for kind in ("country", "city")
        if getattr(args, kind, None) is not None
    ]
    if not asked:
        return
    with ProgressDB(db_path=args.db, must_exist=args.db is not None) as db:
        for kind, typed in asked:
            only_place = (
                db.query_images(country=typed, limit=1)
                if kind == "country"
                else db.query_images(city=typed, limit=1)
            )
            if only_place:
                continue  # this place has photos: another filter emptied the result
            names = [name for name, _ in db.place_names(kind)]
            if not names:
                print(f"The library has no {kind} names yet.", file=sys.stderr)
                continue
            shown = ", ".join(sorted(names[:_PLACES_SHOWN], key=str.casefold))
            more = len(names) - _PLACES_SHOWN
            tail = f" (and {more} more)" if more > 0 else ""
            noun = "countries" if kind == "country" else "cities"
            print(
                f'No {kind} matched "{typed}". The library has {noun}: {shown}{tail}',
                file=sys.stderr,
            )


def cmd_query(args: argparse.Namespace) -> int:
    """Execute the query subcommand."""
    import json as _json

    from pyimgtag.vocabulary import VocabularyError

    try:
        tags_any = _rollup_tags(args)
    except VocabularyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    with ProgressDB(db_path=args.db, must_exist=args.db is not None) as db:
        event_id = getattr(args, "event", None)
        if event_id is not None and db.get_event(event_id) is None:
            print(f"Error: no event with id {event_id}.", file=sys.stderr)
            return 1

        has_text: bool | None = None
        if args.has_text:
            has_text = True
        elif args.no_text:
            has_text = False

        offset = getattr(args, "offset", 0)
        filters: dict[str, Any] = dict(
            # Roll-up switches from substring to exact-set matching.
            tag=None if tags_any is not None else args.tag,
            has_text=has_text,
            cleanup_class=args.cleanup,
            scene_category=args.scene_category,
            city=args.city,
            country=args.country,
            status=args.status,
            tags_any=tags_any,
            bbox=getattr(args, "bbox", None),
            # --year and --month are mutually exclusive, so at most one of
            # these is set; both are already validated ISO prefixes.
            date_prefix=getattr(args, "month", None) or getattr(args, "year", None),
            media_type=getattr(args, "media_type", None),
            # In SQL, so --limit counts this event's photos.
            event_id=event_id,
        )
        results = db.query_images(**filters, limit=args.limit, offset=offset)
        # An empty page of a match is not a failed search.
        past_the_end = not results and offset > 0 and bool(db.query_images(**filters, limit=1))

    if tags_any is not None:
        print(f"Matching tags: {', '.join(tags_any)}", file=sys.stderr)

    fmt = args.format
    if not results:
        if fmt == "json":
            print("[]")  # an empty answer is still a JSON document
        if past_the_end:
            print(f"No images at offset {offset}: the filters match fewer.", file=sys.stderr)
        else:
            print("No images matched the given filters.", file=sys.stderr)
            suggest_places(args)
        return 0

    if fmt == "paths":
        for r in results:
            print(r["file_path"])
    elif fmt == "json":
        print(_json.dumps(results, indent=2))
    else:
        # table format
        col_path = 50
        col_tags = 40
        col_cat = 15
        col_clean = 8
        header = (
            f"{'PATH':<{col_path}}  {'TAGS':<{col_tags}}  "
            f"{'CATEGORY':<{col_cat}}  {'CLEANUP':<{col_clean}}"
        )
        print(header)
        print("-" * len(header))
        for r in results:
            path_str = elide_path(r["file_path"], col_path)
            tags_str = shorten(", ".join(r["tags_list"]), col_tags)
            cat_str = (r["scene_category"] or "")[:col_cat]
            clean_str = (r["cleanup_class"] or "")[:col_clean]
            print(
                f"{pad(path_str, col_path)}  {pad(tags_str, col_tags)}  "
                f"{cat_str:<{col_cat}}  {clean_str:<{col_clean}}"
            )
        print(f"\n{len(results)} image(s) found.", file=sys.stderr)
    return 0
