"""Use an isolated, short home so the hc holder path fits under CI worker roots."""

from pathlib import Path

import pytest

from mobe.kernel import harden_private_path


@pytest.fixture
def tmp_path(tmp_path_factory) -> Path:
    home = tmp_path_factory.mktemp("hc")
    harden_private_path(home.resolve(), mode=0o700)
    return home
