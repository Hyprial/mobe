# Decisions:
# - Load packaging/clients/offline_seed/wheels.py via sys.path insertion so
#   tests exercise the same bare sibling import convention used by the
#   bundled offline-seed scripts.
"""Pytest fixtures for offline_wheels tests."""

from __future__ import annotations

import importlib
import sys
from typing import Any

import pytest

from ._helpers import OFFLINE_SEED_DIR


@pytest.fixture()
def wheels_mod() -> Any:
    """Import packaging/clients/offline_seed/wheels.py via bare sibling import."""

    seed_dir = str(OFFLINE_SEED_DIR)
    if seed_dir not in sys.path:
        sys.path.insert(0, seed_dir)
    sys.modules.pop("wheels", None)
    return importlib.import_module("wheels")
