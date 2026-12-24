"""One move per test; the target registry is closed afterwards."""

from __future__ import annotations

import pytest

from .support import make_move


@pytest.fixture
def new_move(tmp_path):
    moves = []

    def build(harness="claude", model="group/work"):
        moves.append(make_move(tmp_path, harness, model))
        return moves[-1]

    yield build
    for move in moves:
        move.registry.close()
