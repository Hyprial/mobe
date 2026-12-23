"""ACL-space IPC admission: reads pass; mutations stop at the entry gate.

Lifecycle/membership methods keep the flat external-mutation refusal on
every node.  Content writes on the owner node go through the entry gate:
the owner's terminal passes, a granted agent passes until revoked/expired,
and everything else is denied with ``ORG_ACL_WRITE_DENIED``.

Decisions:
- S9-A: agents come online only as daemon-launched members, whose runtime
  is the daemon's own harness spec.  The register-time self-reported
  user-proxy runtime test went with the legacy session methods.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.runtime.ports import TailnetError
from mobe.core.app.application.messaging.orgfs_bridge import (
    _ORG_ACL_CONTENT_WRITE_METHODS,
    _ORGFS_MUTATING_METHODS,
    _ORGFS_READ_METHODS,
)
from mobe.core.edge.api.ipc.router import _IPC_STATS_METHODS
from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_acl_grant,
    ipc_org_acl_revoke,
    ipc_org_create,
    ipc_org_invite,
    ipc_org_remove,
)
from mobe.core.domain.cells.kinds.org.network.state import add_org_acl_grant
from mobe.identity import ORG_META_DOC, decode_invite
from mobe.core.domain.cells.kinds.user.device import DeviceRecord, address_path, write_device_record
from tests.daemon.org.network.uuid_claim.support import FakeOrgRegistryBackend
from tests.support.members import bring_member_online
from tests.support.tailnet_membership import FakeMembershipSidecar, confirm_ipc_removal, key
from mobe.kernel import DaemonRequestError, ipc_errors
from mobe.core.app.daemon_wiring import (
    daemon_dependencies as _deep_module_daemon_dependencies,
)
from tests.support.org_keys import create_params, org_key

OWNER = "owner@example.com"
OPERATOR = {"from": f"user:{OWNER}"}
AGENT_NAME = "worker"
AGENT_SESSION = "session-worker"


class _FakeTransport:
    def close(self) -> None:
        return None


class _WorkerRefs:
    """The harness authority's worker session-ref projection, minimal."""

    def __init__(self, refs: dict[tuple[str, str], str]) -> None:
        self._refs = refs

    def projected_worker_session_refs(self) -> dict[tuple[str, str], str]:
        return dict(self._refs)


@pytest.fixture
def application(tmp_path, monkeypatch):
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-a",
        mobe_home=tmp_path / "home",
        owner=OWNER,
        **_deep_module_daemon_dependencies(),
    )
    app._org_registry_claim_port = FakeOrgRegistryBackend()
    app._transport = _FakeTransport()  # type: ignore[assignment]
    # Org creation now initializes sidecar membership before upper-layer ACL work.
    # Keep all local management gates real; no upper-layer trust bypass is used.
    app._forwarding_supervisor = FakeMembershipSidecar(owner=OWNER, now_ms=None)
    monkeypatch.setattr(app, "_start_forwarding_supervisor", lambda: None)
    monkeypatch.setattr(app, "_reconcile_forwarding_endpoints", lambda: None)
    monkeypatch.setattr(app, "_request_forwarding_reconcile", lambda reason, **fields: True)
    monkeypatch.setattr(app, "_await_forwarding_reconcile", lambda reason, **fields: None)
    write_device_record(app.mobe_home, DeviceRecord(
        device_id="node-a", owner=OWNER,
        server_public=key("server-node-a"), client_public=key("client-node-a"),
    ))
    address_path(app.mobe_home).write_text("tcp://10.0.0.9:7447#ipc-psk")
    yield app
    app._forwarding_supervisor = None  # In-memory fixture has no process to close.
    app._close()
    app._close_home_lease()


def _acl_space_id(application) -> str:
    return ipc_org_create(application, create_params(org_key("acme")))["aclSpaceId"]


def _prime_agent_dependencies(application) -> None:
    """The minimal fakes ``agent.create`` and the member session fence need."""

    if application._inbox is None:
        from tests.daemon.routing.test_route_outbound import FakeInbox

        application._inbox = FakeInbox()
    if application._harnesses is None:
        application._harnesses = _WorkerRefs({})  # type: ignore[assignment]
    if application._presence is None:
        application._presence = object()  # type: ignore[assignment]


def _register_agent_session(application, name: str, session_ref: str) -> None:
    """Put ``name`` online as a member."""

    _prime_agent_dependencies(application)
    application.handle("agent.create", {"name": name})
    cwd = application.mobe_home.parent / "repo"
    cwd.mkdir(parents=True, exist_ok=True)
    bring_member_online(application, name, session_ref, cwd=cwd, create=False)


def _write(application, space_id: str, caller: dict[str, str], **extra):
    return application.dispatch_orgfs(
        "orgfs.write",
        {
            "spaceId": space_id,
            "path": "policy/role-grants.json",
            "text": "{}",
            **caller,
        },
        **extra,
    )


def _actor_uri(application, name: str) -> str:
    """The official (id-form) address of the registered agent ``name``."""

    agent = application.agents.require(name)
    assert agent.uri == f"agent:{OWNER}:node-a:{agent.agent_id}"
    return agent.uri


def test_every_orgfs_router_method_is_classified() -> None:
    routed = {method for method in _IPC_STATS_METHODS if method.startswith("orgfs.")}
    assert _ORGFS_MUTATING_METHODS.isdisjoint(_ORGFS_READ_METHODS)
    assert _ORGFS_MUTATING_METHODS | _ORGFS_READ_METHODS == routed
    assert _ORG_ACL_CONTENT_WRITE_METHODS < _ORGFS_MUTATING_METHODS


def test_org_ipc_create_is_the_internal_acl_creation_path(application) -> None:
    created = ipc_org_create(application, create_params(org_key("acme")))
    assert created["aclSpaceId"]
    assert application.dispatch_orgfs(
        "orgfs.read",
        {
            "spaceId": created["aclSpaceId"],
            "path": "policy/role-grants.json",
        },
    )["text"]


@pytest.mark.parametrize(
    "method,params",
    [
        ("orgfs.invite", {"user": "user:bob@example.com", "mode": "rw"}),
        ("orgfs.remove_member", {"user": "user:bob@example.com"}),
    ],
)
def test_acl_lifecycle_mutations_stay_internal_even_for_the_operator(
    application, method: str, params: dict[str, object]
) -> None:
    acl_space_id = _acl_space_id(application)
    with pytest.raises(DaemonRequestError) as raised:
        application.dispatch_orgfs(
            method, {"spaceId": acl_space_id, **OPERATOR, **params}
        )
    assert raised.value.code == ipc_errors.ORGFS_ACL_SPACE_EXTERNAL_MUTATION


def test_external_acl_space_creation_is_rejected(application) -> None:
    with pytest.raises(DaemonRequestError) as raised:
        application.dispatch_orgfs(
            "orgfs.create", {"name": org_key("acme") + "-acl", **OPERATOR}
        )
    assert raised.value.code == ipc_errors.ORGFS_ACL_SPACE_EXTERNAL_MUTATION


def test_owner_terminal_writes_the_acl_space(application) -> None:
    acl_space_id = _acl_space_id(application)
    written = _write(application, acl_space_id, OPERATOR)
    assert written["path"] == "policy/role-grants.json"


def test_unauthenticated_write_is_denied(application) -> None:
    acl_space_id = _acl_space_id(application)
    with pytest.raises(DaemonRequestError) as raised:
        _write(application, acl_space_id, {})
    assert raised.value.code == ipc_errors.ORG_ACL_WRITE_DENIED
    assert raised.value.data["reason"] == "caller-not-authenticated"


def test_agent_session_write_is_denied(application) -> None:
    acl_space_id = _acl_space_id(application)
    _register_agent_session(application, AGENT_NAME, AGENT_SESSION)
    with pytest.raises(DaemonRequestError) as raised:
        _write(
            application,
            acl_space_id,
            {"from": AGENT_NAME, "sessionRef": AGENT_SESSION},
        )
    assert raised.value.code == ipc_errors.ORG_ACL_WRITE_DENIED
    assert raised.value.data["reason"] == "not-granted"
    assert raised.value.data["caller"] == _actor_uri(application, AGENT_NAME)


def test_granted_agent_writes_until_revoked(application) -> None:
    acl_space_id = _acl_space_id(application)
    _register_agent_session(application, AGENT_NAME, AGENT_SESSION)
    caller = {"from": AGENT_NAME, "sessionRef": AGENT_SESSION}

    granted = ipc_org_acl_grant(
        application, {**OPERATOR, "org": org_key("acme"), "agent": AGENT_NAME}
    )
    assert granted["agent"] == _actor_uri(application, AGENT_NAME)
    assert _write(application, acl_space_id, caller)["path"]

    revoked = ipc_org_acl_revoke(
        application, {**OPERATOR, "org": org_key("acme"), "agent": AGENT_NAME}
    )
    assert revoked["revoked"] is True
    with pytest.raises(DaemonRequestError) as raised:
        _write(application, acl_space_id, caller)
    assert raised.value.code == ipc_errors.ORG_ACL_WRITE_DENIED


def test_expired_grant_no_longer_admits(application) -> None:
    acl_space_id = _acl_space_id(application)
    _register_agent_session(application, AGENT_NAME, AGENT_SESSION)
    add_org_acl_grant(
        application.mobe_home,
        org_key("acme"),
        _actor_uri(application, AGENT_NAME),
        granted_at_ms=1,
        until_ms=2,  # long past
    )
    with pytest.raises(DaemonRequestError) as raised:
        _write(
            application,
            acl_space_id,
            {"from": AGENT_NAME, "sessionRef": AGENT_SESSION},
        )
    assert raised.value.code == ipc_errors.ORG_ACL_WRITE_DENIED


def test_member_replica_keeps_the_flat_external_mutation_refusal(
    application, tmp_path
) -> None:
    """The gate exists only on the owner node: a replica whose space owner is
    someone else refuses every mutation, operator included."""

    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime

    foreign = OrgFsRuntime(
        tmp_path / "foreign-state",
        node_id="node-a",
        author="user:someone-else@example.com",
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    application._orgfs_runtime = foreign  # type: ignore[assignment]
    space = foreign.facade.create_space(org_key("acme") + "-acl")
    with pytest.raises(DaemonRequestError) as raised:
        _write(application, space.space_id, OPERATOR)
    assert raised.value.code == ipc_errors.ORGFS_ACL_SPACE_EXTERNAL_MUTATION


def test_directory_org_document_is_not_treated_as_the_acl_binding(application) -> None:
    created = ipc_org_create(application, create_params(org_key("acme")))
    written = application.dispatch_orgfs(
        "orgfs.write",
        {
            "spaceId": created["spaceId"],
            "path": ORG_META_DOC,
            "text": '{"aclSpaceId":"untrusted"}',
        },
    )
    assert written["path"] == ORG_META_DOC


# -- org.acl.* custody --------------------------------------------------------


def test_grant_requires_the_owner_terminal(application) -> None:
    _acl_space_id(application)
    _register_agent_session(application, AGENT_NAME, AGENT_SESSION)
    with pytest.raises(DaemonRequestError) as raised:
        ipc_org_acl_grant(
            application,
            {
                "from": AGENT_NAME,
                "sessionRef": AGENT_SESSION,
                "org": org_key("acme"),
                "agent": AGENT_NAME,
            },
        )
    assert raised.value.code == ipc_errors.ORG_ACL_GRANT_FORBIDDEN


def test_grant_refuses_an_agent_nobody_registered(application) -> None:
    _acl_space_id(application)
    with pytest.raises(DaemonRequestError) as raised:
        ipc_org_acl_grant(
            application, {**OPERATOR, "org": org_key("acme"), "agent": "stranger"}
        )
    assert raised.value.code == ipc_errors.ORG_ACL_GRANT_NOT_OWNED


def test_grant_refuses_a_foreign_agent_uri(application) -> None:
    _acl_space_id(application)
    with pytest.raises(DaemonRequestError) as raised:
        ipc_org_acl_grant(
            application,
            {
                **OPERATOR,
                "org": org_key("acme"),
                "agent": "agent:someone-else@example.com:node-b:worker",
            },
        )
    assert raised.value.code == ipc_errors.ORG_ACL_GRANT_NOT_OWNED


def test_grant_refuses_an_unknown_org(application) -> None:
    with pytest.raises(DaemonRequestError) as raised:
        ipc_org_acl_grant(
            application, {**OPERATOR, "org": org_key("nowhere"), "agent": AGENT_NAME}
        )
    assert raised.value.code == "unknown-space"


def test_grant_until_must_be_in_the_future(application) -> None:
    _acl_space_id(application)
    _prime_agent_dependencies(application)
    application.handle("agent.create", {"name": AGENT_NAME})
    with pytest.raises(DaemonRequestError) as raised:
        ipc_org_acl_grant(
            application,
            {**OPERATOR, "org": org_key("acme"), "agent": AGENT_NAME, "untilMs": 2},
        )
    assert raised.value.code == ipc_errors.INVALID_ARGUMENT


def test_revoke_without_a_grant_reports_revoked_false(application) -> None:
    _acl_space_id(application)
    _prime_agent_dependencies(application)
    application.handle("agent.create", {"name": AGENT_NAME})
    result = ipc_org_acl_revoke(
        application, {**OPERATOR, "org": org_key("acme"), "agent": AGENT_NAME}
    )
    assert result == {
        "org": org_key("acme"),
        "agent": _actor_uri(application, AGENT_NAME),
        "revoked": False,
    }


_ORG_MEMBERSHIP_PRIMITIVES = [
    ("orgfs.invite", {"user": "user:bob@example.com", "mode": "rw"}, "org.invite"),
    ("orgfs.remove_member", {"user": "user:bob@example.com"}, "org.remove"),
]


def _org_directory_space_id(application, org: str, parent: str | None = None) -> str:
    params: dict[str, object] = {"org": org}
    if parent is not None:
        params["parent"] = parent
    return ipc_org_create(application, create_params(org, parent))["spaceId"]


@pytest.mark.parametrize("method,params,replacement", _ORG_MEMBERSHIP_PRIMITIVES)
@pytest.mark.parametrize("parent", [None, org_key("acme")])
def test_org_directory_membership_goes_through_the_org_layer(
    application, method: str, params: dict[str, object], replacement: str, parent
) -> None:
    if parent is not None:
        _org_directory_space_id(application, parent)
    org = org_key("acme") if parent is None else org_key("acme-dev")
    space_id = _org_directory_space_id(application, org, parent)
    before = application.dispatch_orgfs(
        "orgfs.members", {"spaceId": space_id, **OPERATOR}
    )
    with pytest.raises(DaemonRequestError) as raised:
        application.dispatch_orgfs(method, {"spaceId": space_id, **OPERATOR, **params})
    assert raised.value.code == ipc_errors.ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG
    assert raised.value.data == {"method": method, "org": org, "use": replacement}
    assert application.dispatch_orgfs(
        "orgfs.members", {"spaceId": space_id, **OPERATOR}
    ) == before


def test_personal_space_membership_primitives_still_work(application) -> None:
    space_id = application.dispatch_orgfs(
        "orgfs.create", {"name": "notes", **OPERATOR}
    )["space_id"]
    member = application.dispatch_orgfs(
        "orgfs.invite",
        {"spaceId": space_id, "user": "user:bob@example.com", "mode": "ro", **OPERATOR},
    )
    assert member["user"] == "user:bob@example.com"
    assert application.dispatch_orgfs(
        "orgfs.remove_member",
        {"spaceId": space_id, "user": "user:bob@example.com", **OPERATOR},
    ) == {"ok": True}


def _member_users(application, space_id: str) -> set[str]:
    members = application.dispatch_orgfs(
        "orgfs.members", {"spaceId": space_id, **OPERATOR}
    )["members"]
    return {member["user"] for member in members}


def test_org_layer_still_changes_org_directory_members(application) -> None:
    space_id = _org_directory_space_id(application, org_key("acme"))
    bob = "user:bob@example.com"
    authority = application._forwarding_supervisor
    authority.grant_spaces_on_redeem(application._require_orgfs_runtime().facade)
    issued = ipc_org_invite(application, {"org": org_key("acme")})
    assert bob not in _member_users(application, space_id)
    peer = authority.for_device(bob.removeprefix("user:"), "node-b")
    peer.membership_request("invite-redeem", {
        "operationId": "bob-redeem", "invite": decode_invite(issued["link"]).tailnet,
    })
    assert bob in _member_users(application, space_id)
    with pytest.raises(DaemonRequestError) as raised:
        application.dispatch_orgfs(
            "orgfs.remove_member", {"spaceId": space_id, "user": bob, **OPERATOR}
        )
    assert raised.value.code == ipc_errors.ORGFS_ORG_SPACE_MEMBERSHIP_VIA_ORG
    assert bob in _member_users(application, space_id)
    removed = confirm_ipc_removal(
        ipc_org_remove, application, {"org": org_key("acme"), "user": bob, **OPERATOR}
    )
    assert removed["phase"] == "complete"
    assert bob not in _member_users(application, space_id)


@pytest.mark.parametrize("case", ["verified", "absent", "other-org", "stale", "revoked", "collision", "invalid"])
def test_org_member_uid_only_for_one_verified_current_seat(application, monkeypatch, case):
    space = _org_directory_space_id(application, org_key("seat"))
    params = {"spaceId": space, **OPERATOR}
    before = application.dispatch_orgfs("orgfs.members", params)["members"]
    row, = before
    assert "uidRef" not in row
    uid = "u.ou_" + "b" * 32
    revision = "a" * 64
    device = {
        "uid": "bad" if case == "invalid" else uid, "deviceId": "d." + "a" * 32,
        "addedAt": "previous" if case == "stale" else row["added_at"],
        "state": "revoked" if case == "revoked" else "active",
        "owner": "display-only", "revision": revision,
    }
    members = [] if case == "absent" else [device]
    if case == "collision":
        members.append({**device, "uid": "u.ou_" + "c" * 32, "deviceId": "d." + "c" * 32})

    def roster(network, requested):
        assert (network, requested) == (space, space)
        return {
            "spaceId": "other" if case == "other-org" else space,
            "tailnetId": network, "tailnetRevision": 12, "revision": revision,
            "members": members,
        }

    monkeypatch.setattr(application, "_dm_roster", roster, raising=False)
    result = application.dispatch_orgfs("orgfs.members", params)["members"]
    assert result == ([{**row, "uidRef": uid}] if case == "verified" else before)
    assert application._orgfs_json(application._require_orgfs_runtime().facade.members(space)) == before


@pytest.mark.parametrize("code", [
    "AUTHORITY_UNREACHABLE", "MEMBERSHIP_LEASE_EXPIRED", "MEMBERSHIP_SIDECAR_TIMEOUT",
    "MEMBER_REVOKED", "ROSTER_ROLLBACK", "private-detail",
])
def test_member_identity_failure_preserves_rows_and_filters_diagnostics(application, monkeypatch, code):
    space = _org_directory_space_id(application, org_key("identity"))
    rows = application._orgfs_json(application._require_orgfs_runtime().facade.members(space))

    def offline(network, requested):
        assert network == requested == space
        raise TailnetError("sensitive message", code=code, details={"secret": "sensitive data"})

    monkeypatch.setattr(application, "_dm_roster", offline, raising=False)
    result = application.dispatch_orgfs("orgfs.members", {"spaceId": space, **OPERATOR})
    expected = "ROSTER_UNAVAILABLE" if code == "private-detail" else code
    assert result == {"members": rows, "identityError": expected}
