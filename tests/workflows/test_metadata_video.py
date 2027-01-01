"""Clips and Live Photos: the metadata goes to a sidecar, the clip stays as it is.

FFmpeg makes real H.264 clips and ffprobe reads them. The model is a stand-in.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from tests.e2e_support import fake_ollama
from tests.workflows.metadata_support import (
    CAPTION,
    DIGIKAM,
    LIGHTROOM,
    MODEL,
    SUBJECT,
    Library,
    Photo,
    digest,
    metadata,
    names,
    picture,
    requires_exiftool,
    requires_ffmpeg,
    tree,
)

pytestmark = [requires_exiftool, requires_ffmpeg]

REPLY = json.dumps({"tags": ["surf", "praça"], "summary": "Waves"})


def clip(path: Path) -> Path:
    """Encode one second of a test pattern with a capture time in its header."""
    subprocess.run(  # nosec B603
        [
            *(str(shutil.which("ffmpeg")), "-v", "error", "-y"),
            *("-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1"),
            *("-c:v", "libx264", "-pix_fmt", "yuv420p"),
            *("-metadata", "creation_time=2026-06-14T10:11:12Z", str(path)),
        ],
        check=True,
        timeout=60,
    )
    return path


def tag(library: Library, *flags: str, **options: object) -> str:
    """``run`` with a model that answers. Stills use their stored rows."""
    with fake_ollama(models=(MODEL,), tag_reply=REPLY) as url:
        return library.cli(
            *("run", "--input-dir", str(library.photos), "--ollama-url", url, "--no-web"),
            *("--resume-from-db", "--write-exif", "--hierarchical-keywords", *flags),
            **options,  # type: ignore[arg-type]
        )


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
def test_clips_get_sidecars_and_keep_every_byte(library: Library) -> None:
    clips = [clip(library / f"{suffix}.{suffix}") for suffix in ("mp4", "mov", "m4v")]
    (library / "broken.mp4").write_bytes(b"not a clip")
    (library / "empty.mov").write_bytes(b"")
    sources = tree(library.photos)

    output = tag(library, "--include-video")

    assert "Sidecars written:  3" in output
    for path in clips:
        fields = metadata(path.with_suffix(".xmp"))
        assert names(fields, SUBJECT) == ["praça", "surf"]
        assert names(fields, LIGHTROOM) == ["Tags|praça", "Tags|surf"]
        assert names(fields, DIGIKAM) == ["Tags/praça", "Tags/surf"]
        assert fields[CAPTION] == "Waves. June 2026."
    after = tree(library.photos)
    assert {name: after[name] for name in sources} == sources
    # A clip that cannot be read, or is empty, gets no sidecar that looks finished.
    assert after.keys() - sources.keys() == {"mp4.xmp", "mov.xmp", "m4v.xmp"}


@pytest.mark.workflow("CLI-02", case="success", kind="simulated")
@pytest.mark.parametrize("still", ["jpg", "heic"])
def test_a_live_photo_is_written_once_to_its_still(library: Library, still: str) -> None:
    photo = picture(library / f"IMG_1.{still}")
    motion = clip(library / "IMG_1.MOV")
    alone = clip(library / "IMG_2.MOV")
    library.seed(Photo(photo.name))
    before = digest(motion)

    output = tag(library, "--include-video")

    assert "1 video(s) in scope" in output
    assert names(metadata(photo), SUBJECT) == ["beach"]
    assert digest(motion) == before
    # IMG_1.xmp would belong to both halves, so neither of them gets one.
    assert not (library / "IMG_1.xmp").exists()
    assert names(metadata(alone.with_suffix(".xmp")), SUBJECT) == ["praça", "surf"]


@pytest.mark.workflow("CLI-02", case="safety", kind="simulated")
@pytest.mark.skipif(os.name == "nt", reason="needs a shell script on PATH")
def test_without_ffmpeg_clips_are_left_out_and_photos_still_work(
    library: Library, tmp_path: Path
) -> None:
    photo = picture(library / "a.jpg")
    movie = clip(library / "b.mp4")
    library.seed(Photo("a.jpg"))
    before = digest(movie)
    # A PATH with ExifTool alone. The wrapper gives it the real PATH for its perl.
    tools = tmp_path / "tools"
    tools.mkdir()
    wrapper = tools / "exiftool"
    wrapper.write_text(
        f"#!/bin/sh\nPATH='{os.environ['PATH']}' exec '{shutil.which('exiftool')}' \"$@\"\n"
    )
    wrapper.chmod(0o755)

    output = tag(library, "--include-video", env={"PATH": str(tools)})

    assert "--include-video needs ffmpeg and ffprobe on PATH" in output
    assert names(metadata(photo), SUBJECT) == ["beach"]
    assert digest(movie) == before
    assert not movie.with_suffix(".xmp").exists()
