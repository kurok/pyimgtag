"""Shared helpers of the metadata workflow tests: photos, a seeded library, ExifTool reads.

Every picture is synthetic. Every command is the real CLI in a child process.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess  # nosec B404
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from pyimgtag import exiftool
from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import fake_ollama, run_cli

MODEL = "gemma4:e4b"
#: A 64x64 synthetic gradient, encoded with pillow-heif. Pillow cannot write HEIC itself.
HEIC = Path(__file__).resolve().parent.parent / "fixtures" / "tiny.heic"

requires_exiftool = pytest.mark.skipif(
    not shutil.which("exiftool"), reason="requires exiftool on PATH"
)
requires_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="requires ffmpeg and ffprobe on PATH",
)

SUBJECT = "XMP-dc:Subject"
LIGHTROOM = "XMP-lr:HierarchicalSubject"
DIGIKAM = "XMP-digiKam:TagsList"
IPTC = "IPTC:Keywords"
RATING = "XMP-xmp:Rating"
CAPTION = "XMP-dc:Description"

#: Groups and tags that say where data is, or when the file was touched, not what it says.
#: "MacOS" is what Spotlight and the file system say about a file. Only macOS prints it.
_VOLATILE_GROUPS = ("SourceFile", "ExifTool", "System", "MacOS", "Composite")
_VOLATILE_TAGS = ("XMPToolkit", "StripOffsets", "MediaDataOffset", "MediaDataSize")


def exif(*args: str | Path) -> subprocess.CompletedProcess:
    """Run ExifTool and insist that it worked. Its argument file keeps Unicode on Windows."""
    done = exiftool.run(["exiftool", *(str(a) for a in args)], timeout=60)
    assert done.returncode == 0, done.stderr
    return done


def prepare(photo: Path, *assignments: str) -> Path:
    """Give *photo* metadata that pyimgtag did not write."""
    exif("-overwrite_original", "-codedcharacterset=utf8", *assignments, photo)
    return photo


def metadata(path: Path) -> dict[str, Any]:
    """Every stored field as ``Group:Tag`` -> value, with lists sorted.

    ``File:ImageDataHash`` is ExifTool's digest of the compressed picture alone.
    """
    return metadata_of([path])[path.name]


def metadata_of(paths: Sequence[Path]) -> dict[str, dict[str, Any]]:
    """File name -> :func:`metadata`, read in one go."""
    done = exif(
        *("-json", "-G1", "-a", "-struct", "-all", "-ImageDataHash"),
        *paths,
    )
    records = json.loads(done.stdout)
    return {path.name: photo_fields(r) for path, r in zip(paths, records, strict=True)}


def photo_fields(record: dict[str, Any]) -> dict[str, Any]:
    """The fields of one ExifTool *record* that are stored in the photo."""
    return {
        tag: sorted(value) if _is_names(value) else value
        for tag, value in record.items()
        if tag.split(":")[0] not in _VOLATILE_GROUPS
        and tag.split(":")[-1] not in _VOLATILE_TAGS
        and (not tag.startswith("File:") or tag == "File:ImageDataHash")
    }


def _is_names(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def names(fields: dict[str, Any], tag: str) -> list[str]:
    """A list field as a sorted list. ExifTool prints a single entry without the list."""
    value = fields.get(tag, [])
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def changed(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
    """The fields that differ, including added and removed ones."""
    return {tag for tag in before.keys() | after.keys() if before.get(tag) != after.get(tag)}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(root: Path) -> dict[str, str]:
    """Relative path -> SHA-256 of every file below *root*."""
    return {p.relative_to(root).as_posix(): digest(p) for p in root.rglob("*") if p.is_file()}


def picture(path: Path, size: tuple[int, int] = (48, 32)) -> Path:
    """Save a synthetic picture in the format that the suffix names."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".heic":
        shutil.copyfile(HEIC, path)
        return path
    image = Image.merge("RGB", [Image.linear_gradient("L").rotate(90 * n) for n in range(3)])
    image = image.resize(size)
    if path.suffix == ".dng":
        # A baseline TIFF with the DNGVersion and UniqueCameraModel tags.
        image.save(path, "TIFF", tiffinfo={50706: b"\x01\x04\x00\x00", 50708: "Synthetic"})
    else:
        image.save(path)
    return path


@dataclass
class Photo:
    """One row of the seeded library."""

    name: str
    tags: Sequence[str] = ("beach",)
    summary: str | None = "A beach"
    score: int | None = None
    people: Sequence[str] = ()
    date: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Library:
    """A photo folder with a database, and the CLI on top of both."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.photos = root / "photos"
        self.photos.mkdir(parents=True)
        self.db = root / "library.db"

    def __truediv__(self, name: str) -> Path:
        return self.photos / name

    def seed(self, *photos: Photo) -> None:
        """Store finished rows. Call this after the last change to the files."""
        with ProgressDB(self.db) as db:
            people: dict[str, int] = {}
            for photo in photos:
                path = self / photo.name
                db.mark_done(
                    path,
                    ImageResult(
                        file_path=str(path),
                        file_name=path.name,
                        tags=list(photo.tags),
                        scene_summary=photo.summary,
                        image_date=photo.date,
                        **photo.extra,
                    ),
                )
                if photo.score is not None:
                    scores = JudgeScores(score=photo.score, verdict="ok", reason="fine")
                    db.save_judge_result(
                        JudgeResult(str(path), path.name, scores, weighted_score=photo.score)
                    )
                for label in photo.people:
                    if label not in people:
                        people[label] = db.create_person(label, confirmed=True)
                    box = FaceDetection(str(path), 1, 1, 8, 8, 0.9)
                    db.set_person_id(db.insert_face(str(path), box), people[label])

    def locate(self, name: str, country: str | None, region: str | None, city: str | None) -> None:
        """Give a photo GPS coordinates that the geocoder has already looked up.

        ``run`` takes the place from the file, not from the stored row. Call
        this before :meth:`seed`, because it changes the file.
        """
        cache = self.root / ".cache" / "pyimgtag" / "geocode_cache.json"
        known = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
        latitude = 10 + len(known)
        place = {"nearest_country": country, "nearest_region": region, "nearest_city": city}
        known[f"{float(latitude)},20.0"] = {"v": place, "ts": time.time()}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(known), encoding="utf-8")
        prepare(
            self / name,
            *(f"-EXIF:GPSLatitude={latitude}", "-EXIF:GPSLatitudeRef=N"),
            *("-EXIF:GPSLongitude=20", "-EXIF:GPSLongitudeRef=E"),
        )

    def event(self, name: str, *photos: str, day: str = "2026-06-14") -> int:
        """Store one event with the given members and return its id."""
        with ProgressDB(self.db) as db:
            stored = [
                {
                    "members": sorted(db.event_paths(event["id"])),
                    "started_at": event["started_at"],
                    "ended_at": event["ended_at"],
                    "fallback_name": event["name"],
                }
                for event in db.list_events()
            ]
            members = [str(self / photo) for photo in photos]
            new = {
                "members": members,
                "started_at": f"{day}T10:00:00",
                "ended_at": f"{day}T12:00:00",
                "fallback_name": name,
            }
            db.reconcile_events([*stored, new])
            event_id = db.event_for_path(members[0])
            assert event_id is not None
            db.rename_event(event_id, name)
            return event_id

    def cli(self, *args: str, code: int = 0, **options: Any) -> str:
        """Run a command on this library, check the exit code and return all output."""
        done = run_cli(*args, "--db", str(self.db), home=self.root, **options)
        output = done.stdout + done.stderr
        assert done.returncode == code, output
        assert "Traceback" not in output
        return output

    def run(self, *flags: str, code: int = 0, **options: Any) -> str:
        """``run`` on the stored rows. The stand-in server fails if a model is asked."""
        with no_model() as url:
            return self.cli(
                *("run", "--input-dir", str(self.photos), "--resume-from-db", "--no-web"),
                *("--ollama-url", url, *flags),
                code=code,
                **options,
            )

    def faces(self, *flags: str, code: int = 0) -> str:
        return self.cli("faces", "apply", *flags, code=code)

    def events(self, *flags: str, code: int = 0) -> str:
        return self.cli("events", "apply", *flags, code=code)


@contextmanager
def no_model() -> Iterator[str]:
    """A server that lists the default model and refuses to answer a prompt."""
    with fake_ollama(models=(MODEL,), chat_status=500) as url:
        yield url
