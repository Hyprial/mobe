"""A join that fails tells the client why, through every request that joins.

``fs.join`` is real, over the fake network; only the holder's answer or the
join lock is prepared for OrgFS failures.  Network failures are injected at
the join step.  The error then takes the way of the request: the org handler,
for ``org.request`` and account invitations the mailbox port, and
``METHOD_REGISTRY.invoke``, which folds an error that does not match its
declaration into ``DAEMON_ERROR``.

A holder that answers ``unavailable`` cannot serve the space yet.  The join asks
it again and then reports ``unavailable`` with reason ``holder-not-ready``
(#2588), which the organization join repeats until its own limit.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.daemon_wiring.onboarding import org_mailbox
from mobe.core.domain.cells.kinds.org.network import ipc
from mobe.core.domain.cells.kinds.org.network.request import invitations
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders, sync
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import encode_error
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError

from ..support import Peers

MEMBER = "user:member"


def _refused(code: str) -> Callable[[dict[str, Any]], bytes]:
    return lambda request: encode_error(
        space_id=request["spaceId"], round=request["round"], supplier="node-owner",
        code=code, message="refused",
    )


ANSWERS: dict[str, Callable[[dict[str, Any]], bytes]] = {
    "unavailable": _refused("unavailable"),
    "not-a-member": _refused("not-a-member"),
    "invalid-argument": lambda _request: b"{}",
}


@pytest.fixture
def failing_join(peers: Peers, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    """A callable that joins and fails for the reason named by the parameter."""

    owner = peers.add("node-owner", "user:owner")
    member = peers.add("node-member", MEMBER)
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    runtime = member.runtime
    assert runtime is not None
    if request.param == "lock-timeout":
        monkeypatch.setattr(sync, "JOIN_LOCK_TIMEOUT_SECONDS", 0.05)
        with runtime._join_guard(space_id) as held:  # noqa: SLF001 - another join is running
            assert held
            yield lambda: member.fs.join(space_id)
        return
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 0.2)
    session = runtime._session  # noqa: SLF001
    original = session.query

    def query(key: str, payload: bytes, **options: Any) -> Any:
        if "/sync/" not in key:
            return original(key, payload, **options)
        return [SimpleNamespace(payload=ANSWERS[request.param](json.loads(payload)))]

    monkeypatch.setattr(session, "query", query)
    yield lambda: member.fs.join(space_id)


class _Requester:
    """The mailbox part of a request, already answered: only the join is left."""

    def __init__(self, *, join: Callable[[str], dict], **_ports: Any) -> None:
        self._join = join

    def request(self, _address: str) -> dict:
        return self._join("link")

    def accept_invitation(self, _link: str, *, wait: object) -> dict:
        return self._join("link")


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path) -> SimpleNamespace:
    monkeypatch.setattr(org_mailbox, "MailboxRequester", _Requester)
    app = SimpleNamespace(
        stop_event=Event(), network_isolated=False, mobe_home=tmp_path, _log=lambda *_a, **_k: None,
        _forwarding_supervisor=SimpleNamespace(derive_client_key=None, mailbox_open=None),
    )
    port = object.__new__(org_mailbox.OrgRequestAdmission)
    port.app = app
    monkeypatch.setattr(port, "principal", lambda: None, raising=False)
    monkeypatch.setattr(port, "_request_mailbox", lambda _bound: None, raising=False)
    app.org_request_admission = port
    return app


REASONS = {
    "unavailable": "unavailable", "not-a-member": "not-a-member",
    "invalid-argument": "invalid-argument", "lock-timeout": "unavailable",
}


@pytest.mark.parametrize("failing_join", REASONS, indirect=True)
@pytest.mark.parametrize("route", ["org.join", "org.join by account invitation", "org.request"])
def test_an_org_join_names_the_reason(app, monkeypatch, failing_join, route: str, request) -> None:
    monkeypatch.setattr(ipc, "_join_and_settle", lambda _app, _link: failing_join())
    monkeypatch.setattr(invitations, "is_account_invitation", lambda link: link == "account")
    binding = METHOD_REGISTRY.get(route.split()[0])
    assert binding is not None
    params = {"address": "address"} if route == "org.request" else {"link": "account" if "account" in route else "link"}
    with pytest.raises(DaemonRequestError) as refused:
        binding.handler(app, params, trusted_message_origin=None)
    METHOD_REGISTRY._check_declared_error(binding, refused.value)  # noqa: SLF001 - as invoke does
    reason = request.node.callspec.params["failing_join"]
    assert refused.value.code == REASONS[reason]
    if reason == "lock-timeout":
        assert refused.value.data["budgetSeconds"] == 0.05
    if reason == "unavailable":
        assert refused.value.data["reason"] == "holder-not-ready"


@pytest.mark.parametrize(
    ("method", "params"),
    [
        pytest.param("org.join", {"link": "link"}, id="ordinary-link"),
        pytest.param("org.join", {"link": "account"}, id="account-invitation"),
        pytest.param("org.request", {"address": "mobe-org:v2:address"}, id="membership-request"),
    ],
)
def test_join_preserves_authority_unreachable_without_data(app, monkeypatch, method, params) -> None:
    def fail_join(_app, _link):
        raise OrgNetworkError(
            "AUTHORITY_UNREACHABLE", "authority did not respond", details={"phase": "redeem"},
        )

    monkeypatch.setattr(ipc, "_join_and_settle", fail_join)
    monkeypatch.setattr(invitations, "is_account_invitation", lambda link: link == "account")
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, method, params)
    assert refused.value.code == "AUTHORITY_UNREACHABLE"
    assert refused.value.data is None


@pytest.mark.parametrize("failing_join", REASONS, indirect=True)
def test_an_orgfs_join_names_the_reason(failing_join, request) -> None:
    binding = METHOD_REGISTRY.get("orgfs.join")
    assert binding is not None

    def handle(_method: str, _params: dict, *, trusted_origin: str | None) -> dict:
        assert trusted_origin is None
        return failing_join()

    with pytest.raises((DaemonRequestError, OrgFsError)) as refused:
        binding.handler(SimpleNamespace(dispatch_orgfs=handle), {}, trusted_message_origin=None)
    details = getattr(refused.value, "details", None) or getattr(refused.value, "data", None)
    error = DaemonRequestError(refused.value.code, str(refused.value), details)
    METHOD_REGISTRY._check_declared_error(binding, error)  # noqa: SLF001 - as invoke does
    reason = REASONS[request.node.callspec.params["failing_join"]]
    assert error.code == {"invalid-argument": "INVALID_ARGUMENT"}.get(reason, reason)
