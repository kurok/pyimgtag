"""``run``, ``faces apply`` and ``events apply``: what each one leaves in the files.

Alone, in sequence and twice, into the photo and into a sidecar. ExifTool reads
the result. The expected names are typed by hand. ``run`` works on stored tags,
so its rows stand for the metadata path only and count as simulated.
"""

from __future__ import annotations

import pytest

from tests.e2e_support import fake_ollama
from tests.workflows.metadata_support import (
    CAPTION,
    DIGIKAM,
    IPTC,
    LIGHTROOM,
    MODEL,
    RATING,
    SUBJECT,
    Library,
    Photo,
    changed,
    digest,
    metadata,
    names,
    picture,
    prepare,
    requires_exiftool,
    tree,
)

pytestmark = requires_exiftool

XP = "IFD0:XPKeywords"

#: What another program stored before. None of it may change unless a test says so.
FOREIGN = (
    *("-XMP-dc:Subject=family", "-XMP-dc:Subject=archive", "-IPTC:Keywords=family"),
    *("-XMP-lr:HierarchicalSubject=Albums|Best", "-XMP-digiKam:TagsList=Albums/Best"),
    *("-XMP-dc:Creator=Jane Roe", "-XMP-dc:Rights=CC0", "-IPTC:City=Porto"),
    *("-XMP-xmp:Rating=2", "-XMP-dc:Description=old caption", "-EXIF:Artist=Jane Roe"),
    *("-EXIF:DateTimeOriginal=2026:06:14 10:11:12", "-EXIF:CreateDate=2026:06:14 10:11:12"),
    *("-EXIF:GPSLatitude=39.36", "-EXIF:GPSLatitudeRef=N"),
    *("-EXIF:GPSLongitude=9.16", "-EXIF:GPSLongitudeRef=W"),
)

#: The two places that a command can write to: flags for it, and the file to read.
TARGETS = [pytest.param(False, id="embedded"), pytest.param(True, id="sidecar")]


def write_flag(sidecar: bool) -> str:
    return "--sidecar-only" if sidecar else "--write-exif"


# --- faces apply ------------------------------------------------------------


@pytest.mark.workflow("CLI-12", case="success", kind="real")
@pytest.mark.parametrize("sidecar", TARGETS)
def test_faces_apply_merges_people_and_paths(library: Library, sidecar: bool) -> None:
    photo = prepare(picture(library / "group.jpg"), *FOREIGN)
    library.seed(Photo("group.jpg", people=["Łukasz Żak", "山田 太郎", "AC/DC Bo", "Ana|Maria"]))
    before, original = metadata(photo), digest(photo)

    output = library.faces(write_flag(sidecar), "--hierarchical-keywords")

    assert "Wrote person keywords to 1/1 image(s)." in output
    target = photo.with_suffix(".xmp") if sidecar else photo
    after = metadata(target)
    people = ["person:AC/DC Bo", "person:Ana|Maria", "person:Łukasz Żak", "person:山田 太郎"]
    leaves = ["AC/DC Bo", "Ana Maria", "Łukasz Żak", "山田 太郎"]
    assert names(after, SUBJECT) == sorted(["family", "archive", *people, *leaves])
    # A pipe inside a name is no new level, and digiKam gets no extra slash.
    assert names(after, LIGHTROOM) == sorted(["Albums|Best", *(f"People|{n}" for n in leaves)])
    assert names(after, DIGIKAM) == sorted(
        ["Albums/Best", "People/AC／DC Bo", "People/Ana Maria", "People/Łukasz Żak"]
        + ["People/山田 太郎"]
    )
    assert after[RATING] == 2
    assert after[CAPTION] == "old caption"
    if sidecar:
        assert digest(photo) == original
    else:
        # IPTC gets the flat keywords alone, never the added leaves.
        assert names(after, IPTC) == sorted(["family", *people])
        assert changed(before, after) == {SUBJECT, LIGHTROOM, DIGIKAM, IPTC}


@pytest.mark.workflow("CLI-12", case="safety", kind="real")
@pytest.mark.parametrize("sidecar", TARGETS)
def test_faces_apply_dry_run_and_repeat(library: Library, sidecar: bool) -> None:
    photo = prepare(
        picture(library / "one.jpg"),
        *FOREIGN,
        "-XMP-digiKam:TagsList=People|Alice",  # an older pyimgtag wrote pipes here
        "-XMP-digiKam:TagsList=Work|Client",  # not ours: it stays as it is
    )
    library.seed(Photo("one.jpg", people=["Alice"]))
    files = tree(library.photos)
    flags = (write_flag(sidecar), "--hierarchical-keywords")

    preview = library.faces(*flags, "--dry-run")

    assert "[dry-run] one.jpg: person:Alice" in preview
    assert "Would write to 1 image(s)." in preview
    assert tree(library.photos) == files

    target = photo.with_suffix(".xmp") if sidecar else photo
    library.faces(*flags)
    first = metadata(target)
    library.faces(*flags)

    assert metadata(target) == first
    assert names(first, SUBJECT) == ["Alice", "archive", "family", "person:Alice"]
    assert names(first, LIGHTROOM) == ["Albums|Best", "People|Alice"]
    assert names(first, DIGIKAM) == ["Albums/Best", "People/Alice", "Work|Client"]
    assert first["XMP-dc:Creator"] == ["Jane Roe"]


@pytest.mark.workflow("CLI-12", case="safety", kind="real")
def test_faces_apply_names_every_photo_that_it_could_not_write(library: Library) -> None:
    picture(library / "good.jpg")
    (library / "broken.jpg").write_bytes(b"not a picture")
    for gone in ("gone.jpg", "gone.webp"):
        picture(library / gone)
    library.seed(
        *(Photo(n, people=["Alice"]) for n in ("good.jpg", "broken.jpg", "gone.jpg", "gone.webp"))
    )
    (library / "gone.jpg").unlink()
    (library / "gone.webp").unlink()

    output = library.faces("--write-exif", code=1)

    assert "Wrote person keywords to 1/4 image(s); 3 failed." in output
    for name in ("broken.jpg", "gone.jpg", "gone.webp"):
        assert f"{name}: FAILED" in output
    assert (library / "broken.jpg").read_bytes() == b"not a picture"
    assert sorted(tree(library.photos)) == ["broken.jpg", "good.jpg"]


# --- events apply -----------------------------------------------------------


def test_events_apply_fails_when_one_keyword_was_not_written(library: Library) -> None:
    """A photo of Apple Photos is skipped on purpose, and that alone is no failure.

    No marker: the only checklist row of ``events apply`` is about Photos albums.
    """
    picture(library / "good.jpg")
    original = library / "Test.photoslibrary/originals/A/one.jpg"
    original.parent.mkdir(parents=True)
    picture(original)
    library.seed(Photo("good.jpg"), Photo("Test.photoslibrary/originals/A/one.jpg"))
    library.event("Trip", "good.jpg", "Test.photoslibrary/originals/A/one.jpg")
    output = library.events("--write-keywords")
    assert "wrote 1 keyword(s); 0 failed; 1 skipped." in output

    (library / "broken.jpg").write_bytes(b"not a picture")
    library.seed(Photo("broken.jpg"))
    library.event("Other", "broken.jpg")
    assert "would write 2 keyword(s)" in library.events("--write-keywords", "--dry-run")
    output = library.events("--write-keywords", code=1)
    assert "wrote 1 keyword(s); 1 failed; 1 skipped." in output
    assert (library / "broken.jpg").read_bytes() == b"not a picture"


@pytest.mark.workflow("CLI-28", case="success", kind="real")
def test_events_apply_adds_the_event_and_its_path(library: Library) -> None:
    photo = prepare(picture(library / "a.jpg"), *FOREIGN)
    (library / "b.nef").write_bytes(b"synthetic, not a real NEF")
    library.seed(Photo("a.jpg"), Photo("b.nef"))
    library.event("Łódź / Żuraw 2026", "a.jpg", "b.nef")
    before, raw = metadata(photo), digest(library / "b.nef")

    output = library.events("--write-keywords", "--hierarchical-keywords")

    assert "wrote 2 keyword(s); 0 failed." in output
    after = metadata(photo)
    assert changed(before, after) == {SUBJECT, LIGHTROOM, DIGIKAM, IPTC}
    flat, leaf = "Event/Łódź / Żuraw 2026", "Łódź / Żuraw 2026"
    assert names(after, SUBJECT) == sorted(["family", "archive", flat, leaf])
    assert names(after, IPTC) == sorted(["family", flat])
    assert names(after, LIGHTROOM) == ["Albums|Best", f"Events|{leaf}"]
    assert names(after, DIGIKAM) == ["Albums/Best", "Events/Łódź ／ Żuraw 2026"]
    # A proprietary RAW file is never touched. Its sidecar gets the same names.
    assert digest(library / "b.nef") == raw
    sidecar = metadata(library / "b.xmp")
    assert names(sidecar, SUBJECT) == sorted([flat, leaf])
    assert names(sidecar, LIGHTROOM) == [f"Events|{leaf}"]


@pytest.mark.workflow("CLI-28", case="safety", kind="real")
def test_events_apply_keywords_dry_run_repeat_and_long_names(library: Library) -> None:
    photo = prepare(picture(library / "a.jpg"), *FOREIGN)
    library.seed(Photo("a.jpg"))
    # IPTC allows 64 bytes per keyword. "x" puts the cut inside a two-byte letter.
    name = "x" + "Ó" * 60
    library.event(name, "a.jpg")
    files = tree(library.photos)

    assert "would write 1 keyword(s)" in library.events("--write-keywords", "--dry-run")
    assert tree(library.photos) == files

    library.events("--write-keywords", "--hierarchical-keywords")
    first = metadata(photo)
    library.events("--write-keywords", "--hierarchical-keywords")

    assert metadata(photo) == first
    assert names(first, SUBJECT) == sorted(["family", "archive", f"Event/{name}", name])
    assert names(first, IPTC) == sorted(["family", "Event/x" + "Ó" * 28])


# --- events apply: albums as folders ----------------------------------------


def album_library(library: Library) -> None:
    """Two events of one name on different days. Two members share a file name."""
    for index, name in enumerate(("cam1/IMG_1.jpg", "cam2/IMG_1.jpg", "b.jpg", "c.jpg")):
        picture(library / name, size=(32 + index, 32))
    library.seed(*(Photo(n) for n in ("cam1/IMG_1.jpg", "cam2/IMG_1.jpg", "b.jpg", "c.jpg")))
    library.event("Weekend", "cam1/IMG_1.jpg", "cam2/IMG_1.jpg", "b.jpg", day="2026-06-13")
    library.event("Weekend", "c.jpg", day="2026-06-20")


ALBUMS = {
    "IMG_1.jpg": "cam1/IMG_1.jpg",
    "IMG_1_2.jpg": "cam2/IMG_1.jpg",
    "b.jpg": "b.jpg",
}


@pytest.mark.workflow("CLI-28", case="success", kind="real")
@pytest.mark.workflow("CLI-28", case="safety", kind="real")
@pytest.mark.parametrize("copy", [pytest.param(False, id="links"), pytest.param(True, id="copies")])
def test_albums_are_complete_separate_and_repeatable(library: Library, copy: bool) -> None:
    album_library(library)
    albums = library.root / "albums"
    flags = ["--export-dir", str(albums), *(["--copy"] if copy else [])]
    originals = tree(library.photos)

    preview = library.events(*flags, "--dry-run")
    assert "[dry-run] Would create 2 folder(s)" in preview
    assert not albums.exists()

    library.events(*flags)

    # Newest first, so the later event has the plain name.
    folders = {folder.name: folder for folder in albums.iterdir()}
    assert len(folders) == 2
    plain = folders.pop("Weekend")
    (other,) = folders.values()
    assert other.name in ("Weekend (2026-06-13)", "Weekend (2026-06-20)")
    by_size = {len(list(folder.iterdir())): folder for folder in (plain, other)}
    assert {p.name for p in by_size[1].iterdir()} == {"c.jpg"}
    assert {p.name for p in by_size[3].iterdir()} == set(ALBUMS)
    for name, source in ALBUMS.items():
        entry = by_size[3] / name
        assert entry.is_symlink() is not copy
        assert digest(entry) == digest(library / source)

    first = tree(albums)
    again = library.events(*flags)
    assert tree(albums) == first
    assert "0 photo(s)" in again and "4 skipped" in again
    assert tree(library.photos) == originals


@pytest.mark.workflow("CLI-28", case="safety", kind="real")
def test_an_album_never_replaces_a_file_that_is_already_there(library: Library) -> None:
    picture(library / "a.jpg")
    library.seed(Photo("a.jpg"))
    library.event("Trip", "a.jpg")
    mine = library.root / "albums" / "Trip" / "a.jpg"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"my own file")

    library.events("--export-dir", str(library.root / "albums"), "--copy")

    assert mine.read_bytes() == b"my own file"
    assert digest(mine.with_name("a_2.jpg")) == digest(library / "a.jpg")


# --- the three writers together ----------------------------------------------

FULL = Photo(
    "all.jpg",
    tags=["beach", "castle"],
    summary="A castle by the sea",
    score=7,
    people=["Alice", "Bo"],
    date="2026:06:14 10:11:12",
)
FULL_SUBJECTS = sorted(
    ["beach", "castle", "Óbidos", "person:Alice", "person:Bo", "Alice", "Bo"]
    + ["Event/Trip", "Trip"]
)
FULL_PATHS = sorted(
    ["Tags|beach", "Tags|castle", "Places|Portugal|Leiria|Óbidos", "People|Alice", "People|Bo"]
    + ["Events|Trip"]
)


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
@pytest.mark.workflow("CLI-12", case="success", kind="real")
@pytest.mark.workflow("CLI-28", case="success", kind="real")
@pytest.mark.parametrize("sidecar", TARGETS)
def test_the_three_writers_build_one_tree(library: Library, sidecar: bool) -> None:
    photo = prepare(picture(library / "all.jpg"), *FOREIGN)
    library.locate("all.jpg", "Portugal", "Leiria", "Óbidos")
    library.seed(FULL)
    library.event("Trip", "all.jpg")
    target = photo.with_suffix(".xmp") if sidecar else photo
    tree_flag = "--hierarchical-keywords"

    library.run(write_flag(sidecar), tree_flag, "--write-rating")

    # ``run`` owns the whole list: it replaces the keywords that were there.
    after_run = metadata(target)
    assert names(after_run, SUBJECT) == ["beach", "castle", "Óbidos"]
    assert names(after_run, LIGHTROOM) == [p for p in FULL_PATHS if p[0] in "PT" and "Peo" not in p]
    assert after_run[RATING] == 4
    assert after_run[CAPTION] == "A castle by the sea. Óbidos, Leiria, Portugal. June 2026."
    assert after_run["XMP-dc:Creator"] == ["Jane Roe"]
    if not sidecar:
        assert after_run[IPTC] == ["beach", "castle"]
        assert after_run[XP] == "beach;castle"

    subjects, paths, fields = FULL_SUBJECTS, FULL_PATHS, {SUBJECT, LIGHTROOM, DIGIKAM, IPTC}
    if sidecar:  # ``events apply`` has no sidecar flag for a JPEG
        subjects = [name for name in subjects if "Trip" not in name]
        paths = [path for path in paths if "Trip" not in path]
        fields = {SUBJECT, LIGHTROOM, DIGIKAM}
    for _ in range(2):  # the second round must add nothing
        library.faces(write_flag(sidecar), tree_flag)
        if not sidecar:
            library.events("--write-keywords", tree_flag)
        result = metadata(target)
        assert names(result, SUBJECT) == subjects
        assert names(result, LIGHTROOM) == paths
        assert names(result, DIGIKAM) == [p.replace("|", "/") for p in paths]
        assert result[RATING] == 4
        assert changed(after_run, result) == fields


@pytest.mark.workflow("CLI-12", case="safety", kind="real")
@pytest.mark.workflow("CLI-28", case="safety", kind="real")
def test_people_and_events_can_be_written_in_either_order(library: Library) -> None:
    one, two = picture(library / "one.jpg"), picture(library / "two.jpg")
    flags = ("--write-keywords", "--hierarchical-keywords")
    faces = ("--write-exif", "--hierarchical-keywords")

    library.seed(Photo("one.jpg", people=["Alice"]))
    library.event("Trip", "one.jpg")
    library.faces(*faces)
    library.events(*flags)
    library.seed(Photo("two.jpg", people=["Alice"]))
    library.event("Trip", "two.jpg", day="2026-08-01")
    library.events(*flags)
    library.faces(*faces)

    assert metadata(one) == metadata(two)


# --- run: names, places, ratings and namespaces -------------------------------

PLACES = {
    # country, region, city -> expected path, expected leaf
    "full.jpg": (("Portugal", "Leiria", "Óbidos"), "Places|Portugal|Leiria|Óbidos", "Óbidos"),
    "no-region.jpg": (("España", None, "Madrid"), "Places|España|Madrid", "Madrid"),
    "no-country.jpg": ((None, "Hokkaidō", "札幌市"), "Places|Hokkaidō|札幌市", "札幌市"),
    "country-only.jpg": (("Україна", None, None), "Places|Україна", "Україна"),
    "same-twice.jpg": (("Schweiz", "Zürich", "Zürich"), "Places|Schweiz|Zürich", "Zürich"),
    "one-city-state.jpg": (("Singapore", None, "Singapore"), "Places|Singapore", "Singapore"),
    "pipe.jpg": (("A|B", None, "C/D"), "Places|A B|C/D", "C/D"),
    "nowhere.jpg": ((None, None, None), None, None),
}


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
def test_places_labels_and_equal_leaves(library: Library) -> None:
    rows = []
    for name, (place, path, _leaf) in PLACES.items():
        picture(library / name)
        if path:
            library.locate(name, *place)
        rows.append(Photo(name, ["beach"], None))
    # The tag and the city share one leaf on two paths.
    picture(library / "leaves.jpg")
    library.locate("leaves.jpg", "Portugal", None, "Porto")
    rows.append(Photo("leaves.jpg", ["Porto", "AC/DC", "a|b"], None))
    library.seed(*rows)

    library.run("--write-exif", "--hierarchical-keywords")

    for name, (_place, path, leaf) in PLACES.items():
        fields = metadata(library / name)
        paths = sorted(filter(None, [path, "Tags|beach"]))
        assert names(fields, LIGHTROOM) == paths, name
        assert names(fields, SUBJECT) == sorted(filter(None, ["beach", leaf])), name
        slashes = [p.replace("/", "／").replace("|", "/") for p in paths]
        assert names(fields, DIGIKAM) == sorted(slashes), name
        assert names(fields, IPTC) == ["beach"], name
    fields = metadata(library / "leaves.jpg")
    assert names(fields, LIGHTROOM) == sorted(
        ["Places|Portugal|Porto", "Tags|AC/DC", "Tags|Porto", "Tags|a b"]
    )
    assert names(fields, SUBJECT) == sorted(["Porto", "AC/DC", "a|b", "a b"])
    assert names(fields, DIGIKAM) == sorted(
        ["Places/Portugal/Porto", "Tags/AC／DC", "Tags/Porto", "Tags/a b"]
    )


STARS = {None: 2, 1: 1, 2: 1, 3: 2, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4, 9: 5, 10: 5}


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
def test_every_score_becomes_its_star_and_no_score_keeps_the_old_one(library: Library) -> None:
    rows = []
    for score in STARS:
        prepare(picture(library / f"{score}.jpg"), "-XMP-xmp:Rating=2")
        rows.append(Photo(f"{score}.jpg", score=score))
    library.seed(*rows)

    library.run("--write-exif", "--write-rating")

    assert {s: metadata(library / f"{s}.jpg")[RATING] for s in STARS} == STARS


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_a_format_writes_only_its_own_namespace(library: Library) -> None:
    formats = {
        "xmp": {SUBJECT, LIGHTROOM, DIGIKAM, CAPTION, RATING},
        "iptc": {IPTC, "IPTC:Caption-Abstract"},
        "exif": {XP, "IFD0:ImageDescription", "ExifIFD:UserComment"},
    }
    formats["auto"] = formats["xmp"] | formats["iptc"] | formats["exif"]
    for fmt, expected in formats.items():
        part = Library(library.root / fmt)
        photo = prepare(picture(part / "a.jpg"), *FOREIGN)
        part.locate("a.jpg", "Portugal", None, "Óbidos")
        part.seed(Photo("a.jpg", ["beach"], "A beach", score=10))
        before = metadata(photo)

        part.run(
            *("--write-exif", "--metadata-format", fmt),
            *("--hierarchical-keywords", "--write-rating"),
        )

        assert changed(before, metadata(photo)) == expected, fmt


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_run_dry_run_previews_and_writes_nothing(library: Library) -> None:
    prepare(picture(library / "a.jpg"), *FOREIGN)
    picture(library / "b.webp")
    files = tree(library.photos)
    database = digest_or_none(library)

    with fake_ollama(models=(MODEL,), tag_reply='{"tags": ["sea"], "summary": "Sea"}') as url:
        output = library.cli(
            *("run", "--input-dir", str(library.photos), "--ollama-url", url, "--no-web"),
            *("--write-exif", "--hierarchical-keywords", "--dry-run", "--verbose"),
        )

    assert "[dry-run] Would write to file:" in output
    assert "[dry-run] Would write to sidecar:" in output
    assert "keywords: sea" in output
    assert tree(library.photos) == files
    assert digest_or_none(library) == database


def digest_or_none(library: Library) -> str | None:
    return digest(library.db) if library.db.exists() else None
