"""Saved connections survive key rotation and refuse unsupported or damaged records."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from mobe.identity import SecretResolver, SecretResolutionError, update_user_provider_field_if_digest
from tests.support.identity.saved_models import seed_model_connection

CONNECTION = {"version": 1, "endpoint": "https://model.example/v1",
              "protocol": "openai-completions", "profile": "openai-chat-completions/v1"}


@pytest.fixture
def resolver(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    return SecretResolver(home, SimpleNamespace())


def save(resolver, value="synthetic-key"):
    return seed_model_connection(resolver.mobe_home, "custom", field_name="key",
                                 connection=CONNECTION, value=value)


def rotate(resolver):
    digest = hashlib.sha256(b"synthetic-key").hexdigest()
    outcome, _ = update_user_provider_field_if_digest(
        resolver.mobe_home, "custom", "key", digest, value="synthetic-rotated"
    )
    return outcome


def test_rotation_and_reopen_preserve_connection_and_schema(resolver):
    path = save(resolver)
    route = resolver.model_service_metadata("custom")["connections"]["key"]
    assert route["configRevision"] == 1
    assert route["connectionRef"]
    assert "vendorId" not in route
    assert rotate(resolver) == "updated"
    reopened = SecretResolver(resolver.mobe_home, SimpleNamespace())
    assert reopened.model_service_metadata("custom")["connections"]["key"] == route
    assert json.loads(path.read_bytes())["$schema"] == "mobe-model-secret/v2"
    assert "synthetic" not in json.dumps(route)


@pytest.mark.parametrize("change", [{"version": 2}, {"profile": "unknown"},
    {"protocol": "anthropic-messages"}, {"endpoint": "https://user:secret@example.com"},
    {"endpoint": 'https://example.test/a"b'}, {"endpoint": "https://example.test/<x>"},
    {"endpoint": "https://example.test/\u00a0x"}, {"model": "hy4-flash"}])
def test_unsupported_or_secret_bearing_configuration_is_refused(resolver, change):
    path = save(resolver)
    document = json.loads(path.read_bytes())
    document["routes"]["key"].update(change)
    path.write_text(json.dumps(document))
    before = path.read_bytes()
    with pytest.raises(SecretResolutionError):
        resolver.model_service_metadata("custom")
    assert path.read_bytes() == before


def test_failed_atomic_rotation_preserves_previous_connection(resolver, monkeypatch):
    from mobe.core.domain.cells.kinds.agent.runtime import secrets

    path = save(resolver)
    before = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("synthetic-write-failure")

    monkeypatch.setattr(secrets, "write_private_file_atomic", fail)
    with pytest.raises(SecretResolutionError):
        rotate(resolver)
    assert path.read_bytes() == before


def test_v2_connection_cannot_use_legacy_deepseek_launch(resolver):
    from mobe.core.runtime.agent.model_routes import route_environment
    from mobe.kernel import HarnessLaunchSpec
    from mobe.core.domain.cells.kinds.agent.runtime import model_records

    path = save(resolver)
    route = model_records.read(path).routes["key"]
    selected = SimpleNamespace(route=route, grant=SimpleNamespace(
        environment_names=("DEEPSEEK_API_KEY",), entry_id="custom"))
    with pytest.raises(SecretResolutionError):
        route_environment(HarnessLaunchSpec(harness="pi", name="worker", headless=True, model_provider="deepseek", model="deepseek-flash"),
                          (selected,))


@pytest.mark.parametrize("schema", [[], {}, None, 2, "mobe-model-secret/v3"])
def test_invalid_schema_is_refused_without_replacing_record(resolver, schema):
    path = save(resolver)
    document = json.loads(path.read_bytes())
    document["$schema"] = schema
    path.write_text(json.dumps(document))
    before = path.read_bytes()
    with pytest.raises(SecretResolutionError):
        resolver.model_service_metadata("custom")
    with pytest.raises(SecretResolutionError):
        rotate(resolver)
    assert path.read_bytes() == before
