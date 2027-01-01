"""Real camera RAW files through the CLI (#541). No sample is in the repository.

Point ``PYIMGTAG_RAW_SAMPLES_DIR`` at a folder of camera files (NEF, CR3, ARW
or another type that gets a sidecar; not DNG, which is written in the file) that
you may use. Every file is copied before it is used,
and the folder itself is only read. The model is a stand-in, so nothing here
says what a model sees in a photo. Needs exiftool; rawpy is used when present.

    PYIMGTAG_RAW_SAMPLES_DIR=/path/to/samples python -m pytest \
        tests/local/test_raw_samples.py --override-ini='addopts=' -s
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from pyimgtag import exiftool, raw_converter
from pyimgtag.exif_writer import RAW_SIDECAR_ONLY_EXTENSIONS
from tests.e2e_support import fake_ollama, run_cli

_ENV = "PYIMGTAG_RAW_SAMPLES_DIR"
_REPLY = {"tags": ["lighthouse", "Óbidos"], "summary": "a test reply", "cleanup_class": "keep"}


def _samples() -> list[Path]:
    folder = os.environ.get(_ENV)
    if not folder:
        return []
    return sorted(
        p
        for p in Path(folder).expanduser().rglob("*")
        if p.is_file()
        and p.suffix.lower() in RAW_SIDECAR_ONLY_EXTENSIONS
        and not p.name.startswith(".")
    )


_FILES = _samples()
pytestmark = [
    pytest.mark.skipif(not _FILES, reason=f"set {_ENV} to a folder with camera RAW files"),
    pytest.mark.skipif(not exiftool.is_available(), reason="exiftool is not installed"),
]


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _tags(path: Path, *names: str) -> dict:
    done = exiftool.run(["exiftool", "-json", "-n", *names, str(path)], timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)[0]


def _size_of(jpeg: Path) -> tuple[int, int]:
    with Image.open(jpeg) as image:
        image.load()
        size = image.size
    shutil.rmtree(jpeg.parent)
    return size


def _decoders(raw: Path) -> dict[str, object]:
    """What each of the two ways to get a picture out of the file gives."""
    found: dict[str, object] = {}
    try:
        found["embedded_preview"] = _size_of(raw_converter.extract_raw_thumbnail(raw))
    except RuntimeError as exc:
        found["embedded_preview"] = f"none: {type(exc).__name__}"
    if raw_converter.rawpy_available():
        try:
            found["rawpy"] = _size_of(raw_converter.convert_raw_with_rawpy(raw))
        except Exception as exc:  # noqa: BLE001 — an unknown camera is a result to record
            found["rawpy"] = f"failed: {type(exc).__name__}: {exc}"
    else:
        found["rawpy"] = "not installed"
    return found


@pytest.mark.parametrize("sample", _FILES, ids=lambda p: p.name)
def test_a_camera_file_is_decoded_tagged_and_left_as_it_was(sample: Path, tmp_path: Path) -> None:
    before = _sha256(sample)
    folder, home = tmp_path / "photos", tmp_path / "home"
    folder.mkdir()
    home.mkdir()
    raw = Path(shutil.copy2(sample, folder / sample.name))
    camera = _tags(raw, "-Make", "-Model", "-DateTimeOriginal")
    decoded = _decoders(raw)
    report = {"file": sample.name, "bytes": raw.stat().st_size, "sha256": before}
    print(json.dumps({**report, **camera, **decoded, "SourceFile": sample.name}, default=str))
    assert any(isinstance(size, tuple) for size in decoded.values()), decoded

    results = tmp_path / "results.json"
    received: list[dict] = []

    def tag(database: str, url: str):
        return run_cli(
            "run",
            *("--input-dir", str(folder), "--extensions", raw.suffix.lstrip(".")),
            *("--db", str(tmp_path / database), "--ollama-url", url),
            *("--write-exif", "--no-web", "--output-json", str(results)),
            home=home,
            timeout=600,
        )

    models = ("gemma4:e4b",)
    with fake_ollama(models=models, tag_reply=json.dumps(_REPLY), received=received) as url:
        first = tag("first.db", url)
        assert first.returncode == 0, first.stdout + first.stderr

        # The model got a real picture, not an icon.
        assert len(received) == 1
        sent = base64.b64decode(received[0]["messages"][-1]["images"][0])
        with Image.open(io.BytesIO(sent)) as picture:
            assert max(picture.size) >= 320, picture.size

        # The camera file is as it was, and the only new file is <name>.xmp.
        sidecar = raw.with_suffix(".xmp")
        assert sorted(p.name for p in folder.iterdir()) == sorted([raw.name, sidecar.name])
        assert _sha256(raw) == before
        written = _tags(sidecar, "-XMP:Subject", "-XMP:Description")
        assert written["Subject"] == ["lighthouse", "óbidos"]
        assert "a test reply" in written["Description"]

        row = json.loads(results.read_text("utf-8"))[0]
        if camera.get("DateTimeOriginal"):
            assert str(camera["DateTimeOriginal"])[:4] == str(row["image_date"])[:4]

        # Nothing new to do: no second model call, the sidecar stays.
        bytes_before = sidecar.read_bytes()
        assert tag("first.db", url).returncode == 0
        assert len(received) == 1
        assert sidecar.read_bytes() == bytes_before

        # Another program adds a rating; a new tagging run keeps it.
        rated = exiftool.run(
            ["exiftool", "-overwrite_original", "-XMP:Rating=4", str(sidecar)], timeout=60
        )
        assert rated.returncode == 0, rated.stderr
        assert tag("second.db", url).returncode == 0

    assert len(received) == 2
    again = _tags(sidecar, "-XMP:Rating", "-XMP:Subject")
    assert (again["Rating"], again["Subject"]) == (4, ["lighthouse", "óbidos"])
    assert _sha256(raw) == before
    assert _sha256(sample) == before
