"""KP-370: a join's forwarding-reconcile failure reaches the caller by its own code.

Staging answered ``org.request`` with ``DAEMON_ERROR`` because the redial's
``FORWARDING_RECONCILE_TIMEOUT`` was not declared on the join methods and the
registry folded it without a trace.  The join methods now declare both
reconcile codes with their data, and a fold of any other undeclared code keeps
the wire answer but logs the code the handler raised.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import _translate
from mobe.core.domain.cells.kinds.org.network.request.operations import join_approved_request
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog.org import ORG_JOIN_SPEC, ORG_REQUEST_SPEC
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, MethodRegistry
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.kernel import DaemonRequestError, ipc_errors

JOIN_METHODS = ("org.join", "org.request")


def _redial_error(code: str, details: dict[str, Any]) -> DaemonRequestError:
    sidecar = ForwardingSidecarError("reconcile", code=code, details=details)
    return _translate(OrgNetworkError(sidecar.code, str(sidecar), sidecar.details))


@pytest.mark.parametrize("method", JOIN_METHODS)
def test_join_methods_declare_both_reconcile_codes_with_data(method: str) -> None:
    spec = {"org.join": ORG_JOIN_SPEC, "org.request": ORG_REQUEST_SPEC}[method]
    declared = {error.code: error for error in spec.errors}

    for code in (ipc_errors.FORWARDING_RECONCILE_TIMEOUT, ipc_errors.FORWARDING_RECONCILE_FAILED):
        assert code in declared, f"{method} does not declare {code}"
        assert declared[code].data_schema is not None
    timeout = declared[ipc_errors.FORWARDING_RECONCILE_TIMEOUT].data_schema
    assert set(timeout["required"]) == {"reason", "timeoutSeconds"}
    assert set(declared[ipc_errors.FORWARDING_RECONCILE_FAILED].data_schema["required"]) == {"reason"}


@pytest.mark.parametrize("method", JOIN_METHODS)
@pytest.mark.parametrize(
    ("code", "details"),
    [
        (ipc_errors.FORWARDING_RECONCILE_TIMEOUT, {"reason": "org-join", "timeoutSeconds": 10.0}),
        (ipc_errors.FORWARDING_RECONCILE_FAILED, {"reason": "org-join"}),
    ],
    ids=["timeout", "failed"],
)
def test_the_redial_error_passes_the_declared_error_check(
    method: str, code: str, details: dict[str, Any]
) -> None:
    error = _redial_error(code, details)

    METHOD_REGISTRY._check_declared_error(METHOD_REGISTRY.get(method), error)

    assert (error.code, error.data) == (code, details)


_METRICS = {"pages": 1, "requestBytes": 125, "responseBytes": 88, "elapsedMs": 500}


@pytest.mark.parametrize("approved", [False, True], ids=["public-join", "approved-request"])
@pytest.mark.parametrize(
    ("code", "public"),
    [
        ("not-a-member", {"spaceId": "space-a", "reason": "supplier-not-member", "inviteId": "i"}),
        ("not-a-member", {"spaceId": "space-a", "reason": "roster-unavailable"}),
        ("not-a-member", {"spaceId": "space-a", "reason": "not-invited"}),
        ("no-holder-online", {"spaceId": "space-a", "reason": "timeout", **_METRICS}),
        ("unknown-space", {"spaceId": "space-a"}),
        ("unavailable", {"spaceId": "space-a", "leg": "directory", "budgetSeconds": 2}),
        ("invalid-argument", {"doc_id": "doc-a"}),
        ("invalid-argument", {}),
        (ipc_errors.INVALID_ARGUMENT, None),
    ],
)
def test_join_preserves_public_orgfs_details_without_the_supplier(monkeypatch, code, public, approved) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc

    details = {**(public or {}), **_METRICS, "supplier": "node-a", "message": "join refused"}

    def refuse(_app, _link):
        raise OrgFsError(code, details)

    monkeypatch.setattr(ipc, "_join_and_settle", refuse)
    app, link = SimpleNamespace(), "mobe://join/example"
    with pytest.raises(DaemonRequestError) as caught:
        if approved:
            join_approved_request(app, link, declared_errors=ORG_REQUEST_SPEC.errors)
        else:
            METHOD_REGISTRY.invoke(app, "org.join", {"link": link})

    assert (caught.value.code, caught.value.data) == (code, public)
    assert "join refused" in str(caught.value)


@pytest.mark.parametrize("code", ["unknown-space", "undeclared-orgfs-error"])
def test_join_projection_keeps_registry_validation(code: str) -> None:
    error = OrgFsError(code, {"supplier": "node-a", "spaceId": 42})
    translated = _translate(error, declared_errors=ORG_JOIN_SPEC.errors)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY._check_declared_error(METHOD_REGISTRY.get("org.join"), translated)
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_an_undeclared_code_still_folds_but_the_original_code_is_logged() -> None:
    records: list[tuple[str, str, dict[str, Any]]] = []
    app = SimpleNamespace(record_request_failure=lambda level, event, **fields: records.append(
        (level, event, fields)
    ))

    def handler(_app: Any, _params: Any, **_kwargs: Any) -> Any:
        try:
            raise TimeoutError("membership leg stalled")
        except TimeoutError as cause:
            raise DaemonRequestError("NOT_A_DECLARED_JOIN_CODE", "stalled") from cause

    registry = MethodRegistry()
    registry.bind(ORG_JOIN_SPEC, handler)
    registry.freeze()

    with pytest.raises(DaemonRequestError) as caught:
        registry.invoke(app, "org.join", {"link": "mobe://join/example"})

    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert records == [(
        "warn", "daemon.request.error_folded",
        {
            "method": "org.join",
            "code": "NOT_A_DECLARED_JOIN_CODE",
            "fold": "undeclared-code",
            "causeType": "TimeoutError",
        },
    )]


@pytest.mark.parametrize("sink", ["omitted-app", "missing-member", "failing-sink"])
def test_folded_reply_survives_unavailable_logging(sink: str) -> None:
    calls = []

    def broken_log(*args, **fields):
        calls.append((args, fields))
        raise OSError("log sink unavailable")

    binding = METHOD_REGISTRY.get("org.join")
    assert binding is not None
    error = DaemonRequestError("NOT_A_DECLARED_JOIN_CODE", "stalled")
    with pytest.raises(DaemonRequestError) as caught:
        if sink == "omitted-app":
            METHOD_REGISTRY._check_declared_error(binding, error)
        elif sink == "missing-member":
            METHOD_REGISTRY._check_declared_error(binding, error, SimpleNamespace())
        else:
            METHOD_REGISTRY._check_declared_error(
                binding, error, SimpleNamespace(record_request_failure=broken_log)
            )

    assert (caught.value.code, caught.value.data) == (ipc_errors.DAEMON_ERROR, None)
    assert str(caught.value) == "org.join handler raised an undeclared error code"
    assert len(calls) == (1 if sink == "failing-sink" else 0)
