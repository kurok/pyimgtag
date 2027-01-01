"""MCP-10: what ``search_photos`` answers when it cannot search.

A real search needs the [search] extra and 153 MB of CLIP files, which the
default run does not have: tests/local/test_mcp_search_models.py covers it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("mcp")
np = pytest.importorskip("numpy")

from pyimgtag.progress_db import ProgressDB  # noqa: E402
from tests.workflows.mcp_support import ask, seed, snapshot  # noqa: E402


@pytest.mark.workflow("MCP-10", case="safety", kind="real")
def test_search_without_an_index_or_without_the_model(tmp_path: Path) -> None:
    library = seed(tmp_path)
    call = ("search_photos", {"query": "a castle"})

    no_index = ask(library["db"], tmp_path, call)[0]
    assert no_index["error"] == "no semantic index"
    assert "pyimgtag index" in no_index["hint"]

    with ProgressDB(library["db"]) as db:
        db.upsert_embedding(
            Path(library["paths"]["castle"]),
            "clip-vit-base-patch32-quantized",
            np.ones(512, dtype=np.float32) / np.sqrt(512),
        )
    before = snapshot(library["db"])
    models = tmp_path / "no-models"
    models.mkdir()
    no_model, empty = ask(
        library["db"],
        tmp_path,
        call,
        ("search_photos", {"query": "   "}),
        flags=["--model-dir", str(models)],
    )
    installed = all(importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers"))
    expected = "search models missing" if installed else "semantic search is not installed"
    assert no_model["error"] == expected, no_model
    assert "results" not in no_model
    assert empty["error"] == "empty query"
    # Nothing was downloaded and nothing was written.
    assert list(models.iterdir()) == []
    assert snapshot(library["db"]) == before
