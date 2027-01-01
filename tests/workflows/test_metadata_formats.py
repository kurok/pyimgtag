"""Every file format: where the metadata goes, and that nothing else changes.

One ``run`` writes the whole folder, a second one repeats it. The pictures are
synthetic. JPEG, PNG, TIFF, HEIC and WebP files are valid files of that format.
The DNG is a TIFF with DNG tags, not a camera file. The 14 proprietary RAW files
are plain text, so they prove the routing and nothing about real RAW files.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from tests.workflows.metadata_support import (
    CAPTION,
    DIGIKAM,
    IPTC,
    LIGHTROOM,
    RATING,
    SUBJECT,
    Library,
    Photo,
    changed,
    digest,
    metadata,
    metadata_of,
    names,
    picture,
    prepare,
    requires_exiftool,
    requires_ffmpeg,
    tree,
)

pytestmark = requires_exiftool

DIRECT = ("jpg", "jpeg", "png", "tif", "tiff", "heic", "dng")
#: Typed by hand, so that a format cannot leave the list unnoticed.
RAW = (
    *("cr2", "cr3", "nef", "nrw", "arw", "sr2", "srf"),
    *("raf", "orf", "rw2", "pef", "3fr", "fff", "rwl"),
)

#: Dates as real programs store them: several groups, time zones, fractions of a
#: second, and groups that do not agree with each other.
ORIGINAL = (
    *("-EXIF:DateTimeOriginal=2026:06:14 10:11:12", "-EXIF:SubSecTimeOriginal=123"),
    *("-EXIF:OffsetTimeOriginal=+02:00", "-EXIF:CreateDate=2026:06:14 10:11:13"),
    "-EXIF:ModifyDate=2026:07:01 08:00:00",
    "-XMP-exif:DateTimeOriginal=2026:06:14 10:11:12.123+02:00",
    "-XMP-xmp:CreateDate=2026:06:14 10:11:13.55+02:00",
    "-XMP-xmp:ModifyDate=2026:07:02 09:00:00+02:00",
    "-XMP-photoshop:DateCreated=2026:06:14 10:11:12.123+02:00",
    *("-EXIF:Make=Synthetic", "-EXIF:Model=Gradient", "-EXIF:Orientation#=6"),
    *("-EXIF:FNumber=2.8", "-EXIF:ISO=200", "-EXIF:Copyright=CC0"),
    *("-XMP-dc:Creator=Jane Roe", "-XMP-dc:Title=Óbidos", "-XMP-xmp:Label=Green"),
    *("-XMP-dc:Subject=old", "-XMP-dc:Description=old caption", "-XMP-xmp:Rating=1"),
)
ORIGINAL_IPTC = (
    *("-IPTC:DateCreated=2026:06:14", "-IPTC:TimeCreated=10:11:12+02:00"),
    *("-IPTC:DigitalCreationDate=2026:06:13", "-IPTC:City=Porto", "-IPTC:Keywords=old"),
)

XMP_FIELDS = {SUBJECT, LIGHTROOM, DIGIKAM, CAPTION, RATING}
EXIF_FIELDS = {"IFD0:XPKeywords", "IFD0:ImageDescription", "ExifIFD:UserComment"}
IPTC_FIELDS = {IPTC, "IPTC:Caption-Abstract"}

TEXT = "A beach"


@dataclass
class Written:
    """The library before and after the two runs."""

    library: Library
    before: dict[str, dict[str, Any]]
    pixels: dict[str, bytes]
    sources: dict[str, str]
    first: dict[str, dict[str, Any]]
    second: dict[str, dict[str, Any]]
    output: str


def pixels(path: Path) -> bytes:
    with Image.open(path) as image:
        return repr((image.mode, image.size)).encode() + image.tobytes()


def heic_pixels(path: Path) -> bytes | None:
    """The decoded picture, or ``None`` when this FFmpeg cannot read the file."""
    done = subprocess.run(  # nosec B603
        [str(shutil.which("ffmpeg")), "-v", "error", "-i", str(path), "-f", "rawvideo", "-"],
        capture_output=True,
        timeout=60,
        check=False,
    )
    return done.stdout if done.returncode == 0 and done.stdout else None


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> Written:
    library = Library(tmp_path_factory.mktemp("formats") / "library")
    for suffix in DIRECT:
        photo = picture(library / f"{suffix}.{suffix}")
        # ExifTool does not store IPTC in HEIC files.
        prepare(photo, *ORIGINAL, *(ORIGINAL_IPTC if suffix != "heic" else ()))
    prepare(picture(library / "webp.webp"), *ORIGINAL)
    for suffix in RAW:
        (library / f"{suffix}.{suffix}").write_bytes(f"synthetic, not a real {suffix}".encode())
    photos = sorted(library.photos.iterdir())
    rows = [Photo(p.name, ["beach", "Praça"], TEXT, score=8) for p in photos]
    readable = [p for p in photos if p.suffix[1:] not in RAW]

    before = metadata_of(readable)
    decoded = {p.name: pixels(p) for p in readable if p.suffix != ".heic"}
    sources = tree(library.photos)
    flags = (
        *("--write-exif", "--hierarchical-keywords", "--write-rating"),
        *("--extensions", ",".join((*DIRECT, "webp", *RAW))),
    )
    library.seed(*rows)
    output = library.run(*flags)
    results = [*readable, *(library / f"{suffix}.xmp" for suffix in ("webp", *RAW))]
    first = metadata_of(results)
    library.seed(*rows)  # the files changed, so their rows would be stale
    library.run(*flags)
    return Written(library, before, decoded, sources, first, metadata_of(results), output)


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
def test_each_format_gets_the_same_names_in_the_file_or_a_sidecar(written: Written) -> None:
    targets = {s: f"{s}.{s}" for s in DIRECT} | {s: f"{s}.xmp" for s in ("webp", *RAW)}
    for suffix, name in targets.items():
        fields = written.first[name]
        assert names(fields, SUBJECT) == ["Praça", "beach"], suffix
        assert names(fields, LIGHTROOM) == ["Tags|Praça", "Tags|beach"], suffix
        assert names(fields, DIGIKAM) == ["Tags/Praça", "Tags/beach"], suffix
        assert fields[RATING] == 4, suffix
        assert str(fields[CAPTION]).startswith("A beach."), suffix
    for suffix in DIRECT:
        fields = written.first[f"{suffix}.{suffix}"]
        assert fields[CAPTION] == "A beach. June 2026.", suffix
        assert fields["IFD0:XPKeywords"] == "beach;Praça", suffix
        assert names(fields, IPTC) == (["Praça", "beach"] if suffix != "heic" else []), suffix
    assert f"Metadata written:  {len(DIRECT)}" in written.output
    assert f"Sidecars written:  {len(RAW) + 1}" in written.output
    assert "Write failures:    0" in written.output


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_nothing_else_changes_in_any_format(written: Written) -> None:
    for suffix in DIRECT:
        name = f"{suffix}.{suffix}"
        expected = XMP_FIELDS | EXIF_FIELDS | (IPTC_FIELDS if suffix != "heic" else set())
        assert changed(written.before[name], written.first[name]) == expected, suffix
        # The digest of the picture data is one of the fields that did not change.
        assert "File:ImageDataHash" in written.before[name], suffix
        assert not (written.library / f"{suffix}.xmp").exists(), suffix
    for name, before in written.pixels.items():
        assert pixels(written.library / name) == before, name

    for suffix in ("webp", *RAW):
        name = f"{suffix}.{suffix}"
        assert digest(written.library / name) == written.sources[name], suffix
        assert f"[.{suffix}] not supported for direct write" in written.output
    # The WebP had XMP of its own. The sidecar repeats all that was not replaced.
    own = {tag for tag in written.before["webp.webp"] if tag.startswith("XMP-")}
    webp, sidecar = written.before["webp.webp"], written.first["webp.xmp"]
    assert {tag for tag in own if sidecar.get(tag) != webp[tag]} == {SUBJECT, CAPTION, RATING}

    assert written.second == written.first  # the repeated run


@requires_ffmpeg  # Pillow cannot decode HEIC
def test_the_heic_picture_does_not_change(written: Written, tmp_path: Path) -> None:
    untouched = heic_pixels(picture(tmp_path / "a.heic"))
    if untouched is None:
        pytest.skip("this FFmpeg cannot decode the untouched HEIC fixture")
    assert heic_pixels(written.library / "heic.heic") == untouched


@pytest.mark.workflow("CLI-12", case="success", kind="real")
@pytest.mark.workflow("CLI-28", case="success", kind="real")
def test_people_and_events_join_the_sidecar_of_a_raw_file(library: Library) -> None:
    sources = {}
    for suffix in ("webp", "nef", "cr3"):
        name = f"{suffix}.{suffix}"
        if suffix == "webp":
            prepare(picture(library / name), *ORIGINAL)
        else:
            (library / name).write_bytes(b"synthetic")
        sources[name] = digest(library / name)
    library.seed(*(Photo(name, people=["Alice"], score=8) for name in sources))
    library.event("Trip", *sources)

    library.run(
        *("--write-exif", "--hierarchical-keywords", "--write-rating"),
        *("--extensions", "webp,nef,cr3"),
    )
    for _ in range(2):
        library.faces("--write-exif", "--hierarchical-keywords")
        library.events("--write-keywords", "--hierarchical-keywords")

        for name, source in sources.items():
            assert digest(library / name) == source
            fields = metadata((library / name).with_suffix(".xmp"))
            assert names(fields, SUBJECT) == sorted(
                ["beach", "person:Alice", "Alice", "Event/Trip", "Trip"]
            )
            assert names(fields, LIGHTROOM) == ["Events|Trip", "People|Alice", "Tags|beach"]
            assert fields[RATING] == 4


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_damaged_files_are_reported_and_left_alone(library: Library) -> None:
    whole = picture(library / "good.jpg")
    (library / "cut.jpg").write_bytes(whole.read_bytes()[:300])
    (library / "text.png").write_bytes(b"not a picture")
    (library / "empty.jpg").write_bytes(b"")
    # A PNG that somebody renamed. ExifTool refuses to write it as a JPEG.
    shutil.copyfile(picture(library.root / "real.png"), library / "renamed.jpg")
    bad = ("cut.jpg", "text.png", "renamed.jpg")
    library.seed(*(Photo(name) for name in ("good.jpg", "empty.jpg", *bad)))
    files = tree(library.photos)

    output = library.run("--write-exif")

    assert "Metadata written:  1" in output
    assert f"Write failures:    {len(bad)}" in output
    assert output.count("EXIF write failed") == len(bad)
    after = tree(library.photos)
    assert {name for name in files if after[name] != files[name]} == {"good.jpg"}
    assert after.keys() == files.keys()  # no temporary file and no sidecar is left

    (library / "good.jpg").unlink()
    library.run("--write-exif", code=4)  # nothing could be written
