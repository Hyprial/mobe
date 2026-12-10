"""Secret writes use the existing authority without credential-bearing receipts."""

from __future__ import annotations


import pytest

from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.core.edge.api.request_catalog.setup import SETUP_BINDINGS

from mobe.kernel import DaemonRequestError
from tests.daemon.ipc.contracts.agent.test_read_specs import app as app

METHOD_REGISTRY = MethodRegistry.from_bindings(SETUP_BINDINGS)
GRANT = "agent.secret.grant"


def test_secret_grant_declaration_uses_h03():
    binding = METHOD_REGISTRY.get(GRANT)
    assert binding is not None
    spec = binding.spec
    assert spec.mutates and spec.retry == "never"
    assert spec.http_exposed and spec.mode == "unary"
    assert spec.audience == ("local-operator",)
    assert spec.confirmation == "none"
    assert spec.http_binding.identity.mode == "none"
    assert spec.http_binding.identity.param is None
    assert spec.ipc_param_validation == "handler"


def test_grant_uses_the_real_agent_authority_and_list_receipt(app):
    app._agent_registry.create("worker")
    params = {"actor": "worker", "grantId": "http-test", "source": "user-provider",
              "entryId": "http-test", "fieldName": "key", "environmentNames": ["DEEPSEEK_API_KEY"],
              "revision": 1, "ownerActor": None, "legacyUnused": True}
    result = METHOD_REGISTRY.invoke(app, GRANT, params)
    assert result["ok"] is True
    assert result["grant"]["revision"] == 1
    assert result["grant"]["ownerActor"] is None
    assert result["grant"] in app.handle("agent.secret.list", {"actor": "worker"})["grants"]


@pytest.mark.parametrize("revision", [None, 0, -1, True, "1"])
def test_invalid_grant_revision_is_refused(app, revision):
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, GRANT, {
            "actor": "worker", "grantId": "x", "source": "user-provider", "entryId": "x",
            "fieldName": "key", "environmentNames": ["DEEPSEEK_API_KEY"], "revision": revision,
        })
    assert caught.value.code == "INVALID_ARGUMENT"


def test_unsupported_expected_agent_is_not_an_advertised_http_fence():
    spec = METHOD_REGISTRY.get(GRANT).spec
    declaration = spec.params_schema['properties']['expectedAgent']
    assert declaration['x-mobe-http-forbidden'] is True

def test_setup_examples_validate_against_the_same_bindings():
    from mobe.kernel import validate_method_example_sets
    from mobe.core.edge.api.request_catalog.setup import SETUP_EXAMPLES
    validate_method_example_sets(METHOD_REGISTRY.specs, SETUP_EXAMPLES)
