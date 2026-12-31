"""The keyword taxonomy shared by hierarchical XMP tags and the digiKam export.

One place owns what the tree looks like, because two features depend on them
agreeing: a library tagged with ``--hierarchical-keywords`` and the same
library exported with ``pyimgtag export --format digikam`` must land in the
same branches, or the import produces two parallel trees saying the same thing.

``Places`` nests country → region → city. That is the only order in which the
branches merge usefully: a hundred photos from one country share one node
rather than becoming a hundred siblings.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from pyimgtag.place_names import distinct_place_parts

#: Top-level branches. Singular-to-plural matches what Lightroom and digiKam
#: users already have (``People|Alice``, not ``Person|Alice``).
PEOPLE = "People"
PLACES = "Places"
TAGS = "Tags"
EVENTS = "Events"

#: Internal and Lightroom path separator. The XMP writer converts it to
#: a slash when writing digiKam's TagsList.
SEPARATOR = "|"


def _clean_segment(value: str) -> str:
    cleaned = value.replace(SEPARATOR, " ")
    while "  " in cleaned:
        cleaned = cleaned.replace("  ", " ")
    return cleaned.strip()


def join_path(*parts: str | None) -> str | None:
    """Join non-empty *parts* into one ``A|B|C`` path, or None when empty.

    Empty segments are dropped rather than preserved: a photo geocoded to a
    country but no region must produce ``Places|Spain|Madrid``, never
    ``Places|Spain||Madrid``, which would import as a nameless tag. Embedded
    ``|`` characters inside a single segment are sanitised so they cannot split
    one component into bogus hierarchy levels.
    """
    cleaned = [_clean_segment(str(p)) for p in parts if p is not None]
    non_empty = [seg for seg in cleaned if seg]
    return SEPARATOR.join(non_empty) if non_empty else None


def keyword_paths(
    tags: Iterable[str] | None = None,
    *,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    people: Iterable[str] | None = None,
    event: str | None = None,
    vocabulary_paths: dict[str, str] | None = None,
) -> list[str]:
    """Build the hierarchical keyword paths for one photo.

    *vocabulary_paths* maps a tag to its controlled-vocabulary path
    (``"beach" -> "Nature|Coast|beach"``); a tag without an entry becomes a
    direct child of ``Tags``.

    Returns them sorted and de-duplicated, so writing the same photo twice
    produces byte-identical metadata and a re-run is a no-op.
    """
    paths: set[str] = set()

    vocab = vocabulary_paths or {}
    for tag in tags or ():
        raw_tag = str(tag)
        if not raw_tag.strip():
            continue
        mapped = vocab.get(raw_tag)
        if mapped is None:
            mapped = vocab.get(raw_tag.strip().lower())
        path = join_path(TAGS, *(mapped.split(SEPARATOR) if mapped else [raw_tag]))
        if path and path != TAGS:
            paths.add(path)

    # A city named like its region or country is one node, not a folder
    # inside itself (Places|Schweiz|Zürich, not Places|Schweiz|Zürich|Zürich).
    place = join_path(PLACES, *distinct_place_parts(country, region, city))
    if place and place != PLACES:
        paths.add(place)

    for person in people or ():
        path = join_path(PEOPLE, person)
        if path and path != PEOPLE:
            paths.add(path)

    event_path = join_path(EVENTS, event)
    if event_path and event_path != EVENTS:
        paths.add(event_path)

    return sorted(paths)


def xmp_subjects(keywords: Iterable[str] | None, paths: Iterable[str]) -> list[str]:
    """Keep explicit keywords first, then add missing leaves for Adobe Bridge."""
    subjects = dict.fromkeys(keywords or ())
    for path in paths:
        leaf = path.rsplit(SEPARATOR, 1)[-1].strip()
        if leaf:
            subjects[leaf] = None
    return list(subjects)


def tree_from_paths(paths: Iterable[str]) -> dict:
    """Fold ``A|B|C`` paths into a nested ``{name: {child: {}}}`` tree."""
    tree: dict = {}
    for path in paths:
        node = tree
        for part in path.split(SEPARATOR):
            if not part:
                continue
            node = node.setdefault(part, {})
    return tree


def stars_from_score(score: int | float | None) -> int | None:
    """Map a 1-10 judge score onto the XMP standard's 1-5 stars.

    Each star covers exactly two points -- 1-2 → ★, 3-4 → ★★, 5-6 → ★★★,
    7-8 → ★★★★, 9-10 → ★★★★★ -- which is monotonic and easy to state.

    Deliberately not ``round(score / 2)``: Python rounds halves to even, so a
    5 would become 2 stars while a 7 became 4, and the mapping would have a
    kink in it nobody could predict from the outside.

    Returns None when there is no score, so a photo the judge never saw is
    left without a rating rather than given one star.
    """
    if score is None or isinstance(score, bool):
        return None
    val = float(score)
    if not math.isfinite(val):
        return None
    return max(1, min(5, math.ceil(val / 2)))
