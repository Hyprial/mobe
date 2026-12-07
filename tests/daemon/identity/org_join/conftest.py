"""Fixtures for the org-join proof port tests; helpers live in ``support``.

``installed_keys`` assumes the restore entry point is named
``restore_keys_source`` in ``mobe.core.app.identity.org_join``.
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
def installed_keys(keys):
    from mobe.core.app.identity.org_join import install_keys_source, restore_keys_source

    def provider(issuer: str):
        if issuer == ISSUER:
            return dict(keys)
        raise RuntimeError("unexpected issuer")

    install_keys_source(provider)
    try:
        yield provider
    finally:
        restore_keys_source()
