"""Fixtures building the miniature repository from notice_fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.tooling.legal.notice_fixtures import make_repo, notices


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    notices.build_trees(root, make_repo(root))
    return root


@pytest.fixture()
def legal_root(repo: Path) -> Path:
    return repo / "packaging/legal"
