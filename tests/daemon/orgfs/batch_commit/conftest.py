"""Fixtures of the batched-commit tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from .support import open_runtime


@pytest.fixture
def runtime():
    opened = []

    def make(path: Path, node: str = "node-batch", author: str = "user:batch"):
        made = open_runtime(path, node, author)
        opened.append(made)
        return made

    yield make
    for made in reversed(opened):
        made.close()
