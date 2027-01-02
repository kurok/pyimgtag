"""Handler for the ``events`` subcommand: detect, list, show, name, rename, apply."""

from __future__ import annotations

import argparse
import filecmp
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from pyimgtag.place_names import distinct_place_parts
from pyimgtag.progress_db import ProgressDB
from pyimgtag.text_fit import shorten

#: Naming sends metadata only -- never image bytes -- so it is cheap, works
#: against a local text model, and cannot leak a photo to a cloud backend.
_NAME_PROMPT = """You are naming a photo album. Below is metadata about one \
event: when it happened, where, and what the photos contain. No images are \
included.

{facts}

Reply with ONLY the album name: 2-5 words, no quotes, no punctuation at the \
end, no explanation. Prefer a name a person would recognise, like "Anna's \
birthday dinner" or "Lisbon weekend"."""


def _parse_date(raw: str | None) -> datetime | None:
    """Read the DB's capture timestamp in either stored spelling.

    ``image_date`` holds an ISO 8601 string from the Pillow path or the raw
    ``YYYY:MM:DD HH:MM:SS`` exiftool form; both have to become a datetime here
    or every photo tagged through one of the two paths would be unassignable.
    """
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) >= 10 and text[4] == ":" and text[7] == ":":
        text = text[:4] + "-" + text[5:7] + "-" + text[8:]
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    # Every taken_at must be naive to sort against the others: a stored value
    # with a zone (an older clip's UTC creation_time) becomes local wall clock.
    return when.astimezone().replace(tzinfo=None) if when.tzinfo else when


def _points(db: ProgressDB) -> list:
    """Every processed photo as a :class:`~pyimgtag.events.PhotoPoint`."""
    from pyimgtag.events import PhotoPoint

    rows = db.query_images(status="ok")
    points = []
    for row in rows:
        place = row.get("nearest_city") or row.get("nearest_region") or row.get("nearest_country")
        points.append(
            PhotoPoint(
                file_path=row["file_path"],
                taken_at=_parse_date(row.get("image_date")),
                lat=row.get("gps_lat"),
                lon=row.get("gps_lon"),
                place=place,
                event_hint=row.get("event_hint"),
                tags=tuple(row.get("tags_list") or ()),
            )
        )
    return points


def cmd_events(args: argparse.Namespace) -> int:
    """Dispatch to the selected ``events`` action."""
    actions = {
        "detect": _detect,
        "list": _list,
        "show": _show,
        "name": _name,
        "rename": _rename,
        "apply": _apply,
    }
    handler = actions.get(getattr(args, "events_action", None) or "")
    if handler is None:
        print("Usage: pyimgtag events {detect|list|show|name|rename|apply}", file=sys.stderr)
        return 1
    # list/show only read: a missing, explicitly named --db is an error, not
    # a new empty database.
    read_only = args.events_action in ("list", "show")
    with ProgressDB(db_path=args.db, must_exist=read_only and args.db is not None) as db:
        return handler(args, db)


def refresh_capture_dates(db: ProgressDB) -> dict[str, int]:
    """Re-read every row's capture date from its file and store the result.

    Rows tagged before file times stopped standing in for capture dates can
    carry the day a file was copied. This reads the date the way ``run`` does
    now -- :func:`~pyimgtag.exif_reader.read_exif`, plus the container date
    for a clip -- and writes only ``image_date``. No model and no geocoder is
    called, and the freshness columns are untouched, so ``run`` still skips
    the files.

    A row is left alone when its file is gone, or when the file cannot be
    read (a clip without ffprobe): "unknown" is not the same as "undated".

    Returns:
        Counts: ``checked`` (files read), ``changed`` (a different date,
        including a new one), ``undated`` (had a date, now has none),
        ``missing`` and ``unreadable`` (rows left alone).
    """
    from pyimgtag.commands.run import clip_container_date
    from pyimgtag.exif_reader import read_exif
    from pyimgtag.video import VideoToolError

    counts = {"checked": 0, "changed": 0, "undated": 0, "missing": 0, "unreadable": 0}
    writes: list[tuple[str, str | None]] = []
    for file_path, stored, media_type in db.capture_date_rows():
        path = Path(file_path)
        if not path.is_file():
            counts["missing"] += 1
            continue
        try:
            date = read_exif(path).date_original
            if date is None and media_type == "video":
                date = clip_container_date(path)
        except (OSError, ValueError, VideoToolError) as exc:
            print(f"  could not read {file_path}: {exc}", file=sys.stderr)
            counts["unreadable"] += 1
            continue
        counts["checked"] += 1
        if date == stored:
            continue
        writes.append((file_path, date))
        # The stored spelling may differ (raw exiftool vs ISO) for the same
        # instant; rewrite it, but count only a real change of date.
        if _parse_date(stored) != _parse_date(date):
            counts["changed"] += 1
            if stored and date is None:
                counts["undated"] += 1
    db.update_image_dates(writes)
    return counts


def _detect(args: argparse.Namespace, db: ProgressDB) -> int:
    from pyimgtag.events import detect_events, fallback_name

    if getattr(args, "refresh_dates", False):
        counts = refresh_capture_dates(db)
        print(
            f"Re-read capture dates of {counts['checked']} file(s): "
            f"{counts['changed']} changed, {counts['undated']} now undated.",
            file=sys.stderr,
        )
        skipped = counts["missing"] + counts["unreadable"]
        if skipped:
            print(
                f"  {counts['missing']} missing and {counts['unreadable']} unreadable "
                "file(s) kept their stored date.",
                file=sys.stderr,
            )

    points = _points(db)
    if not points:
        print("No processed photos to cluster. Run 'pyimgtag run' first.", file=sys.stderr)
        return 0

    events, unassigned = detect_events(
        points,
        gap_hours=args.gap_hours,
        distance_km=args.distance_km,
    )
    clusters = [
        {
            "members": [p.file_path for p in event.members],
            "started_at": event.started_at.isoformat(timespec="seconds"),
            "ended_at": event.ended_at.isoformat(timespec="seconds"),
            "place": event.places[0] if event.places else None,
            "trip": event.trip,
            "fallback_name": fallback_name(event),
        }
        for event in events
    ]
    counts = db.reconcile_events(clusters)

    trips = len({e.trip for e in events if e.trip is not None})
    print(
        f"{len(events)} event(s), {trips} trip(s) from {len(points) - len(unassigned)} photo(s).",
        file=sys.stderr,
    )
    print(
        f"  {counts['created']} new, {counts['updated']} updated, {counts['removed']} removed.",
        file=sys.stderr,
    )
    if unassigned:
        print(
            f"  {len(unassigned)} photo(s) have no capture date "
            f"(see 'pyimgtag events list --unassigned').",
            file=sys.stderr,
        )
    return 0


def _list(args: argparse.Namespace, db: ProgressDB) -> int:
    import json as _json

    if args.unassigned:
        # Deliberately recomputed rather than stored: "no capture date" is a
        # property of the photo, and storing it would need invalidating every
        # time a row is re-tagged.
        undated = [p.file_path for p in _points(db) if p.taken_at is None]
        if args.format == "json":
            print(_json.dumps(undated, indent=2))
        else:
            for path in undated:
                print(path)
        print(f"\n{len(undated)} photo(s) with no capture date.", file=sys.stderr)
        return 0

    events = db.list_events(limit=args.limit)
    if args.format == "json":
        print(_json.dumps(events, indent=2))  # "[]" when there are none
    if not events:
        print("No events yet. Run 'pyimgtag events detect'.", file=sys.stderr)
        return 0
    if args.format == "json":
        return 0

    # Generated names repeat (every day of a trip reads "Lisbon — June 2024").
    # Such rows show the folder name 'events apply --export-dir' gives them,
    # which is how the folders on disk tell them apart too. Computed over every
    # event in apply's order, so it matches whatever --limit shows here.
    all_events = events if args.limit is None else db.list_events()
    used: set[str] = set()
    suffixes = {event["id"]: _folder_name(event, used)[1] for event in all_events}
    repeated = False

    name_w = 34
    print(f"{'ID':>5}  {'NAME':<{name_w}}  {'DATES':<23}  {'TRIP':>4}  {'PHOTOS':>6}")
    print("-" * (5 + 2 + name_w + 2 + 23 + 2 + 4 + 2 + 6))
    for event in events:
        name = event["name"] or ""
        suffix = suffixes.get(event["id"], "")
        if suffix:
            # The folder's suffix (" (2024-09-01)" or " (17)") is what tells the
            # rows apart, so it is kept whole and the name is shortened instead.
            name = shorten(name, name_w - len(suffix)) + suffix
            repeated = True
        if len(name) > name_w:
            # Mark the cut; the full name is in 'events show <id>'.
            name = name[: name_w - 1] + "…"
        dates = f"{(event['started_at'] or '')[:10]} .. {(event['ended_at'] or '')[:10]}"
        trip = "" if event["trip_id"] is None else str(event["trip_id"])
        print(
            f"{event['id']:>5}  {name:<{name_w}}  {dates:<23}  {trip:>4}  {event['photo_count']:>6}"
        )
    print(f"\n{len(events)} event(s).", file=sys.stderr)
    if repeated:
        print(
            "Events that share a name are listed by the folder name "
            "'events apply --export-dir' gives each of them.",
            file=sys.stderr,
        )
    return 0


def _show(args: argparse.Namespace, db: ProgressDB) -> int:
    import json as _json

    event = db.get_event(args.event_id)
    if event is None:
        print(f"Error: no event with id {args.event_id}.", file=sys.stderr)
        return 1
    if args.format == "json":
        print(_json.dumps(event, indent=2))
        return 0
    print(f"{event['name']}  (id {event['id']})")
    print(f"  {event['started_at']} .. {event['ended_at']}")
    if event["place"]:
        print(f"  {event['place']}")
    print(f"  {len(event['members'])} photo(s)")
    for path in event["members"]:
        print(f"    {path}")
    return 0


def _event_facts(
    db: ProgressDB,
    event: dict,
    *,
    rows_by_path: dict[str, dict] | None = None,
    people_by_path: dict[str, set[str]] | None = None,
) -> str:
    """The metadata-only description a naming model is given.

    Image bytes are never part of this. Naming reads what the tagger already
    extracted, which is what keeps it cheap enough to run against a local text
    model and stops a photo reaching a cloud backend that never saw one.
    """
    paths = db.event_paths(event["id"])
    if rows_by_path is not None:
        rows = [rows_by_path[p] for p in paths if p in rows_by_path]
    else:
        rows = [row for row in db.query_images(status="ok") if row["file_path"] in paths]

    tags: dict[str, int] = {}
    hints: dict[str, int] = {}
    places: dict[str, int] = {}
    for row in rows:
        for tag in row.get("tags_list") or ():
            tags[tag] = tags.get(tag, 0) + 1
        if row.get("event_hint"):
            hints[row["event_hint"]] = hints.get(row["event_hint"], 0) + 1
        # Once per photo per distinct name: a city named like its region is
        # one place, not two votes for the album name.
        for name in distinct_place_parts(
            row.get("nearest_city"), row.get("nearest_region"), row.get("nearest_country")
        ):
            places[name] = places.get(name, 0) + 1

    def _top(counter: dict[str, int], n: int) -> list[str]:
        return [k for k, _ in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]

    if people_by_path is not None:
        found_people: set[str] = set()
        for p in paths:
            found_people.update(people_by_path.get(p, ()))
        people = sorted(found_people)
    else:
        people = sorted(
            {
                person.label
                for person in db.get_persons()
                if person.label and db.paths_for_person_label(person.label) & paths
            }
        )

    lines = [
        f"Dates: {event['started_at']} to {event['ended_at']}",
        f"Photos: {len(paths)}",
    ]
    if places:
        lines.append(f"Places: {', '.join(_top(places, 4))}")
    if tags:
        lines.append(f"Common tags: {', '.join(_top(tags, 10))}")
    if hints:
        lines.append(f"Event hints: {', '.join(_top(hints, 5))}")
    if people:
        lines.append(f"People: {', '.join(people[:8])}")
    return "\n".join(lines)


def _name(args: argparse.Namespace, db: ProgressDB) -> int:
    pending = db.unnamed_events()
    if not pending:
        print("Every event already has a name.", file=sys.stderr)
        return 0

    client = None
    if not args.fallback_only:
        try:
            client = _naming_client(args)
        except Exception as exc:  # noqa: BLE001 — falls back rather than failing
            print(
                f"Warning: no naming backend available ({type(exc).__name__}: {exc}). "
                f"Keeping the generated names.",
                file=sys.stderr,
            )

    # Pre-index rows and person labels once so naming E events is O(N)
    # rather than re-scanning the whole library per event.
    rows_by_path: dict[str, dict] | None = None
    people_by_path: dict[str, set[str]] | None = None
    if client is not None:
        rows_by_path = {r["file_path"]: r for r in db.query_images(status="ok")}
        people_by_path = {}
        for person in db.get_persons():
            if not person.label:
                continue
            for path in db.paths_for_person_label(person.label):
                people_by_path.setdefault(path, set()).add(person.label)

    named = 0
    try:
        for event in pending:
            if client is None:
                continue
            facts = _event_facts(
                db, event, rows_by_path=rows_by_path, people_by_path=people_by_path
            )
            try:
                suggestion = client(_NAME_PROMPT.format(facts=facts))
            except Exception as exc:  # noqa: BLE001 — one failure must not end the run
                print(f"  event {event['id']}: naming failed ({exc})", file=sys.stderr)
                continue
            cleaned = " ".join(str(suggestion).strip().splitlines()[:1].__iter__()).strip(" .\"'")
            if cleaned:
                db.set_event_name(event["id"], cleaned[:120], "model")
                named += 1
                if args.verbose:
                    print(f"  {event['id']}: {cleaned}", file=sys.stderr)
    finally:
        closer = getattr(client, "close", None)
        if callable(closer):
            closer()

    print(
        f"{named} event(s) named by the model; {len(pending) - named} kept their generated name.",
        file=sys.stderr,
    )
    return 0


def _naming_client(args: argparse.Namespace) -> Any:
    """A ``str -> str`` callable over the configured text backend.

    Ollama only, for now. The cloud clients in :mod:`pyimgtag.cloud_clients`
    are vision clients: their payload builders are shaped around an image
    part, and naming needs a text-only call. Rather than guess at three
    provider payloads that cannot be exercised here, this says so and leaves
    the deterministic names in place -- which is why ``events name`` is
    optional rather than a prerequisite.
    """
    import os

    backend = args.backend or os.environ.get("PYIMGTAG_BACKEND") or "ollama"
    if backend != "ollama":
        raise RuntimeError(
            f"event naming currently supports --backend ollama only "
            f"(got {backend!r}); the generated names are kept"
        )

    from pyimgtag.ollama_client import OllamaClient
    from pyimgtag.ollama_defaults import ollama_url_from_env

    kwargs: dict[str, Any] = {
        "base_url": getattr(args, "ollama_url", None) or ollama_url_from_env()
    }
    if getattr(args, "model", None):
        kwargs["model"] = args.model
    client = OllamaClient(**kwargs)

    def _call(prompt: str) -> str:
        return client.generate_text(prompt)

    closer = getattr(client, "close", None)
    if callable(closer):
        _call.close = closer  # type: ignore[attr-defined]
    return _call


def _rename(args: argparse.Namespace, db: ProgressDB) -> int:
    name = args.name.strip()
    if not name:
        print("Error: the new name is empty.", file=sys.stderr)
        return 2
    if not db.rename_event(args.event_id, name):
        print(f"Error: no event with id {args.event_id}.", file=sys.stderr)
        return 1
    print(f"Event {args.event_id} renamed to {name!r}.", file=sys.stderr)
    return 0


def _safe_dirname(name: str) -> str:
    """A directory name that survives every filesystem this runs on.

    Windows rejects ``<>:"/\\|?*``; macOS and Linux only reject the separator,
    but a shared export folder should not change shape depending on where it
    was written.
    """
    cleaned = "".join("-" if ch in '<>:"/\\|?*' else ch for ch in name)
    cleaned = " ".join(cleaned.split()).strip(". ")
    return cleaned[:100] or "event"


_DIRNAME_MAX = 100


def _folder_name(event: dict, used: set[str]) -> tuple[str, str]:
    """The folder for *event* that no earlier event has taken, and its suffix.

    The plain name first, then the start date, then the event id appended —
    all stable across runs, so re-exporting lands on the same folders rather
    than shuffling them. The name is shortened to leave room for the suffix:
    a suffix cut off by the length cap would put two events in one folder.

    Returns:
        ``(folder, suffix)``; *suffix* is ``""`` when the plain name was free,
        else the ``" (YYYY-MM-DD)"`` or ``" (id)"`` that was added.
    """
    base = _safe_dirname(event["name"] or "")
    date = (event.get("started_at") or "")[:10]
    suffixes = ["", f" ({date})" if date else None, f" ({event['id']})"]
    candidate = base
    suffix = ""
    for suffix in (s for s in suffixes if s is not None):
        # The suffixes hold only digits, '-', spaces and parentheses, which
        # every filesystem accepts, so only the base needs trimming.
        candidate = base[: _DIRNAME_MAX - len(suffix)].rstrip(". ") + suffix
        # Photos and most macOS and Windows disks take "Trip" and "TRIP" as one.
        if candidate.casefold() not in used:
            break
    used.add(candidate.casefold())
    return candidate, suffix


def _unique_dirname(event: dict, used: set[str]) -> str:
    """The folder name :func:`_folder_name` picks for *event*."""
    return _folder_name(event, used)[0]


def _apply(args: argparse.Namespace, db: ProgressDB) -> int:
    events = db.list_events()
    if not events:
        print("No events yet. Run 'pyimgtag events detect'.", file=sys.stderr)
        return 0

    if args.export_dir:
        return _apply_export(args, db, events)
    if args.photos_albums:
        return _apply_photos_albums(args, db, events)
    if args.write_keywords:
        return _apply_keywords(args, db, events)
    print(
        "Choose what to create: --export-dir DIR, --photos-albums, or --write-keywords.",
        file=sys.stderr,
    )
    return 1


def _album_entry(folder: Path, source: Path, taken: set[Path]) -> tuple[Path, bool]:
    """Where *source* belongs in *folder*, and whether an earlier run put it there.

    Photos of one name become ``IMG_1.jpg``, ``IMG_1_2.jpg``, ... in a stable
    order. Every numbered name is compared with the source, so that a second
    run finds its own links and copies and does not add more. An entry in
    *taken* belongs to another photo of this run, even when the bytes match.
    """
    number = 1
    while True:
        entry = folder / (source.name if number == 1 else f"{source.stem}_{number}{source.suffix}")
        if not (entry.exists() or entry.is_symlink()):
            return entry, False
        if entry not in taken and _is_album_entry_of(entry, source):
            return entry, True
        number += 1


def _is_album_entry_of(entry: Path, source: Path) -> bool:
    """True when *entry* links to *source* or is a copy of it."""
    try:
        return entry.resolve() == source.resolve() or (
            not entry.is_symlink() and filecmp.cmp(entry, source, shallow=False)
        )
    except OSError:
        return False


def _apply_export(args: argparse.Namespace, db: ProgressDB, events: list[dict]) -> int:
    import os
    import shutil

    from pyimgtag.cleanup_drift import (
        ICLOUD_SKIP_NOTE,
        MISSING_NOTE,
        missing_from_disk,
        only_in_icloud,
    )

    dry_run = bool(getattr(args, "dry_run", False))
    root = Path(args.export_dir).expanduser()
    if not dry_run:
        root.mkdir(parents=True, exist_ok=True)
    made = linked = skipped = failed = missing = 0
    # Two events can legitimately share a name -- consecutive days of one trip
    # both read "Lisbon — June 2024" -- and without this they would silently
    # merge into one folder holding both days.
    used: set[str] = set()
    for event in events:
        folder = root / _unique_dirname(event, used)
        if not dry_run:
            folder.mkdir(exist_ok=True)
        made += 1
        taken: set[Path] = set()
        for source in sorted(db.event_paths(event["id"])):
            src = Path(source)
            icloud = only_in_icloud(source)
            # A link can be made now and works again when the photo is back.
            if args.copy and icloud:
                print(f"  {src.name}: {ICLOUD_SKIP_NOTE}", file=sys.stderr)
                skipped += 1
                continue
            # Neither a copy of it nor a link to it would show a photo.
            if not icloud and missing_from_disk(source):
                print(f"  {src}: {MISSING_NOTE}", file=sys.stderr)
                missing += 1
                failed += 1
                continue
            abs_src = Path(os.path.abspath(src))
            dest, done = _album_entry(folder, abs_src, taken)
            taken.add(dest)
            if done:
                skipped += 1
                continue
            if dry_run:
                linked += 1
                continue
            try:
                if args.copy:
                    shutil.copy2(abs_src, dest)
                else:
                    # Symlinks by default: an album of 4,000 photos should not
                    # double the library's size to exist.
                    os.symlink(abs_src, dest)
                linked += 1
            except OSError as exc:
                print(f"  {src}: {exc}", file=sys.stderr)
                failed += 1
    verb = "copied" if args.copy else "linked"
    prefix = "[dry-run] Would create " if dry_run else ""
    if missing:
        print(f"{missing} photo(s) are missing from disk.", file=sys.stderr)
    extra = f", {failed} failed" if failed else ""
    print(
        f"{prefix}{made} folder(s) under {root}; {linked} photo(s) {verb}, "
        f"{skipped} skipped{extra}.",
        file=sys.stderr,
    )
    # A preview has done nothing that could fail.
    return 1 if failed and not dry_run else 0


def _apply_photos_albums(args: argparse.Namespace, db: ProgressDB, events: list[dict]) -> int:
    import sys as _sys

    if _sys.platform != "darwin":
        print(
            "--photos-albums needs macOS (it drives Apple Photos through osascript). "
            "Use --export-dir on this platform.",
            file=sys.stderr,
        )
        return 1

    from pyimgtag.applescript_writer import add_to_album

    touched = added = absent = failed = 0
    used: set[str] = set()
    # Oldest id first: an event that is detected later must not take the album
    # of an earlier one, because photos cannot be taken out of it again.
    for event in sorted(events, key=lambda event: event["id"]):
        album = (event["name"] or "event") + _folder_name(event, used)[1]
        paths = sorted(db.event_paths(event["id"]))
        if not paths:
            continue
        # Album membership only: nothing is moved, renamed or deleted in the
        # user's Photos library by this command.
        ok, count = add_to_album(album, paths, dry_run=args.dry_run)
        if ok:
            touched += bool(count)
            added += count
            absent += len(paths) - count
        else:
            failed += 1
    if args.dry_run:
        print(
            f"[dry-run] Would fill {touched} album(s) with up to {added} photo(s).",
            file=sys.stderr,
        )
        return 0
    extra = f", {absent} not found in Photos" if absent else ""
    print(
        f"{touched} album(s) touched, {added} photo(s) in them{extra}, {failed} failed.",
        file=sys.stderr,
    )
    return 1 if failed else 0


def _apply_keywords(args: argparse.Namespace, db: ProgressDB, events: list[dict]) -> int:
    from pyimgtag.cleanup_drift import (
        ICLOUD_SKIP_NOTE,
        MISSING_NOTE,
        missing_from_disk,
        only_in_icloud,
    )
    from pyimgtag.dedup_groups import is_photos_library_path
    from pyimgtag.exif_writer import (
        SUPPORTED_DIRECT_WRITE_EXTENSIONS,
        write_exif_description,
        write_xmp_sidecar,
    )

    hierarchical_wanted = getattr(args, "hierarchical_keywords", False)
    written = failed = skipped = missing = 0
    for event in events:
        keyword = f"Event/{event['name']}"
        hierarchical = None
        if hierarchical_wanted:
            from pyimgtag.hierarchy import keyword_paths

            hierarchical = keyword_paths(event=event["name"])
        for path in sorted(db.event_paths(event["id"])):
            if is_photos_library_path(path):
                print(
                    f"  {Path(path).name}: skipping Apple Photos library original "
                    "(use --photos-albums instead)",
                    file=sys.stderr,
                )
                skipped += 1
                continue
            # Route RAW/unsupported extensions to XMP sidecars so we never
            # corrupt proprietary RAW binaries.
            to_sidecar = Path(path).suffix.lower() not in SUPPORTED_DIRECT_WRITE_EXTENSIONS
            if only_in_icloud(path, to_sidecar=to_sidecar):
                print(f"  {Path(path).name}: {ICLOUD_SKIP_NOTE}", file=sys.stderr)
                skipped += 1
                continue
            if args.dry_run:
                if missing_from_disk(path, to_sidecar=to_sidecar):
                    print(f"  {path}: {MISSING_NOTE}", file=sys.stderr)
                    missing += 1
                    failed += 1
                else:
                    written += 1
                continue
            # merge=True: the event keyword joins the tags the run already
            # wrote rather than replacing somebody's whole keyword list.
            if to_sidecar:
                error = write_xmp_sidecar(
                    path, keywords=[keyword], merge=True, hierarchical=hierarchical
                )
            else:
                error = write_exif_description(
                    path, keywords=[keyword], merge=True, hierarchical=hierarchical
                )
            if error is None:
                written += 1
            else:
                gone = missing_from_disk(path, to_sidecar=to_sidecar)
                missing += gone
                note = f" ({MISSING_NOTE})" if gone else ""
                print(f"  {path}: {error}{note}", file=sys.stderr)
                failed += 1
    if missing:
        print(f"{missing} photo(s) are missing from disk.", file=sys.stderr)
    prefix = "would write" if args.dry_run else "wrote"
    extra = f"; {skipped} skipped" if skipped else ""
    print(f"{prefix} {written} keyword(s); {failed} failed{extra}.", file=sys.stderr)
    return 1 if failed and not args.dry_run else 0
