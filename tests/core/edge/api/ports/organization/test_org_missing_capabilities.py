"""Pin the registered handlers' errors for missing organization capabilities."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.support.application_port.organization import FakeOrgPort


@pytest.mark.parametrize("explicit_none", [False, True], ids=["default-none", "explicit-none"])
@pytest.mark.parametrize(
    ("method", "params", "member", "code", "message"),
    [
        ("org.fetch", {}, "fetch_org_context", "DAEMON_NOT_READY", "org-context fetch is not wired"),
        ("org.publish", {}, "publish_org_context", "DAEMON_NOT_READY", "org-context publish is not wired"),
        ("hosts", {}, "list_hosts", "DAEMON_NOT_READY", "hosts is not wired"),
        ("top.snapshot", {}, "read_top_snapshot", "DAEMON_NOT_READY", "top.snapshot is not wired"),
        ("top.inspect", {}, "read_top_snapshot", "DAEMON_NOT_READY", "top.snapshot is not wired"),
        ("org.address", {"org": "team"}, "org_request_admission", "SERVICE_UNAVAILABLE",
         "organization request service is unavailable"),
        ("org.request_policy.set", {"org": "team", "accept": True}, "org_request_admission",
         "SERVICE_UNAVAILABLE", "organization request service is unavailable"),
        ("org.request", {"address": "mobe-org:v2:dGVzdA"}, "org_request_admission", "SERVICE_UNAVAILABLE",
         "organization request service is unavailable"),
    ],
)
def test_optional_capability_refusal(
    method: str, params: dict[str, Any], member: str, code: str, message: str, explicit_none: bool,
) -> None:
    app = FakeOrgPort()
    if explicit_none:
        setattr(app, member, None)

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params)

    assert caught.value.code == code
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("method", "params", "member"),
    [
        ("org.fetch", {}, "fetch_org_context"),
        ("org.publish", {}, "publish_org_context"),
        ("hosts", {}, "list_hosts"),
        ("top.snapshot", {}, "read_top_snapshot"),
        ("org.address", {"org": "team"}, "org_request_admission"),
    ],
)
def test_absent_optional_capability_raises_attribute_error(
    method: str, params: dict[str, Any], member: str,
) -> None:
    with pytest.raises(AttributeError) as caught:
        METHOD_REGISTRY.invoke(SimpleNamespace(), method, params)

    assert caught.value.name == member


@pytest.mark.parametrize(
    ("method", "params", "member"),
    [
        ("top.inspect", {}, "inspect_top_snapshot"),
        ("orgfs.ls", {"spaceId": "space-x", "path": "docs"}, "dispatch_orgfs"),
        ("orgfs.create", {"name": "team"}, "dispatch_orgfs"),
    ],
)
def test_required_capability_access(method: str, params: dict[str, Any], member: str) -> None:
    with pytest.raises(AttributeError) as caught:
        METHOD_REGISTRY.invoke(SimpleNamespace(), method, params)

    assert caught.value.name == member
