"""Fixtures for the org-join proof port tests; helpers live in ``support``.

``keys_source`` is a ``KeysProvider`` passed to ``verify_org_join_proof``
explicitly; nothing is installed in module state.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .support import _KEY_BITS, ISSUER, _generate_keys, make_home


@pytest.fixture(scope="session")
def rsa_keys() -> dict:
    return _generate_keys()


@pytest.fixture
def keys(rsa_keys) -> dict:
    return {
        rsa_keys["kid"][name]: rsa_keys[name].public_key() for name in _KEY_BITS
    }


@pytest.fixture
def home(tmp_path) -> Path:
    return make_home(tmp_path)


@pytest.fixture
def keys_source(keys):
    def lookup(issuer: str):
        if issuer == ISSUER:
            return dict(keys)
        raise RuntimeError("unexpected issuer")

    return lookup
