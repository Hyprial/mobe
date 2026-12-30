"""A method may declare its own call deadline; every HTTP layer reads it from the declaration.

Decision (2026-12-10): ``org.request`` joins synchronously after an approved
reply and can take longer than the 15 s request_http default (S4 crossed it in
11 of 20 runs). The deadline is declared on ``MethodSpec`` as whole seconds in
request_http's own budget range (1..120), exported as ``timeoutSeconds`` in the
catalog entry and ``x-mobe-timeout-seconds`` on the OpenAPI operation, and is
absent for a method that does not declare it, so undeclared methods keep their
existing projection and digests.
"""

from __future__ import annotations

import pytest

from mobe.core.edge.api.request_catalog.onboarding.specs import ONBOARDING_SPECS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import HttpBinding, IdentityBinding, MethodSpecError, export_catalog, export_openapi
from tests.daemon.ipc.contracts.test_method_specs import _spec


def _exposed(**overrides):
    return _spec(http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")), **overrides)


def test_a_declared_deadline_reaches_the_catalog_entry_and_the_openapi_operation() -> None:
    spec = _exposed(call_timeout_seconds=60)
    [entry] = export_catalog([spec])["methods"]
    assert entry["timeoutSeconds"] == 60
    document = export_openapi([spec])
    assert document["paths"]["/daemon/request/probe.read"]["post"]["x-mobe-timeout-seconds"] == 60
    assert document["x-mobe-methods"][0]["timeoutSeconds"] == 60


def test_an_undeclared_deadline_leaves_no_trace() -> None:
    spec = _exposed()
    [entry] = export_catalog([spec])["methods"]
    assert "timeoutSeconds" not in entry
    assert "x-mobe-timeout-seconds" not in export_openapi([spec])["paths"]["/daemon/request/probe.read"]["post"]


@pytest.mark.parametrize("value", [0, 121, -5, True, 1.5, "60"])
def test_a_deadline_outside_the_request_budget_range_is_rejected(value) -> None:
    with pytest.raises(MethodSpecError, match="call_timeout_seconds"):
        export_catalog([_exposed(call_timeout_seconds=value)])


def test_the_join_methods_declare_sixty_seconds() -> None:
    entries = {entry["name"]: entry for entry in export_catalog(METHOD_REGISTRY.specs, metaschema=False)["methods"]}
    assert entries["org.join"]["timeoutSeconds"] == 60
    assert entries["org.leave"]["timeoutSeconds"] == 60
    assert entries["org.request"]["timeoutSeconds"] == 60


def test_saving_a_model_has_time_to_start_the_terminal_host_and_end_the_old_program() -> None:
    entries = {entry["name"]: entry for entry in export_catalog(METHOD_REGISTRY.specs, metaschema=False)["methods"]}
    assert entries["agent.model.configure"]["timeoutSeconds"] == 60


def test_logout_declares_forty_five_seconds_and_the_other_onboarding_writes_declare_nothing() -> None:
    entries = {entry["name"]: entry for entry in export_catalog(ONBOARDING_SPECS, metaschema=False)["methods"]}
    assert entries["auth.logout"]["timeoutSeconds"] == 45
    undeclared = {name for name, entry in entries.items() if "timeoutSeconds" in entry}
    assert undeclared == {"auth.logout"}
