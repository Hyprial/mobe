"""Saved model routes and connections stay visible, granted and preserved by the surviving methods."""

import hashlib
import json

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import (
    SecretResolutionError, SecretResolver, SecretSource, update_user_provider_field_if_digest,
)
from mobe.kernel import write_private_file_atomic
from tests.daemon.ipc.contracts.agent.test_read_specs import app as app
from tests.support.identity.saved_models import seed_model_connection, seed_model_service
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted

VALUE = "synthetic-routing-key-never-returned"
ENDPOINT = "https://model.example/v1"
CONNECTION = {"version": 1, "endpoint": ENDPOINT, "protocol": "openai-completions",
              "profile": "openai-chat-completions/v1"}


def invoke(app, method, params, origin="ipc"):
    return METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin=origin)


def route(app):
    seed_model_service(app.mobe_home, "gateway", field_name="key", value=VALUE, endpoint=ENDPOINT)


def test_catalog_and_grant_use_one_saved_record(app):
    route(app)
    saved = {"endpoint": ENDPOINT, "protocol": "openai-completions", "vendorId": "deepseek"}
    listed = invoke(app, "agent.secret.provider-list", {})
    assert listed == {"ok": True, "entries": [{"entryId": "gateway", "fieldNames": ["key"], "routes": {"key": saved}}]}
    app._agent_registry.create("worker")
    params = {"actor": "worker", "grantId": "model", "source": "user-provider",
              "entryId": "gateway", "fieldName": "key", "environmentNames": ["DEEPSEEK_API_KEY"],
              "revision": 1, "routeRequired": False}
    invoke(app, "agent.secret.grant", params)
    resolver = SecretResolver(app.mobe_home, app._agent_registry)
    assert resolver.resolve("worker", "model").grant.route_required is True
    assert resolver.resolve("worker", "model").route.endpoint == ENDPOINT
    assert VALUE not in json.dumps(listed)


@pytest.mark.parametrize("configured", [True, False])
def test_internal_grant_derives_saved_route_and_resolves(app, configured):
    if configured:
        route(app)
    else:
        SecretResolver(app.mobe_home, app._agent_registry).create_user_provider("gateway", {"key": VALUE})
    app._agent_registry.create("worker")
    grant = app.agents.grant_secret(
        "worker", grant_id="model", source=SecretSource.USER_PROVIDER,
        entry_id="gateway", field_name="key",
        environment_names=("DEEPSEEK_API_KEY",), revision=1,
    )
    stored = app._agent_registry.secret_grant("worker", "model")
    assert grant.route_required is configured
    assert stored.route_required is configured
    resolved = SecretResolver(app.mobe_home, app._agent_registry).resolve("worker", "model")
    assert resolved.value == VALUE
    if configured:
        assert resolved.route.endpoint == ENDPOINT
    else:
        assert resolved.route is None


def test_catalog_opt_in_does_not_project_generic_connections_as_legacy_keys(app):
    path = seed_model_connection(app.mobe_home, "custom", field_name="key", value=VALUE, connection=CONNECTION)
    reference = json.loads(path.read_text())["routes"]["key"]["connectionRef"]
    method = "agent.secret.provider-list"
    assert invoke(app, method, {}) == {"ok": True, "entries": []}
    result = invoke(app, method, {"connectionVersion": 1})
    row = result["entries"][0]
    assert row["connections"]["key"]["connectionRef"] == reference
    assert "routes" not in row
    assert VALUE not in str(result)


def test_mixed_catalog_preserves_legacy_fields_without_exposing_generic_key(app):
    path = seed_model_connection(app.mobe_home, "custom", field_name="key", value=VALUE, connection=CONNECTION)
    reference = json.loads(path.read_text())["routes"]["key"]["connectionRef"]
    seed_model_service(app.mobe_home, "legacy", field_name="key", value="synthetic",
                       endpoint="https://legacy.example/v1")
    document = json.loads(path.read_text())
    document["values"]["plain"] = "synthetic-other"
    write_private_file_atomic(path, json.dumps(document).encode())
    rows = {row["entryId"]: row for row in invoke(app, "agent.secret.provider-list", {})["entries"]}
    assert rows["legacy"]["routes"]["key"]["vendorId"] == "deepseek"
    assert rows["custom"]["fieldNames"] == ["plain"]
    assert "key" not in rows["custom"].get("routes", {})
    modern = {row["entryId"]: row for row in invoke(app, "agent.secret.provider-list", {"connectionVersion": 1})["entries"]}
    assert modern["custom"]["connections"]["key"]["connectionRef"] == reference


@pytest.mark.parametrize("bad_key", ["tab\tkey", "非ASCII", "has space"])
def test_field_rotation_preserves_saved_connection_and_rejects_bad_key(app, bad_key):
    seed_model_connection(app.mobe_home, "custom", field_name="key", value="synthetic", connection=CONNECTION)
    resolver = SecretResolver(app.mobe_home, app._agent_registry)
    before = resolver.model_service_metadata("custom")
    digest = hashlib.sha256(b"synthetic").hexdigest()
    outcome, _ = update_user_provider_field_if_digest(app.mobe_home, "custom", "key", digest, value="synthetic-rotated")
    assert outcome == "updated"
    assert resolver.model_service_metadata("custom") == before
    path = app.mobe_home / "secrets/providers/custom.json"
    data = path.read_bytes()
    rotated = hashlib.sha256(b"synthetic-rotated").hexdigest()
    with pytest.raises(SecretResolutionError):
        update_user_provider_field_if_digest(app.mobe_home, "custom", "key", rotated, value=bad_key)
    assert path.read_bytes() == data


def test_connection_errors_have_http_status():
    from mobe.gui.request.request_http.errors import status_for
    from mobe.kernel import ipc_errors

    assert status_for(ipc_errors.MODEL_CONFIGURATION_CONFLICT) == 409
    assert status_for(ipc_errors.MODEL_AUTH_UNAVAILABLE) == 403
    assert status_for(ipc_errors.MODEL_CONFIGURATION_INVALID) == 400
