"""Public synthetic materials for the sealed-envelope primitive; never operator keys.

Decision (service grant sealed envelope, 2026-11-26): randomness is injected
only here, by replacing secrets.token_bytes for one test, so byte-for-byte
comparisons do not change how production code draws entropy.
"""
import base64
import importlib

import pytest


@pytest.fixture
def sealed():
    return importlib.import_module("mobe.kernel.impl.sealed_envelope")


@pytest.fixture
def sealed_core():
    return importlib.import_module("mobe.kernel.impl.sealed_envelope.core")


@pytest.fixture
def service_grant_mod():
    return importlib.import_module("mobe.kernel.impl.sealed_envelope.service_grant")


@pytest.fixture
def entropy(monkeypatch):
    def install(values):
        queue = iter(base64.b64decode(value) if isinstance(value, str) else value for value in values)

        def fixed(size):
            value = next(queue)
            assert len(value) == size
            return value
        monkeypatch.setattr("secrets.token_bytes", fixed)
    return install
