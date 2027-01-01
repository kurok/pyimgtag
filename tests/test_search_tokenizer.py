"""A query longer than CLIP's context keeps its end token when it is cut.

CLIP reads the text embedding at that token, so a plain cut would lose it. The
cut matters most with tokenizers 1.0, whose compiled tokenizer is used here
without truncation of its own.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from pyimgtag.search.embedder import ClipOnnxEmbedder


def test_a_long_query_is_cut_to_77_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Tokenizer:  # no truncation of its own
        @classmethod
        def from_file(cls, path: str) -> Tokenizer:
            return cls()

        def encode(self, text: str) -> SimpleNamespace:
            return SimpleNamespace(ids=[49406, *range(1, 201), 49407])

    tokenizers = ModuleType("tokenizers")
    tokenizers.Tokenizer = Tokenizer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tokenizers", tokenizers)
    seen: list[list[int]] = []

    def run(outputs: list[str], feeds: dict) -> list[np.ndarray]:
        seen.append(feeds["input_ids"][0].tolist())
        return [np.ones((1, 512), dtype=np.float32)]

    embedder = ClipOnnxEmbedder(tmp_path / "v", tmp_path / "t", tmp_path / "tok")
    monkeypatch.setattr(embedder, "_session", lambda path: SimpleNamespace(run=run))

    embedder.embed_text("a very long description")

    assert seen == [[49406, *range(1, 76), 49407]]
