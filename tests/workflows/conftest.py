"""Fixtures shared by the workflow tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.workflows.metadata_support import Library


@pytest.fixture
def library(tmp_path: Path) -> Library:
    """An empty photo folder with its own database and HOME."""
    return Library(tmp_path / "library")
