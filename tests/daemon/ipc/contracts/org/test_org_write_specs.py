"""org.create / org.invite / org.join declarations, bindings and error data.

Decision record (org lifecycle batch 2, 2026-11-02)
- The three declarations are exercised through a registry assembled from the
  org binding tuple for schema/locality tests, and through the process-wide
  ``METHOD_REGISTRY`` for binding, profile and example assertions.
- Handlers are checked by replacing the real ``ipc_org_*`` entry points with
  recorders: the test proves forwarding, not a second lifecycle
  implementation.
- Result fixtures are the shapes a real isolated daemon returned over AF_UNIX
  (see docs/notes/org-lifecycle-batch2-2026-11-02); the negative cases pin the
  fields the GUI depends on.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.edge.api.interface import daemon_openapi

from mobe.core.edge.api.interface import daemon_catalog
from mobe.core.edge.api.request_catalog.org import (
    ORG_BINDINGS,
    ORG_CREATE_SPEC,
    ORG_INVITE_SPEC,
    ORG_JOIN_SPEC,
    org_create,
    org_invite,
    org_join,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog.registry import (
    METHOD_REGISTRY,
    MIGRATED_FAMILIES,
    MethodRegistry,
)
from mobe.kernel import LEGACY_KEBAB_CODES, DaemonRequestError, ipc_errors
from mobe.gui.request.request_http.catalog import build_view

PING = {
    "version": "test",
    "nodeId": "org-node",
    "owner": "org-owner",
    "epoch": "epoch-1",
    "phase": "serving",
}

_SPECS = (ORG_CREATE_SPEC, ORG_INVITE_SPEC, ORG_JOIN_SPEC)


@pytest.mark.parametrize("code, expected", [
    ("INVITE_WITHDRAWN", "INVITE_WITHDRAWN"),
    ("MEMBERSHIP_SIDECAR_TIMEOUT", "SERVICE_UNAVAILABLE"),
])
def test_checked_join_reports_withdrawal_through_registry(monkeypatch, code, expected):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.domain.cells.kinds.org.network.preview import session

    checked = SimpleNamespace(link=SimpleNamespace(org="group-test"))

    def confirm(app, invitation):
        assert invitation is checked
        raise OrgNetworkError(code, "Test confirmation failure.")

    actor = SimpleNamespace(org_confirm_join=confirm)
    actors = SimpleNamespace(use_org=lambda org: nullcontext(actor), prune_if_unowned=lambda org: None)
    monkeypatch.setattr(ipc, "_request_service", lambda app: object())
    monkeypatch.setattr(ipc, "_org_actors", lambda app: actors)
    monkeypatch.setattr(session, "take", lambda app, service, params: checked)

    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(object(), "org.join.confirm", {"operationId": "checked"})
    assert raised.value.code == expected


def test_account_invitation_requires_an_explicit_flag_and_handles_pending():
    valid = {"org": "group-project", "verifyAccount": True}
    assert _accepts(ORG_INVITE_SPEC.params_schema, valid)
    assert _accepts(ORG_INVITE_SPEC.params_schema, {**valid, "verifyAccount": False})
    for value in (None, 1, "yes"):
        assert not _accepts(ORG_INVITE_SPEC.params_schema, {**valid, "verifyAccount": value})
    assert not _accepts(ORG_INVITE_SPEC.params_schema, {**valid, "user": "other"})
    for spec in ORG_INVITE_SPEC, ORG_JOIN_SPEC:
        codes = [error.code for error in spec.errors]
        assert len(set(codes)) == len(codes)
        assert {"IDENTITY_CONFLICT", "IDENTITY_UNBOUND", "SERVICE_UNAVAILABLE"} <= set(codes)
        assert spec.retry == "never"
    pending = next(e for e in ORG_JOIN_SPEC.errors if e.code == "REQUEST_PENDING")
    assert _accepts(pending.data_schema, {"requestId": "request", "retryAfterMs": 5000})
    assert "org.request" not in pending.description


def test_earlier_request_is_an_optional_answer_of_org_join_only():
    join = next(e for e in ORG_JOIN_SPEC.errors if e.code == "REQUEST_PENDING").data_schema
    request = next(e for e in METHOD_REGISTRY.get("org.request").spec.errors if e.code == "REQUEST_PENDING").data_schema
    earlier = {"requestId": "request", "retryAfterMs": 65_000, "earlierRequest": True}
    assert _accepts(join, earlier)
    assert set(join["required"]) == {"requestId", "retryAfterMs"}
    assert join["properties"]["earlierRequest"]["type"] == "boolean"
    assert not _accepts(join, {**earlier, "earlierRequest": "yes"})
    assert not _accepts(request, earlier)
    served = daemon_openapi()["paths"]["/daemon/request/org.join"]["post"]["x-mobe-examples"]
    case = next(e for e in served if e["name"] == "earlier-request")
    assert case["kind"] == "domain-error" and case["error"]["code"] == "REQUEST_PENDING"
    assert case["error"]["data"] == {"requestId": "AgICAgICAgICAgICAgICAg", "retryAfterMs": 65_000, "earlierRequest": True}


def test_one_step_request_contract():
    request = METHOD_REGISTRY.get("org.request").spec
    assert request.mutates and request.audience == ("local-operator",)
    assert request.result_schema == ORG_JOIN_SPEC.result_schema
    assert set(request.params_schema["properties"]) == {"address"}
    assert request.params_schema["additionalProperties"] is False
    errors = {error.code: error for error in request.errors}
    assert {"ORG_REQUESTS_CLOSED", "REQUEST_PENDING", "REQUEST_EXPIRED", "RATE_LIMITED",
            "ORG_REQUEST_AUTHORITY_CHANGED", "ORG_REQUEST_OWNER_UNSUPPORTED", "MEMBER_CONFLICT"} <= errors.keys()
    assert set(errors["REQUEST_PENDING"].data_schema["required"]) == {"requestId", "retryAfterMs"}
    assert errors["RATE_LIMITED"].data_schema["required"] == ("retryAfterMs",)
    assert request.retry == "never"
    assert {"ORG_REQUESTS_CLOSED", "ORG_REQUEST_AUTHORITY_CHANGED", "REQUEST_PENDING", "REQUEST_EXPIRED"} <= ipc_errors.ALL_CODES
    for code in ("RATE_LIMITED", "REQUEST_PENDING"):
        data = {"requestId": "example"} if code == "REQUEST_PENDING" else {}
        assert _accepts(errors[code].data_schema, {**data, "retryAfterMs": 1})
        assert not _accepts(errors[code].data_schema, {**data, "retryAfterMs": 0})
        assert not _accepts(errors[code].data_schema, {**data, "retryAfterMs": 1, "capability": "unexpected"})


def test_request_policy_and_public_address_contract():
    policy = METHOD_REGISTRY.get("org.request_policy.set").spec
    assert policy.mutates and policy.audience == ("local-operator",)
    assert set(policy.params_schema["required"]) == {"org", "accept"}
    assert policy.params_schema["properties"]["accept"] == {"type": "boolean"}
    assert set(policy.result_schema["required"]) == {"org", "accept"}
    address = METHOD_REGISTRY.get("org.address").spec
    assert not address.mutates and address.audience == ("local-operator",)
    assert address.params_schema["required"] == ("org",)
    fields = {"org", "issuer", "mailboxId", "authorityServerPublic", "address"}
    assert set(address.result_schema["required"]) == fields
    assert set(address.result_schema["properties"]) == fields
    assert address.result_schema["additionalProperties"] is False
    network = METHOD_REGISTRY.get("org.network").spec
    assert network.result_schema["properties"]["acceptRequests"]["additionalProperties"] == {"type": "boolean"}
    assert network.result_schema["properties"]["requestMailboxOpen"]["additionalProperties"] == {"type": "boolean"}
    assert "requestMailboxOpen" not in network.result_schema.get("required", ())

_SPACE = {
    "spaceId": '12345678-1234-4234-8234-123456789abc',
    "name": 'group-12345678-1234-4234-8234-123456789abc',
    "owner": "user:lin",
    "createdAt": "2026-11-02T09:30:00Z",
}

_ACL_SPACE = {
    "spaceId": '22345678-1234-4234-8234-123456789abc',
    "name": 'group-12345678-1234-4234-8234-123456789abc-acl',
    "owner": "user:lin",
    "createdAt": "2026-11-02T09:30:00Z",
}

_ORG_CREATE_RESULT = {
    "org": 'group-12345678-1234-4234-8234-123456789abc',
    "name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc',
    "aclSpaceId": '22345678-1234-4234-8234-123456789abc',
    "space": _SPACE,
    "aclSpace": _ACL_SPACE,
    "existed": False,
    "aclExisted": False,
    "published": True,
    "tailnetInitialized": True,
    "devicePublished": True,
}

_ORG_INVITE_RESULT = {
    "org": 'group-12345678-1234-4234-8234-123456789abc',
    "spaceId": '12345678-1234-4234-8234-123456789abc',
    "aclSpaceId": '22345678-1234-4234-8234-123456789abc',
    "link": "mobe://join#v3.example-payload",
    "deepLink": "mobe://join#v3.example-payload",
    "command": "mobe org join 'mobe://join#v3.example-payload'",
    "invite": "mobe-invite:v3:example-payload",
    "expiresAt": "2026-11-02T10:30:00Z",
}

_ORG_JOIN_RESULT = {
    "org": 'group-12345678-1234-4234-8234-123456789abc',
    "spaceId": '12345678-1234-4234-8234-123456789abc',
    "steps": [
        {
            "kind": "connect-inviter",
            "ok": True,
            "detail": "tailnet redeemed; selected roster candidates mapped",
        },
        {
            "kind": "join-org",
            "ok": True,
            "detail": "joined the org directory and ACL spaces",
        },
        {
            "kind": "register-device",
            "ok": True,
            "detail": "registered this device in the org directory",
        },
        {
            "kind": "connect-members",
            "ok": True,
            "detail": "mapped 2 member device(s)",
        },
    ],
}


def _accepts(schema: Any, value: Any) -> bool:
    return not list(Draft202012Validator(schema).iter_errors(value))


def _view() -> Any:
    entries = [
        dict(row, declared=True, state="available", callable=True)
        for row in daemon_catalog()["methods"]
    ]
    return build_view(
        PING,
        {
            "schemaVersion": 1,
            "catalogVersion": "1",
            "epoch": "epoch-1",
            "packageVersion": "test",
            "methods": entries,
        },
        socket_path="/tmp/org-write-declaration-test.sock",
        local_entries=entries,
    )


def test_the_three_lifecycle_methods_are_declared_and_bound_one_to_one() -> None:
    assert [spec.name for spec in _SPECS] == [
        "org.create",
        "org.invite",
        "org.join",
    ]
    registry = MethodRegistry.from_bindings(ORG_BINDINGS)
    assert registry.names == (
        "hosts",
        "org.acl.grant",
        "org.acl.ls",
        "org.acl.revoke",
        "org.address",
        "org.authority.configure",
        "org.create",
        "org.delete",
        "org.fetch",
        "org.invite",
        "org.join",
        "org.join.confirm",
        "org.join.preview",
        "org.leave",
        "org.list",
        "org.network",
        "org.publish",
        "org.remove",
        "org.rename","org.repair",
        "org.request",
        "org.request_policy.set",
        "org.resolve",
        "org.use",
        "orgfs.checkout",
        "orgfs.create",
        "orgfs.export",
        "orgfs.import",
        "orgfs.invite",
        "orgfs.join",
        "orgfs.ls",
        "orgfs.members",
        "orgfs.mkdir",
        "orgfs.move",
        "orgfs.read",
        "orgfs.remove",
        "orgfs.remove_member",
        "orgfs.resolve",
        "orgfs.restore",
        "orgfs.space_purge",
        "orgfs.spaces",
        "orgfs.stat",
        "orgfs.status",
        "orgfs.trash",
        "orgfs.watch",
        "orgfs.write",
        "top.inspect",
        "top.snapshot",
    )
    assert METHOD_REGISTRY.get("org.create").handler is org_create
    assert METHOD_REGISTRY.get("org.invite").handler is org_invite
    assert METHOD_REGISTRY.get("org.join").handler is org_join
    assert "org" not in MIGRATED_FAMILIES


def test_the_lifecycle_profiles_are_write_shaped_unary_declarations() -> None:
    for spec in _SPECS:
        assert spec.mode == "unary"
        assert spec.mutates is True
        assert spec.retry == "never"
        assert spec.confirmation == "none"
        assert spec.audience == ("local-operator",)
        assert spec.http_exposed is True
        assert spec.http_binding is not None
        assert spec.http_binding.identity.mode == "none"
        assert spec.http_binding.identity.param is None
        assert spec.http_binding.readiness is None
        assert spec.idempotency is not None
        assert spec.idempotency.mode == "never"
        assert spec.idempotency.key_field is None


@pytest.mark.parametrize("verify", [False, True])
def test_invite_timeout_keeps_only_the_declared_code(monkeypatch, verify) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc

    def timeout(app, params):
        raise DaemonRequestError(
            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, "private transport detail",
            {"operation": "membership-status" if verify else "invite-create", "budgetSeconds": 10},
        )

    monkeypatch.setattr(org_ipc, "ipc_org_invite", timeout)
    params = {"org": "group-12345678-1234-4234-8234-123456789abc", "verifyAccount": verify}
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(object(), "org.invite", params)
    assert raised.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
    assert raised.value.data is None
    assert "private transport detail" not in str(raised.value)


@pytest.mark.parametrize(
    ("spec", "accepted"),
    [
        (ORG_CREATE_SPEC, {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'}),
        (ORG_CREATE_SPEC, {"name": 'dept', "spaceId": '6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b', "parent": 'group-12345678-1234-4234-8234-123456789abc'}),
        (ORG_INVITE_SPEC, {"org": 'group-12345678-1234-4234-8234-123456789abc'}),
        (ORG_JOIN_SPEC, {"link": "mobe://join#v3.payload"}),
    ],
)
def test_lifecycle_params_accept_the_real_wire_shapes(
    spec: Any, accepted: dict[str, Any]
) -> None:
    assert _accepts(spec.params_schema, accepted)


@pytest.mark.parametrize(
    ("spec", "rejected"),
    [
        (ORG_CREATE_SPEC, {}),
        (ORG_CREATE_SPEC, {"name": "", "spaceId": '12345678-1234-4234-8234-123456789abc'}),
        (ORG_CREATE_SPEC, {"name": 1, "spaceId": '12345678-1234-4234-8234-123456789abc'}),
        (ORG_CREATE_SPEC, {"name": "group-x", "spaceId": '12345678-1234-4234-8234-123456789abc', "extra": True}),
        (ORG_CREATE_SPEC, []),
        (ORG_INVITE_SPEC, {}),
        (ORG_INVITE_SPEC, {"org": "group-x", "user": "user:bob"}),
        (ORG_INVITE_SPEC, {"org": "group-x", "user": ""}),
        (ORG_INVITE_SPEC, {"org": "group-x", "user": "user:bob", "extra": 1}),
        (ORG_JOIN_SPEC, {}),
        (ORG_JOIN_SPEC, {"link": ""}),
        (ORG_JOIN_SPEC, {"link": "v1.payload", "extra": True}),
        (ORG_JOIN_SPEC, "link"),
    ],
)
def test_lifecycle_params_reject_missing_empty_and_extra_fields(
    spec: Any, rejected: Any
) -> None:
    assert not _accepts(spec.params_schema, rejected)


def test_create_result_needs_both_spaces_and_both_publish_flags() -> None:
    assert _accepts(ORG_CREATE_SPEC.result_schema, _ORG_CREATE_RESULT)
    assert _accepts(
        ORG_CREATE_SPEC.result_schema,
        {
            **_ORG_CREATE_RESULT,
            "parent": "group-root",
            "tailnetId": "space-root",
        },
    )
    assert _accepts(
        ORG_CREATE_SPEC.result_schema,
        {
            **_ORG_CREATE_RESULT,
            "existed": True,
            "aclExisted": True,
            "published": False,
            "devicePublished": False,
        },
    )
    for field in ("spaceId", "space", "aclSpace", "published", "devicePublished"):
        assert not _accepts(
            ORG_CREATE_SPEC.result_schema,
            {key: value for key, value in _ORG_CREATE_RESULT.items() if key != field},
        ), field
    assert not _accepts(
        ORG_CREATE_SPEC.result_schema,
        {**_ORG_CREATE_RESULT, "unexpected": True},
    )
    assert not _accepts(
        ORG_CREATE_SPEC.result_schema,
        {**_ORG_CREATE_RESULT, "space": {"spaceId": "space-x"}},
    )


def test_invite_result_carries_link_forms_and_rejects_recipient_fields() -> None:
    assert _accepts(ORG_INVITE_SPEC.result_schema, _ORG_INVITE_RESULT)
    for field in (
        "link",
        "deepLink",
        "command",
        "invite",
        "expiresAt",
    ):
        assert not _accepts(
            ORG_INVITE_SPEC.result_schema,
            {key: value for key, value in _ORG_INVITE_RESULT.items() if key != field},
        ), field
    for field, value in (("user", "user:bob"), ("member", {}), ("aclMember", {})):
        assert not _accepts(ORG_INVITE_SPEC.result_schema, {**_ORG_INVITE_RESULT, field: value})
    assert not _accepts(
        ORG_INVITE_SPEC.result_schema,
        {**_ORG_INVITE_RESULT, "short": "https://s.example.invalid/1"},
    )
    assert not _accepts(
        ORG_INVITE_SPEC.result_schema,
        {**_ORG_INVITE_RESULT, "shortLinkReason": "SHORT_LINK_NOT_LOGGED_IN"},
    )


def test_join_result_carries_the_executed_steps_only() -> None:
    assert _accepts(ORG_JOIN_SPEC.result_schema, _ORG_JOIN_RESULT)
    assert not _accepts(
        ORG_JOIN_SPEC.result_schema,
        {**_ORG_JOIN_RESULT, "steps": [{"kind": "join-org", "ok": False, "detail": "x"}]},
    )
    assert not _accepts(
        ORG_JOIN_SPEC.result_schema,
        {**_ORG_JOIN_RESULT, "steps": [{"kind": "delete-org", "ok": True, "detail": "x"}]},
    )
    assert not _accepts(
        ORG_JOIN_SPEC.result_schema,
        {
            **_ORG_JOIN_RESULT,
            "steps": [
                {"kind": "join-org", "ok": True, "detail": "x", "unexpected": 1}
            ],
        },
    )
    assert not _accepts(
        ORG_JOIN_SPEC.result_schema,
        {"org": "group-x", "spaceId": "space-x"},
    )


def test_every_handler_forwards_to_the_real_ipc_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc

    calls: list[tuple[str, Any, dict[str, Any]]] = []
    results = {
        "create": _ORG_CREATE_RESULT,
        "invite": _ORG_INVITE_RESULT,
        "join": _ORG_JOIN_RESULT,
    }

    def recorder(name: str):
        def record(app: Any, params: dict[str, Any], *, declared_errors=(), deadline_seconds=None) -> dict[str, Any]:
            assert deadline_seconds == (ORG_JOIN_SPEC.call_timeout_seconds if name == "join" else None)
            assert declared_errors == (ORG_JOIN_SPEC.errors if name == "join" else ())
            calls.append((name, app, dict(params)))
            return results[name]

        return record

    monkeypatch.setattr(org_ipc, "ipc_org_create", recorder("create"))
    monkeypatch.setattr(org_ipc, "ipc_org_invite", recorder("invite"))
    monkeypatch.setattr(org_ipc, "ipc_org_join", recorder("join"))

    app = object()
    assert METHOD_REGISTRY.invoke(
        app, "org.create", {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'}
    ) == _ORG_CREATE_RESULT
    assert METHOD_REGISTRY.invoke(
        app, "org.invite", {"org": 'group-12345678-1234-4234-8234-123456789abc'}
    ) == _ORG_INVITE_RESULT
    assert METHOD_REGISTRY.invoke(
        app, "org.join", {"link": "v3.payload"}
    ) == _ORG_JOIN_RESULT
    assert calls == [
        ("create", app, {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'}),
        ("invite", app, {"org": 'group-12345678-1234-4234-8234-123456789abc'}),
        ("join", app, {"link": "v3.payload"}),
    ]


@pytest.mark.parametrize(
    ("method", "params", "code", "data"),
    [
        (
            "org.create",
            {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'},
            "ambiguous-space",
            {"space": 'group-12345678-1234-4234-8234-123456789abc', "count": 2},
        ),
        (
            "org.create",
            {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'},
            "unknown-space",
            {"spaceId": '12345678-1234-4234-8234-123456789abc'},
        ),
        (
            "org.invite",
            {"org": 'group-12345678-1234-4234-8234-123456789abc'},
            "unknown-space",
            {"org": 'group-12345678-1234-4234-8234-123456789abc', "reason": "unknown-acl-space-id"},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            "no-holder-online",
            {"spaceId": '12345678-1234-4234-8234-123456789abc'},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            "not-a-member",
            {},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            "unavailable",
            {"leg": "join-orgfs", "budgetSeconds": 1.5},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            {
                "operation": "join",
                "leg": "sidecar-queue",
                "budgetSeconds": 2.0,
                "stage": "control",
                "cause": "transport-failed",
                "proxy": "configured",
                "bytesReceived": 120,
                "attempts": [{"node": "10.0.0.7", "cause": "dns-failed"}],
            },
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            "invalid-argument",
            {},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            "no-holder-online",
            {
                "reason": "sync-timeout",
                "pages": 2,
                "requestBytes": 4096,
                "responseBytes": 8192,
                "elapsedMs": 30000,
                "missingStep": "join",
            },
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            "not-a-member",
            {"status": "partial", "missingStep": "join", "inviteId": "inv-1"},
        ),
    ],
)
def test_declared_lifecycle_errors_keep_code_and_data_through_the_registry(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    params: dict[str, Any],
    code: str,
    data: dict[str, Any],
) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc

    def failing(_app: Any, _params: dict[str, Any], **_kwargs: Any) -> Any:
        raise DaemonRequestError(code, "refused", data)

    entrypoint = {
        "org.create": "ipc_org_create",
        "org.invite": "ipc_org_invite",
        "org.join": "ipc_org_join",
    }[method]
    monkeypatch.setattr(org_ipc, entrypoint, failing)
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(object(), method, params)
    assert raised.value.code == code
    assert raised.value.data == data


@pytest.mark.parametrize(
    ("method", "params", "producer", "code", "data"),
    [
        (
            "org.create",
            {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'},
            OrgFsError("invalid-argument", {"message": "org metadata is not valid JSON"}),
            "invalid-argument",
            {},
        ),
        (
            "org.create",
            {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'},
            OrgNetworkError(
                ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                "Tailnet membership command create timed out",
            ),
            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            None,
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            OrgNetworkError(
                ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                "Tailnet membership command membership-status timed out",
            ),
            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            None,
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            OrgNetworkError(
                ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                "Tailnet membership command join timed out",
                {"operation": "join", "leg": "join-orgfs", "budgetSeconds": 1.5},
            ),
            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            {"operation": "join", "leg": "join-orgfs", "budgetSeconds": 1.5},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            OrgFsError(
                "unavailable",
                {
                    "message": "OrgFS lifecycle wait timed out",
                    "leg": "join-orgfs",
                    "budgetSeconds": 1.5,
                },
            ),
            "unavailable",
            {"leg": "join-orgfs", "budgetSeconds": 1.5},
        ),
        (
            "org.join",
            {"link": "mobe://join#v3.payload"},
            OrgNetworkError(
                "DEVICE_RECORD_MISSING",
                "no device record under the mobe home",
            ),
            "DEVICE_RECORD_MISSING",
            None,
        ),
    ],
)
def test_real_ipc_producer_errors_reach_the_registry_with_code_and_data(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
    params: dict[str, Any],
    producer: BaseException,
    code: str,
    data: dict[str, Any] | None,
) -> None:
    """Translate real OrgFS/OrgNetwork producers through the real IPC entry.

    The fake service only raises; ``ipc_org_create``/``ipc_org_join`` and
    ``_translate`` stay real, so the registry sees the same code/data as an
    AF_UNIX caller.  ``OrgFsError`` consumes its internal message key, which
    is why the declared lowercase ``invalid-argument`` data is ``{}``.
    """
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc
    from types import SimpleNamespace

    class FailingService:
        def prepare_create_claim(self, _org: str, **kwargs: Any) -> dict[str, Any]:
            raise producer

        def join(self, _link: str) -> dict[str, Any]:
            raise producer

    monkeypatch.setattr(
        org_ipc, "_request_service", lambda _app: FailingService()
    )
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(SimpleNamespace(mobe_home=tmp_path), method, params)
    assert raised.value.code == code
    assert raised.value.data == data


def test_an_undeclared_lowercase_code_cannot_claim_the_lifecycle_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc

    def failing(_app: Any, _params: dict[str, Any], **_kwargs: Any) -> Any:
        raise DaemonRequestError("brand-new-code", "not declared")

    monkeypatch.setattr(org_ipc, "ipc_org_create", failing)
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(object(), "org.create", {"name": "group-x", "spaceId": '12345678-1234-4234-8234-123456789abc'})
    assert raised.value.code == ipc_errors.DAEMON_ERROR


def test_the_lifecycle_declarations_cover_the_reachable_lowercase_codes() -> None:
    declared = {
        spec.name: {error.code for error in spec.errors} for spec in _SPECS
    }
    assert {
        "ambiguous-space",
        "invalid-argument",
        "unknown-space",
        "unavailable",
    } <= declared["org.create"]
    assert {"unknown-space", "unavailable"} <= declared["org.invite"]
    assert {
        "no-holder-online",
        "not-a-member",
        "unknown-space",
        "unavailable",
    } <= declared["org.join"]
    assert ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT in declared["org.create"]
    assert ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT in declared["org.join"]
    assert "DEVICE_RECORD_MISSING" in declared["org.join"]
    for codes in declared.values():
        assert {code for code in codes if not code.isupper()} <= LEGACY_KEBAB_CODES
    for spec in _SPECS:
        codes = {error.code for error in spec.errors}
        assert ipc_errors.INVALID_ARGUMENT in codes
        assert "ORG_NETWORK_ERROR" not in codes


def test_the_error_data_schemas_accept_every_real_producer_shape() -> None:
    create_ambiguous = next(
        error for error in ORG_CREATE_SPEC.errors if error.code == "ambiguous-space"
    )
    assert create_ambiguous.data_schema is not None
    assert _accepts(create_ambiguous.data_schema, {"space": "group-x", "count": 2})

    create_invalid = next(
        error for error in ORG_CREATE_SPEC.errors if error.code == "invalid-argument"
    )
    assert create_invalid.data_schema is not None
    assert _accepts(create_invalid.data_schema, {})
    assert not _accepts(create_invalid.data_schema, {"message": "internal detail"})

    create_timeout = next(
        error
        for error in ORG_CREATE_SPEC.errors
        if error.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
    )
    assert create_timeout.data_schema is None
    join_timeout = next(
        error
        for error in ORG_JOIN_SPEC.errors
        if error.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
    )
    assert join_timeout.data_schema is not None
    assert _accepts(
        join_timeout.data_schema,
        {"operation": "join", "leg": "join-orgfs", "budgetSeconds": 1.5},
    )
    assert _accepts(
        join_timeout.data_schema,
        {
            "operation": "membership-status",
            "leg": "sidecar-queue",
            "budgetSeconds": 2,
            "stage": "control",
            "cause": "deadline-exceeded",
            "proxy": "configured",
            "bytesReceived": 4096,
            "attempts": [
                {"node": "10.0.0.7", "cause": "dns-failed"},
                {
                    "node": "10.0.0.8",
                    "cause": "transport-failed",
                    "source": "diagnostic-probe",
                },
            ],
        },
    )
    assert not _accepts(
        join_timeout.data_schema,
        {"operation": "join", "leg": "x", "budgetSeconds": 1, "unexpected": 1},
    )
    assert not _accepts(
        join_timeout.data_schema, {"leg": "join-orgfs", "budgetSeconds": 1}
    )
    assert not _accepts(
        join_timeout.data_schema,
        {"operation": "join", "leg": "x", "budgetSeconds": "soon"},
    )
    join_device_missing = next(
        error for error in ORG_JOIN_SPEC.errors if error.code == "DEVICE_RECORD_MISSING"
    )
    assert join_device_missing.data_schema is None

    join_invalid = next(
        error for error in ORG_JOIN_SPEC.errors if error.code == "invalid-argument"
    )
    assert join_invalid.data_schema is not None
    assert _accepts(join_invalid.data_schema, {})
    assert _accepts(join_invalid.data_schema, {"doc_id": "not-a-doc"})
    assert not _accepts(join_invalid.data_schema, {"message": "internal detail"})

    for spec in (ORG_CREATE_SPEC, ORG_INVITE_SPEC, ORG_JOIN_SPEC):
        unknown = next(error for error in spec.errors if error.code == "unknown-space")
        assert unknown.data_schema is not None
        assert _accepts(unknown.data_schema, {"spaceId": "space-x"})
        assert _accepts(unknown.data_schema, {"org": "group-x", "space": "group-x"})
        assert _accepts(unknown.data_schema, {"org": "group-x", "reason": "missing-acl-space"})

        unavailable = next(
            error for error in spec.errors if error.code == "unavailable"
        )
        assert unavailable.data_schema is not None
        assert _accepts(unavailable.data_schema, {})
        assert _accepts(unavailable.data_schema, {"message": "orgfs is closing"})
        assert _accepts(
            unavailable.data_schema, {"leg": "join-orgfs", "budgetSeconds": 1.5}
        )
        assert not _accepts(
            unavailable.data_schema,
            {"leg": "join-orgfs", "budgetSeconds": 1.5, "unexpected": 1},
        )

    join_no_holder = next(
        error for error in ORG_JOIN_SPEC.errors if error.code == "no-holder-online"
    )
    assert join_no_holder.data_schema is not None
    assert _accepts(join_no_holder.data_schema, {"spaceId": "space-x"})
    assert _accepts(join_no_holder.data_schema, {})
    assert _accepts(
        join_no_holder.data_schema,
        {
            "reason": "sync-timeout",
            "pages": 2,
            "requestBytes": 4096,
            "responseBytes": 8192,
            "elapsedMs": 30000,
        },
    )
    assert _accepts(join_no_holder.data_schema, {"missingStep": "join"})
    assert _accepts(
        join_no_holder.data_schema,
        {"status": "partial", "missingStep": "tailnet-invite", "inviteId": "inv-1"},
    )
    assert not _accepts(join_no_holder.data_schema, {"unexpected": 1})

    join_not_member = next(
        error for error in ORG_JOIN_SPEC.errors if error.code == "not-a-member"
    )
    assert join_not_member.data_schema is not None
    assert _accepts(join_not_member.data_schema, {})
    assert _accepts(join_not_member.data_schema, {"spaceId": "space-x"})
    assert _accepts(
        join_not_member.data_schema,
        {"reason": "supplier-not-member"},
    )
    assert _accepts(
        join_not_member.data_schema,
        {"status": "partial", "missingStep": "join", "inviteId": "inv-1"},
    )
    assert not _accepts(join_not_member.data_schema, {"unexpected": 1})


def test_the_lifecycle_methods_are_admitted_with_write_profiles() -> None:
    view = _view()
    for name in ("org.create", "org.invite", "org.join"):
        assert name in view.routes
        route = view.routes[name]
        assert route.mutates is True
        assert route.retry == "never"
        assert route.confirmation == "none"
        assert route.http_binding["identity"] == {"mode": "none", "param": None}


def test_the_openapi_projection_carries_the_lifecycle_examples_and_errors() -> None:
    methods = {entry["name"]: entry for entry in daemon_openapi()["x-mobe-methods"]}
    for name in ("org.create", "org.invite", "org.join"):
        assert methods[name]["httpExposed"] is True
        assert methods[name]["mutates"] is True
        cases = methods[name]["x-mobe-examples"]
        assert any(case["kind"] == "success" for case in cases)
        assert any(case["kind"] == "invalid-params" for case in cases)
        assert any(case["kind"] == "domain-error" for case in cases)

    invites = methods["org.invite"]["x-mobe-examples"]
    for verified, version in ((False, "v3"), (True, "v4")):
        assert any(
            case["kind"] == "success"
            and case["params"].get("verifyAccount", False) is verified
            and case["result"]["link"].startswith(f"mobe://join#{version}.")
            and case["result"]["invite"].startswith(f"mobe-invite:{version}:")
            for case in invites
        )

    policy_cases = methods["org.request_policy.set"]["x-mobe-examples"]
    for accept in (True, False):
        params = {"org": 'group-12345678-1234-4234-8234-123456789abc', "accept": accept}
        assert any(case["kind"] == "success" and case["params"] == params and case["result"] == params
                   for case in policy_cases)

    create_cases = methods["org.create"]["x-mobe-examples"]
    assert any(case.get("result", {}).get("published") is True
               and case.get("result", {}).get("existed") is True
               for case in create_cases)
    join_cases = methods["org.join"]["x-mobe-examples"]
    assert any(
        [step["kind"] for step in case["result"]["steps"]]
        == ["connect-inviter", "join-org", "register-device", "connect-members"]
        for case in join_cases
        if "result" in case
    )
    assert "MEMBER_CONFLICT" in {error["code"] for error in methods["org.join"]["errors"]}
    invite_codes = {error["code"] for error in methods["org.invite"]["errors"]}
    assert not any(code.startswith("CASDOOR_") for code in invite_codes)
    create_codes = {error["code"] for error in methods["org.create"]["errors"]}
    join_codes = {error["code"] for error in methods["org.join"]["errors"]}
    assert "invalid-argument" in create_codes
    assert ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT in create_codes
    assert ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT in join_codes
    assert "DEVICE_RECORD_MISSING" in join_codes


def test_the_legacy_router_does_not_shadow_the_lifecycle_methods() -> None:
    router = (
        Path(__file__).resolve().parents[5]
        / "src/mobe/core/edge/api/ipc/router.py"
    ).read_text(encoding="utf-8")
    for name in (
        "org.create",
        "org.delete",
        "org.invite",
        "org.join",
        "org.join.confirm",
        "org.join.preview",
        "org.leave",
        "org.network",
        "org.remove",
        "org.repair",
    ):
        assert f'"{name}": "ipc_org_' not in router
    assert 'if method == "org.publish"' not in router
