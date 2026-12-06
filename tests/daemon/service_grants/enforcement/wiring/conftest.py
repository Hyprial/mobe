"""The exposing daemon serves the OIDC account pinned in the harness home."""

import pytest


@pytest.fixture(autouse=True)
def use_grantor_home_identity(monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
