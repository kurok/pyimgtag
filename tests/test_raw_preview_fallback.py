"""A RAW file without an embedded JPEG is decoded with rawpy where pictures are shown.

``run`` already did that. ``index`` and the web thumbnails did not: the
extraction raises when there is no preview, so the fallback was never reached.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from pyimgtag import raw_converter


def _no_preview(path: object, output_dir: object = None) -> Path:
    raise RuntimeError(f"No embedded JPEG found in {path}")


@pytest.fixture
def raw_without_preview(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A .nef that has no preview and that the stand-in for rawpy can decode."""

    def _decode(path: object, output_dir: object = None) -> Path:
        folder = tmp_path / "decoded"
        folder.mkdir(exist_ok=True)
        Image.new("RGB", (64, 48), (200, 10, 10)).save(folder / "decoded.jpg")
        return folder / "decoded.jpg"

    monkeypatch.setattr(raw_converter, "extract_raw_thumbnail", _no_preview)
    monkeypatch.setattr(raw_converter, "convert_raw_with_rawpy", _decode)
    monkeypatch.setattr(raw_converter, "rawpy_available", lambda: True)
    source = tmp_path / "photo.nef"
    source.write_bytes(b"not a picture that Pillow can open")
    return source


def test_the_web_thumbnail_is_decoded_with_rawpy(
    raw_without_preview: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pytest.importorskip("fastapi")
    from pyimgtag.webapp import routes_review

    monkeypatch.setattr(routes_review, "_THUMB_DIR", tmp_path / "thumbs")
    data = routes_review._make_thumbnail(str(raw_without_preview), 32)
    assert data is not None and data.startswith(b"\xff\xd8")


def test_index_embeds_the_picture_decoded_by_rawpy(raw_without_preview: Path) -> None:
    np = pytest.importorskip("numpy")
    from pyimgtag.search.embedder import ClipOnnxEmbedder

    class _Vision:
        def run(self, outputs: list[str], feed: dict[str, object]) -> list[object]:
            return [np.ones((1, 512), dtype=np.float32)]

    unused = raw_without_preview.parent / "unused"
    embedder = ClipOnnxEmbedder(unused, unused, unused)
    embedder._vision = _Vision()
    assert embedder.embed_image(raw_without_preview).shape == (512,)


def test_without_rawpy_the_missing_preview_stays_the_reason(
    raw_without_preview: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(raw_converter, "rawpy_available", lambda: False)
    with pytest.raises(RuntimeError, match="No embedded JPEG"):
        raw_converter.raw_to_jpeg(raw_without_preview)


def test_without_exiftool_and_rawpy_both_are_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(raw_converter.shutil, "which", lambda name: None)
    monkeypatch.setattr(raw_converter, "rawpy_available", lambda: False)
    source = tmp_path / "photo.nef"
    source.write_bytes(b"raw")
    with pytest.raises(RuntimeError, match=r"exiftool is not available.*pyimgtag\[raw\]"):
        raw_converter.raw_to_jpeg(source)
