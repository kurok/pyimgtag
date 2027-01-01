"""MCP-10 with the real CLIP model. Local only: the default run ignores it.

Needs the [search] and [mcp] extras and the model files in the folder named by
``PYIMGTAG_SEARCH_MODEL_DIR`` (a copy of the search model cache)::

    PYIMGTAG_SEARCH_MODEL_DIR=DIR pytest tests/local/test_mcp_search_models.py \\
        --override-ini='addopts='
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("mcp")
pytest.importorskip("onnxruntime")
pytest.importorskip("tokenizers")

from PIL import Image  # noqa: E402

from tests.e2e_support import run_cli  # noqa: E402
from tests.workflows.mcp_support import NO_TABS, ask  # noqa: E402


@pytest.mark.workflow("MCP-10", case="success", kind="real")
def test_search_photos_finds_the_matching_picture_like_the_cli(tmp_path: Path) -> None:
    models = os.environ.get("PYIMGTAG_SEARCH_MODEL_DIR")
    if not models:
        pytest.skip("set PYIMGTAG_SEARCH_MODEL_DIR to a folder with the CLIP model files")
    photos = tmp_path / "photos"
    photos.mkdir()
    for colour in ("red", "green", "blue"):
        Image.new("RGB", (320, 320), colour).save(photos / f"{colour}.jpg")
    db = tmp_path / "library.db"
    indexed = run_cli(
        "index",
        "--input-dir",
        str(photos),
        "--db",
        str(db),
        "--model-dir",
        models,
        home=tmp_path,
        env=NO_TABS,
    )
    assert indexed.returncode == 0, indexed.stderr

    for colour in ("red", "green", "blue"):
        query = f"a plain {colour} picture"
        got, top = ask(
            db,
            tmp_path,
            ("search_photos", {"query": query}),
            ("search_photos", {"query": query, "limit": 1}),
            flags=["--model-dir", models],
        )
        done = run_cli(
            "search",
            query,
            "--db",
            str(db),
            "--model-dir",
            models,
            "--format",
            "json",
            home=tmp_path,
            env=NO_TABS,
        )
        assert done.returncode == 0, done.stderr
        expected = json.loads(done.stdout)
        assert Path(got["results"][0]["file_path"]).stem == colour
        assert [r["file_path"] for r in got["results"]] == [r["file_path"] for r in expected]
        assert [r["score"] for r in got["results"]] == pytest.approx(
            [r["score"] for r in expected], abs=1e-4
        )
        assert top["results"] == got["results"][:1]
        # An indexed photo is a photo of the library, tagged or not.
        known = ask(db, tmp_path, ("get_photo", {"path": top["results"][0]["file_path"]}))[0]
        assert known.get("file_name") == f"{colour}.jpg", known
