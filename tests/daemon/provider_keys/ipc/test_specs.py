"""The user family and its write-only credential parameters."""
from __future__ import annotations


import pytest

from mobe.core.edge.adapters.provider.provider_key_management import api
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, MIGRATED_FAMILIES

def _spec(name):
    binding = METHOD_REGISTRY.get(name)
    assert binding is not None, name
    return binding.spec


def test_user_family_is_migrated():
    assert "user" in MIGRATED_FAMILIES
    assert "agent" not in MIGRATED_FAMILIES


@pytest.mark.parametrize(("name", "field"), [
    (api.USER_PROVIDER_LOGIN, "secret"), ("user.provider.login.callback", "callbackUrl"),
])
def test_secret_fields_are_write_only_single_line(name, field):
    schema = _spec(name).params_schema["properties"][field]
    assert schema["type"] == "string"
    assert schema["writeOnly"] is True
    assert schema["minLength"] == 1
    assert schema["maxLength"] == 16384
    assert dict(schema["not"]) == {"type": "string", "pattern": "[\\r\\n]"}
