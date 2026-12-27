"""Red-green tests for P2 BetterAuth mailbox org policy, public address, recovery, and IPC."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import json
from pathlib import Path
from unittest.mock import Mock
import threading
from typing import Any

import pytest

from mobe.core.app.composition.actors import ActorHostRegistry
from mobe.core.domain.cells.kinds.user.interface import LocalMailbox, MailboxCapabilityMissing
from mobe.core.domain.cells.kinds.org import interface as org_interface
from mobe.core.domain.cells.kinds.org.cell_actor.registry import close_org_cell_actors
from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc
from mobe.core.domain.cells.kinds.org.network.request import address as address_codec
from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_address, ipc_org_request_policy_set
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceDiagnostics
from mobe.core.domain.cells.kinds.org.network.request import (
    ADDRESS_V2_SCHEME,
    MailboxClosed,
    MailboxCreated,
    MailboxReplyReceipt,
    MailboxRequestPage,
    OrgAddressV2,
    RequestMailboxPorts,
    decode_address_v2,
    encode_address_v2,
    org_accept_requests,
    read_accept_requests,
    read_private_mailbox,
    write_private_mailbox,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from tests.support.org_keys.service import make_org_network_service
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.identity import (
    CasbinOrgPolicy,
    DeviceRecord,
    ORG_META_DOC,
    ROLE_ADMIN,
    ROLE_OWNER,
    default_role_grants_document,
    role_grants_from_document,
    write_device_record,
)
from mobe.kernel import DaemonRequestError, ipc_errors, secure_private_directory
from tests.daemon.orgfs.contracts.support.network import FakeNetwork
from tests.support.tailnet_membership import (
    FakeMembershipSidecar,
    key,
    make_tailnet_service,
    member,
)
from tests.support.identity.cell_runtime import CellRuntimeApp

OWNER = "owner@example"
MEMBER = "member@example"
ADMIN = "admin@example"
ORG = "group-acme"
ISSUER = "https://auth.example.com"
ORG_ID_V2 = "123e4567-e89b-42d3-a456-426614174000"
ISSUER_V2 = "https://issuer.example.invalid"
MAILBOX_ID_V2 = "mbx-d1-cross-language"
AUTHORITY_V2 = "nodekey:000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
CANONICAL_JSON_V2 = (
    '{"authorityServerPublic":"nodekey:000102030405060708090a0b0c0d0e0f'
    '101112131415161718191a1b1c1d1e1f","issuer":"https://issuer.example.invalid",'
    '"mailboxId":"mbx-d1-cross-language","orgId":"123e4567-e89b-42d3-a456-426614174000"}'
)
ADDRESS_V2 = (
    "mobe-org:v2:eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjAwMDEwMjAzMDQwNTA2MDcwODA5MGEw"
    "YjBjMGQwZTBmMTAxMTEyMTMxNDE1MTYxNzE4MTkxYTFiMWMxZDFlMWYiLCJpc3N1ZXIiOiJodHRwczovL2lz"
    "c3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJtYngtZDEtY3Jvc3MtbGFuZ3VhZ2UiLCJvcmdJZCI6"
    "IjEyM2U0NTY3LWU4OWItNDJkMy1hNDU2LTQyNjYxNDE3NDAwMCJ9"
)
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")


def _write_home(root: Path, sidecar: FakeMembershipSidecar) -> Path:
    secure_private_directory(root / "state", create=True)
    write_device_record(
        root,
        DeviceRecord(
            device_id=sidecar.local["deviceId"],
            owner=sidecar.local["owner"],
            server_public=sidecar.local["serverPublic"],
            client_public=sidecar.local["masterPublic"],
        ),
    )
    return root


class _FakeMailboxPort:
    def __init__(
        self,
        *,
        issuer: str = ISSUER,
        on_create: Any = None,
        on_close: Any = None,
        on_lookup: Any = None,
    ) -> None:
        self._issuer = issuer
        self._on_create = on_create
        self._on_close = on_close
        self._on_lookup = on_lookup
        self.created_calls: list[dict[str, Any]] = []
        self.closed_calls: list[dict[str, Any]] = []
        self._by_org_id: dict[str, MailboxCreated] = {}
        self._private_caps: dict[str, str] = {}

    def create_mailbox(self, org_id: str, *, timeout: float | None = None) -> MailboxCreated:
        if self._on_create is not None:
            self._on_create()
        assert not org_id.startswith("group-"), "org name must never be sent to create_mailbox"
        idx = len(self.created_calls) + 1
        created = MailboxCreated(
            mailbox_id=f"mbx-{idx}",
            issuer=self._issuer,
            created_at_ms=1_791_028_800_000,
        )
        self._by_org_id[org_id] = created
        self._private_caps[created.mailbox_id] = f"cap-hidden-{idx}"
        self.created_calls.append({"org_id": org_id, "timeout": timeout, "created": created})
        return created

    def lookup_mailbox_for_org(self, org_id: str) -> MailboxCreated | None:
        if self._on_lookup is not None:
            self._on_lookup()
        return self._by_org_id.get(org_id)

    def local_mailboxes(self) -> tuple[LocalMailbox, ...]:
        return tuple(
            LocalMailbox(org_id, row.mailbox_id, row.created_at_ms or 0) for org_id, row in self._by_org_id.items()
        )

    def list_requests(
        self, mailbox_id: str, *, cursor: str | None = None, limit: int | None = None, timeout: float | None = None
    ) -> MailboxRequestPage:
        if mailbox_id not in {row.mailbox_id for row in self._by_org_id.values()}:
            raise MailboxCapabilityMissing("capability-missing")
        return MailboxRequestPage(items=(), next_cursor=cursor)

    def reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None = None,
        error_code: str | None = None,
        retry_after_ms: int | None = None,
        timeout: float | None = None,
    ) -> MailboxReplyReceipt:
        return MailboxReplyReceipt(mailbox_id=mailbox_id, request_id=request_id, status="replied")

    def close_mailbox(self, mailbox_id: str, *, timeout: float | None = None) -> MailboxClosed:
        if self._on_close is not None:
            self._on_close()
        self.closed_calls.append({"mailbox_id": mailbox_id, "timeout": timeout})
        self._private_caps.pop(mailbox_id, None)
        for oid, rec in list(self._by_org_id.items()):
            if rec.mailbox_id == mailbox_id:
                del self._by_org_id[oid]
        return MailboxClosed(mailbox_id=mailbox_id, closed=True)


class _UnusedPort:
    def verify_request(self, *_a: Any, **_k: Any) -> Any:
        raise AssertionError("verify_request must not be called")

    def issue_and_encrypt(self, *_a: Any, **_k: Any) -> Any:
        raise AssertionError("issue_and_encrypt must not be called")


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).rstrip(b"=").decode("ascii")


def test_retired_ipc_entry_points_and_private_membership_capability_are_absent() -> None:
    assert not hasattr(org_interface, "ipc_org_address")
    assert not hasattr(org_interface, "ipc_org_request_policy_set")
    assert not hasattr(org_interface, "ipc_org_request")
    assert not hasattr(MailboxCreated, "capability")


def test_public_address_v2_canonical_cross_language_vector_and_input_boundary() -> None:
    addr = address_codec.OrgAddressV2(
        org_id=ORG_ID_V2,
        issuer=ISSUER_V2 + "/",
        mailbox_id=MAILBOX_ID_V2,
        authority_server_public=AUTHORITY_V2,
    )
    encoded = address_codec.encode_address_v2(addr)
    assert address_codec.ADDRESS_V2_SCHEME == "mobe-org:v2:"
    assert encoded == ADDRESS_V2
    assert "=" not in encoded

    body = encoded.removeprefix(address_codec.ADDRESS_V2_SCHEME)
    payload = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8")
    assert payload == CANONICAL_JSON_V2

    expected = address_codec.OrgAddressV2(
        org_id=ORG_ID_V2,
        issuer=ISSUER_V2,
        mailbox_id=MAILBOX_ID_V2,
        authority_server_public=AUTHORITY_V2,
    )
    assert address_codec.decode_address_v2(encoded) == expected
    assert address_codec.encode_address_v2(address_codec.decode_address_v2(encoded)) == encoded
    assert address_codec.decode_operator_address_v2(f" '{encoded}' \n") == expected
    for decorated in (f" {encoded}\n", f'"{encoded}"', f"'{encoded}'"):
        with pytest.raises(ValueError):
            address_codec.decode_address_v2(decorated)
    with pytest.raises(ValueError):
        address_codec.decode_operator_address_v2(f'"{encoded}')


def test_public_address_v2_rejects_invalid_immutable_or_noncanonical_wires() -> None:
    valid = {
        "orgId": ORG_ID_V2,
        "issuer": ISSUER_V2,
        "mailboxId": MAILBOX_ID_V2,
        "authorityServerPublic": AUTHORITY_V2,
    }
    bad_records = (
        valid | {"orgId": ORG_ID_V2.upper()},
        valid | {"orgId": ORG_ID_V2.replace("-", "")},
        valid | {"orgId": "123e4567-e89b-12d3-a456-426614174000"},
        valid | {"orgId": "123e4567-e89b-42d3-2456-426614174000"},
        {"org": ORG, "issuer": ISSUER_V2, "mailboxId": MAILBOX_ID_V2, "authorityServerPublic": AUTHORITY_V2},
        valid | {"tailnetId": ORG_ID_V2},
        valid | {"endpoint": "192.0.2.1:7447"},
        valid | {"psk": "synthetic"},
        valid | {"authorityServerPublic": "bad-key"},
        valid | {"authorityServerPublic": "nodekey:" + "0" * 64},
        valid | {"issuer": "http://issuer.example.invalid"},
        valid | {"mailboxId": "bad space"},
    )
    for record in bad_records:
        payload = json.dumps(record, sort_keys=True, separators=(",", ":"))
        with pytest.raises(ValueError):
            address_codec.decode_address_v2(address_codec.ADDRESS_V2_SCHEME + _b64url(payload))

    body = ADDRESS_V2.removeprefix(address_codec.ADDRESS_V2_SCHEME)
    duplicate = CANONICAL_JSON_V2[:-1] + f',"orgId":"{ORG_ID_V2}"}}'
    legacy_record = {key: value for key, value in valid.items() if key != "orgId"} | {"org": ORG}
    legacy = "mobe-org:v1:" + _b64url(json.dumps(legacy_record, sort_keys=True, separators=(",", ":")))
    bad_wires = (
        None,
        "",
        legacy,
        address_codec.ADDRESS_V2_SCHEME,
        ADDRESS_V2 + "=",
        address_codec.ADDRESS_V2_SCHEME + body + "!",
        address_codec.ADDRESS_V2_SCHEME + _b64url("not JSON"),
        address_codec.ADDRESS_V2_SCHEME + _b64url(json.dumps(valid)),
        address_codec.ADDRESS_V2_SCHEME + _b64url(duplicate),
    )
    for wire in bad_wires:
        with pytest.raises(ValueError):
            address_codec.decode_address_v2(wire)


def test_policy_lifecycle_uncommitted_create_recovery_authz_and_zero_secret_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = FakeNetwork()
    authority = FakeMembershipSidecar(owner=OWNER, device_id="node-owner", now_ms=None)
    logs: list[tuple[str, str, str, dict[str, Any]]] = []
    policy_events: list[tuple[str, str, bool]] = []
    in_actor_turn = {"active": False}
    port_in_turn: list[bool] = []
    lookup_in_turn: list[bool] = []
    sidecar_in_turn: list[tuple[str, bool]] = []
    store_lock_in_turn: list[bool] = []
    notify_in_turn: list[bool] = []

    def tracked_membership_request(op: str, params: dict[str, Any]) -> dict[str, Any]:
        sidecar_in_turn.append((op, in_actor_turn["active"]))
        return authority.membership_request(op, params)

    def tracked_policy_changed(org_name: str, sid: str, accept: bool) -> None:
        notify_in_turn.append(in_actor_turn["active"])
        policy_events.append((org_name, sid, accept))

    from types import SimpleNamespace

    from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission

    mailbox_port = _FakeMailboxPort(
        on_create=lambda: port_in_turn.append(in_actor_turn["active"]),
        on_close=lambda: port_in_turn.append(in_actor_turn["active"]),
        on_lookup=lambda: lookup_in_turn.append(in_actor_turn["active"]),
    )
    admission = OrgRequestAdmission(SimpleNamespace(mobe_home=tmp_path), lambda *_: mailbox_port, None)
    ports = RequestMailboxPorts(
        mailbox=admission.authority_ports.mailbox,
        verifier=_UnusedPort(),
        issuer=_UnusedPort(),
        deployed_issuer=lambda: ISSUER,
    )

    owner_home = _write_home(tmp_path / "owner-home", authority)
    actor_hosts = ActorHostRegistry()
    owner_rt = OrgFsRuntime(
        tmp_path / "owner-state",
        node_id="node-owner",
        author=f"user:{OWNER}",
        actor_host=actor_hosts.host_for("orgfs"),
    )
    owner_rt.bind_transport(
        network.add_node("node-owner"),
        supplier_online=network.online_for("node-owner"),
        holder_candidates=lambda: network.peers_of("node-owner"),
        observe_supplier_online=network.observe_for("node-owner"),
    )
    owner_svc = make_org_network_service(
        fs=owner_rt.facade,
        home=owner_home,
        node_id="node-owner",
        owner=OWNER,
        invalid_devices=InvalidDeviceDiagnostics(),
        map_peer=lambda _p, _a: 41000,
        read_own_address=lambda: authority.local["address"],
        tailnet=make_tailnet_service(
            owner_home,
            rpc=tracked_membership_request,
            own_address=lambda: authority.local["address"],
        ),
        request_mailbox_ports=ports,
        deployed_issuer=lambda: ISSUER,
        on_request_policy_changed=tracked_policy_changed,
        logger=lambda lvl, area, ev, **fields: logs.append((lvl, area, ev, fields)),
        join_timeout_seconds=5.0,
        sleep=lambda _s: None,
        now=lambda: NOW,
    )
    owner_app = CellRuntimeApp(
        mobe_home=owner_home,
        owner=OWNER,
        node_id="node-owner",
        user_issuer=ISSUER,
        _actor_hosts=actor_hosts,
        _request_mailbox_ports=ports,
        _on_org_request_policy_changed=tracked_policy_changed,
        _log=lambda lvl, area, ev, **fields: logs.append((lvl, area, ev, fields)),
        _require_orgfs_runtime=lambda: owner_rt,
    )

    member_sidecar = authority.for_device(MEMBER, "node-member")
    member_home = _write_home(tmp_path / "member-home", member_sidecar)
    member_hosts = ActorHostRegistry()
    member_rt = OrgFsRuntime(
        tmp_path / "member-state",
        node_id="node-member",
        author=f"user:{MEMBER}",
        actor_host=member_hosts.host_for("orgfs"),
    )
    member_rt.bind_transport(
        network.add_node("node-member"),
        supplier_online=network.online_for("node-member"),
        holder_candidates=lambda: network.peers_of("node-member"),
        observe_supplier_online=network.observe_for("node-member"),
    )
    member_svc = make_org_network_service(
        fs=member_rt.facade,
        home=member_home,
        node_id="node-member",
        owner=MEMBER,
        invalid_devices=InvalidDeviceDiagnostics(),
        map_peer=lambda _p, _a: 41000,
        read_own_address=lambda: member_sidecar.local["address"],
        tailnet=make_tailnet_service(
            member_home,
            rpc=member_sidecar.membership_request,
            own_address=lambda: member_sidecar.local["address"],
        ),
        join_timeout_seconds=5.0,
        sleep=lambda _s: None,
        now=lambda: NOW,
    )

    try:
        created = owner_svc.create(ORG)
        space_id = created["spaceId"]
        authority.grant_spaces_on_redeem(owner_rt.facade)

        assert read_accept_requests(owner_rt.facade, space_id) is False
        assert org_accept_requests(owner_rt.facade, ORG) is False
        assert owner_svc.network(ORG)["acceptRequests"] == {ORG: False}
        assert owner_svc.network(ORG)["requestMailboxOpen"] == {ORG: False}
        with pytest.raises(OrgNetworkError) as before_err:
            owner_svc.address(ORG)
        assert before_err.value.code == "ORG_REQUESTS_CLOSED"

        monkeypatch.setattr(org_ipc, "_request_service", lambda _app: owner_svc)
        from mobe.core.domain.cells.kinds.org.cell_actor.actor import OrgCellActor

        orig_dispatch = OrgCellActor._dispatch

        def tracked_dispatch(self: Any, op: Any) -> Any:
            def wrapped() -> Any:
                in_actor_turn["active"] = True
                try:
                    return op()
                finally:
                    in_actor_turn["active"] = False

            return orig_dispatch(self, wrapped)

        monkeypatch.setattr(OrgCellActor, "_dispatch", tracked_dispatch)
        from mobe.core.domain.cells.kinds.org.network.request import policy as policy_mod

        orig_space_lock = policy_mod.mailbox_space_lock

        def tracked_space_lock(home: Path, sid: str, *, timeout: float | None = None) -> Any:
            store_lock_in_turn.append(in_actor_turn["active"])
            return orig_space_lock(home, sid, timeout=timeout)

        monkeypatch.setattr(policy_mod, "mailbox_space_lock", tracked_space_lock)
        sidecar_in_turn.clear()
        lookup_in_turn.clear()
        store_lock_in_turn.clear()
        notify_in_turn.clear()

        from mobe.core.domain.cells.kinds.user.interface import MailboxNotLoggedIn

        def expired_session(_space_id):
            raise MailboxNotLoggedIn("relogin-required")

        with monkeypatch.context() as patch:
            patch.setattr(mailbox_port, "create_mailbox", expired_session)
            with pytest.raises(DaemonRequestError) as expired:
                ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": True})
            assert expired.value.code == "IDENTITY_UNBOUND"
            assert read_accept_requests(owner_rt.facade, space_id) is False

        orig_put_meta = owner_svc._store.put_org_meta
        crash_once = {"hit": True}

        def crash_on_first_commit(org_name: str, record: dict[str, Any]) -> None:
            if crash_once["hit"]:
                crash_once["hit"] = False
                raise RuntimeError("crash-before-local-commit")
            orig_put_meta(org_name, record)

        owner_svc._store.put_org_meta = crash_on_first_commit  # type: ignore[method-assign]
        with pytest.raises(DaemonRequestError):
            ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": True})
        assert len(mailbox_port.created_calls) == 1
        assert mailbox_port.created_calls[0]["org_id"] == space_id
        assert read_accept_requests(owner_rt.facade, space_id) is False

        assert ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": True}) == {
            "org": ORG,
            "accept": True,
        }
        assert len(mailbox_port.created_calls) == 1
        assert port_in_turn == [False]
        assert lookup_in_turn and all(not active for active in lookup_in_turn)
        assert sidecar_in_turn and all(not active for _op, active in sidecar_in_turn)
        assert store_lock_in_turn and all(not active for active in store_lock_in_turn)
        assert notify_in_turn and all(not active for active in notify_in_turn)
        assert policy_events[-1] == (ORG, space_id, True)
        assert owner_svc.network(ORG)["acceptRequests"] == {ORG: True}
        assert owner_svc.network(ORG)["requestMailboxOpen"] == {ORG: True}

        public_meta = json.loads(owner_rt.facade.read_text(space_id, ORG_META_DOC)[0])
        assert public_meta["acceptRequests"] is True
        assert public_meta["requestMailbox"] == {"issuer": ISSUER, "mailboxId": "mbx-1"}
        assert "cap-hidden" not in json.dumps(public_meta)

        private_rec = read_private_mailbox(owner_home, space_id)
        assert private_rec is not None
        assert "capability" not in private_rec
        assert private_rec["mailboxId"] == "mbx-1"
        assert private_rec["state"] == "active"

        expected_addr = {
            "org": ORG,
            "issuer": ISSUER,
            "mailboxId": "mbx-1",
            "authorityServerPublic": key("server-node-owner"),
            "address": encode_address_v2(
                OrgAddressV2(space_id, ISSUER, "mbx-1", key("server-node-owner"))
            ),
        }
        assert ipc_org_address(owner_app, {"org": ORG}) == expected_addr

        link = owner_svc.invite(ORG)["link"]
        member_svc.join(link)
        assert member_svc.address(ORG) == expected_addr
        assert member_svc.network(ORG)["acceptRequests"] == {ORG: True}

        with pytest.raises(OrgNetworkError) as mem_err:
            member_svc.set_request_policy(ORG, False)
        assert mem_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        grants = role_grants_from_document(default_role_grants_document())
        admin_policy = CasbinOrgPolicy({ORG: {OWNER: ROLE_OWNER, ADMIN: ROLE_ADMIN}}, grants)
        admin_svc = make_org_network_service(
            fs=owner_rt.facade,
            home=owner_home,
            node_id="node-owner",
            owner=ADMIN,
            policy=admin_policy,
            invalid_devices=InvalidDeviceDiagnostics(),
            map_peer=lambda _p, _a: 41000,
            read_own_address=lambda: authority.local["address"],
            tailnet=make_tailnet_service(
                owner_home,
                rpc=authority.membership_request,
                own_address=lambda: authority.local["address"],
            ),
            request_mailbox_ports=ports,
            deployed_issuer=lambda: ISSUER,
            sleep=lambda _s: None,
            now=lambda: NOW,
        )
        assert admin_svc.set_request_policy(ORG, True) == {"org": ORG, "accept": True}
        assert len(mailbox_port.created_calls) == 1

        assert ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": False}) == {
            "org": ORG,
            "accept": False,
        }
        assert len(mailbox_port.closed_calls) == 0
        assert port_in_turn == [False]
        assert all(not active for active in lookup_in_turn)
        assert all(not active for _op, active in sidecar_in_turn)
        assert all(not active for active in store_lock_in_turn)
        assert all(not active for active in notify_in_turn)
        assert owner_svc.network(ORG)["acceptRequests"] == {ORG: False}
        assert owner_svc.network(ORG)["requestMailboxOpen"] == {ORG: True}
        kept_priv = read_private_mailbox(owner_home, space_id)
        assert kept_priv is not None and kept_priv["state"] == "active"
        kept_meta = json.loads(owner_rt.facade.read_text(space_id, ORG_META_DOC)[0])
        assert kept_meta["requestMailbox"] == {"issuer": ISSUER, "mailboxId": "mbx-1"}

        from mobe.core.domain.cells.kinds.org.network.request.invitations import open_invitation
        from mobe.core.domain.cells.kinds.org.network.request.operations.account_invite import issue_for_account
        from mobe.core.domain.cells.kinds.user.interface import MailboxConflict, MailboxRateLimited
        from mobe.identity import MailboxClosedError

        with pytest.raises(DaemonRequestError) as unauthenticated:
            issue_for_account(owner_app, ORG)
        assert unauthenticated.value.code == "IDENTITY_UNBOUND"
        owner_app.user_id = "test-owner-uid"
        generation = [1]
        monkeypatch.setattr("mobe.identity.read_login_generation", lambda _: generation[0])

        for failure, code, details in (
            (MailboxConflict("mailbox-limit-reached", status_code=409, remote_error="mailbox_limit_reached"),
             "ORG_MAILBOX_LIMIT_REACHED", None),
            (MailboxRateLimited(retry_after_ms=12810, remote_error="rate_limited"),
             "RATE_LIMITED", {"retryAfterMs": 12810}),
            (MailboxRateLimited(retry_after_ms=0), "RATE_LIMITED", {"retryAfterMs": 5000}),
            (MailboxRateLimited(), "RATE_LIMITED", {"retryAfterMs": 5000}),
            (MailboxConflict("request-not-pending", status_code=409, remote_error="request_not_pending"),
             "SERVICE_UNAVAILABLE", {"phase": "mailbox", "reason": "refused"}),
        ):
            with monkeypatch.context() as patch:
                refuse = Mock(side_effect=failure)
                patch.setattr(mailbox_port, "create_mailbox", refuse)
                with pytest.raises(DaemonRequestError) as denied:
                    issue_for_account(owner_app, ORG)
                assert denied.value.code == code
                assert denied.value.data == details
                assert refuse.call_count == 1
                closed = MailboxClosedError(remote_error="mailbox_closed")
                patch.setattr(mailbox_port, "list_requests", Mock(side_effect=closed))
                with pytest.raises(DaemonRequestError) as blocked:
                    ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": True})
                assert blocked.value.code == code
                assert blocked.value.data == details
                assert refuse.call_count == 2
                assert not read_accept_requests(owner_rt.facade, space_id)
                assert read_private_mailbox(owner_home, space_id) == kept_priv

        original = owner_rt.facade.read_text(space_id, ORG_META_DOC)[0]
        owner_rt.facade.write_text(space_id, ORG_META_DOC, "broken")
        with pytest.raises(DaemonRequestError) as invalid_meta:
            issue_for_account(owner_app, ORG)
        assert invalid_meta.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(mailbox_port.created_calls) == 1
        owner_rt.facade.write_text(space_id, ORG_META_DOC, original)

        def changed_session():
            generation[0] += 1

        with monkeypatch.context() as patch:
            patch.setattr(mailbox_port, "_on_create", changed_session)
            with pytest.raises(DaemonRequestError) as switched:
                issue_for_account(owner_app, ORG)
            assert switched.value.code == "IDENTITY_CONFLICT"
        restored = json.loads(original)
        del restored["state"]
        owner_rt.facade.write_text(space_id, ORG_META_DOC, json.dumps(restored))
        legacy = issue_for_account(owner_app, ORG)
        owner_rt.facade.write_text(space_id, ORG_META_DOC, original)
        from mobe.core.domain.cells.kinds.org.network.request.invitations.ledger import invitation_box
        from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY

        original_box = invitation_box(owner_home, space_id)
        for phase in (1, 2):
            with monkeypatch.context() as patch:
                read_status = owner_svc._tailnet_status

                def timeout(*args: Any, **kwargs: Any) -> Any:
                    if status.call_count == phase:
                        raise OrgNetworkError(
                            ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, "private transport detail",
                            {"operation": "membership-status", "leg": "reply", "budgetSeconds": 10},
                        )
                    return read_status(*args, **kwargs)

                status = Mock(side_effect=timeout)
                patch.setattr(owner_svc, "_tailnet_status", status)
                with pytest.raises(DaemonRequestError) as expired:
                    METHOD_REGISTRY.invoke(owner_app, "org.invite", {"org": ORG, "verifyAccount": True})
                assert expired.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
                assert expired.value.data is None
                assert "private transport detail" not in str(expired.value)
                assert status.call_count == phase
                assert invitation_box(owner_home, space_id) == original_box

        with monkeypatch.context() as patch:
            status = Mock(wraps=owner_svc._tailnet_status)
            patch.setattr(owner_svc, "_tailnet_status", status)
            phases: list[int] = []
            patch.setattr(mailbox_port, "_on_lookup", lambda: phases.append(status.call_count))
            private_invites = [
                legacy,
                METHOD_REGISTRY.invoke(owner_app, "org.invite", {"org": ORG, "verifyAccount": True}),
            ]
            assert phases == [1]
            assert status.call_count == 2
        with monkeypatch.context() as patch:
            patch.setattr("mobe.core.domain.cells.kinds.org.network.request.invitations.ledger._LIMIT", 2)
            with pytest.raises(DaemonRequestError) as full:
                METHOD_REGISTRY.invoke(owner_app, "org.invite", {"org": ORG, "verifyAccount": True})
            assert full.value.code == "RATE_LIMITED"
            assert 1000 <= full.value.data["retryAfterMs"] <= 3_600_000
        with monkeypatch.context() as patch:
            patch.setattr(mailbox_port, "list_requests", Mock(side_effect=MailboxRateLimited(retry_after_ms=1)))
            with pytest.raises(DaemonRequestError) as probed:
                METHOD_REGISTRY.invoke(owner_app, "org.invite", {"org": ORG, "verifyAccount": True})
            assert (probed.value.code, probed.value.data) == ("RATE_LIMITED", {"retryAfterMs": 1000})
        with monkeypatch.context() as patch:
            patch.setattr(owner_app, "owner", "appointed-member")
            before = invitation_box(owner_home, space_id)
            with pytest.raises(DaemonRequestError) as appointed:
                METHOD_REGISTRY.invoke(owner_app, "org.invite", {"org": ORG, "verifyAccount": True})
            assert appointed.value.code == "ORG_ACTION_NOT_AUTHORIZED"
            assert "Ask the owner" in str(appointed.value)
            assert invitation_box(owner_home, space_id) == before
        with monkeypatch.context() as patch:
            def change_authority():
                patch.setitem(authority.tailnets[space_id]["authority"], "deviceId", "node-successor")

            patch.setattr(mailbox_port, "_on_lookup", change_authority)
            with pytest.raises(DaemonRequestError) as moved:
                issue_for_account(owner_app, ORG)
            assert moved.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        left, right = [open_invitation(row["link"]) for row in private_invites]
        assert left != right and left.address == right.address
        assert left.address.org_id == space_id and left.address.mailbox_id != kept_priv["mailboxId"]
        assert len(mailbox_port.created_calls) == 2
        assert mailbox_port.created_calls[-1]["org_id"] != space_id
        assert private_invites[0]["invite"] == left.code
        assert private_invites[0]["spaceId"] == space_id
        assert private_invites[0]["command"] == f"mobe org join '{left.link}'"
        assert private_invites[0]["aclSpaceId"] == created["aclSpaceId"]
        assert read_private_mailbox(owner_home, space_id) == kept_priv
        assert owner_svc.network(ORG)["acceptRequests"] == {ORG: False}
        with pytest.raises(OrgNetworkError) as closed_address:
            owner_svc.address(ORG)
        assert closed_address.value.code == "ORG_REQUESTS_CLOSED"
        assert all(not active for active in port_in_turn + lookup_in_turn + notify_in_turn)
        assert all(not active for _op, active in sidecar_in_turn)

        assert ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": True}) == {
            "org": ORG,
            "accept": True,
        }
        public_address = owner_svc.address(ORG)
        assert public_address["mailboxId"] != left.address.mailbox_id
        assert open_invitation(issue_for_account(owner_app, ORG)["link"]).address == left.address
        assert owner_svc.address(ORG) == public_address
        table = authority.tailnets[space_id]
        successor = member(OWNER, "node-successor")
        table["members"]["node-successor"] = successor
        authority.membership_request(
            "authority-repin",
            {
                "operationId": "repin-1",
                "tailnetId": space_id,
                "expectedRevision": table["revision"],
                "confirmed": True,
                "authority": {
                    field: successor[field]
                    for field in ("owner", "deviceId", "masterPublic", "serverPublic", "address")
                }
                | {"controlPort": 7448},
            },
        )
        repinned = owner_svc.address(ORG)
        assert repinned["authorityServerPublic"] == successor["serverPublic"]
        assert decode_address_v2(repinned["address"]).authority_server_public == successor["serverPublic"]
        with pytest.raises(OrgNetworkError) as non_auth_err:
            owner_svc.set_request_policy(ORG, False)
        assert non_auth_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        with pytest.raises(DaemonRequestError) as inactive:
            issue_for_account(owner_app, ORG)
        assert inactive.value.code == "ORG_ACTION_NOT_AUTHORIZED"

        for bad_params in ({}, {"org": ORG, "accept": 1}, {"org": ORG, "accept": True, "x": 1}):
            with pytest.raises(DaemonRequestError) as bad:
                ipc_org_request_policy_set(owner_app, bad_params)
            assert bad.value.code == ipc_errors.INVALID_ARGUMENT

        unwired_svc = make_org_network_service(
            fs=owner_rt.facade,
            home=owner_home,
            node_id="node-owner",
            owner=OWNER,
            invalid_devices=InvalidDeviceDiagnostics(),
            map_peer=lambda _p, _a: 41000,
            read_own_address=lambda: authority.local["address"],
            tailnet=make_tailnet_service(
                owner_home,
                rpc=authority.membership_request,
                own_address=lambda: authority.local["address"],
            ),
            deployed_issuer=lambda: ISSUER,
            network_isolated=True,
            sleep=lambda _s: None,
            now=lambda: NOW,
        )
        with pytest.raises(OrgNetworkError) as unavail_err:
            unwired_svc.set_request_policy(ORG, True)
        assert unavail_err.value.code == ipc_errors.SERVICE_UNAVAILABLE

        for label, status_fn, expected_code in (
            ("missing-sidecar", None, "MEMBERSHIP_NOT_INITIALIZED"),
            ("missing-table", lambda _op, _p: {"tailnets": []}, "ORG_ACTION_NOT_AUTHORIZED"),
            (
                "closed-tailnet",
                lambda _op, _p: {
                    "tailnets": [
                        {
                            "tailnetId": space_id,
                            "closed": True,
                            "role": "authority",
                            "authorityDeviceId": "node-owner",
                        }
                    ]
                },
                "ORG_ACTION_NOT_AUTHORIZED",
            ),
            (
                "wrong-role",
                lambda _op, _p: {
                    "tailnets": [
                        {
                            "tailnetId": space_id,
                            "closed": False,
                            "role": "member",
                            "authorityDeviceId": "node-owner",
                        }
                    ]
                },
                "ORG_ACTION_NOT_AUTHORIZED",
            ),
        ):
            guarded_mailbox = _FakeMailboxPort()
            guarded_ports = RequestMailboxPorts(
                mailbox=guarded_mailbox,
                verifier=_UnusedPort(),
                issuer=_UnusedPort(),
                deployed_issuer=lambda: ISSUER,
            )
            guarded_svc = make_org_network_service(
                fs=owner_rt.facade,
                home=owner_home,
                node_id="node-owner",
                owner=OWNER,
                invalid_devices=InvalidDeviceDiagnostics(),
                map_peer=lambda _p, _a: 41000,
                read_own_address=lambda: authority.local["address"],
                tailnet=make_tailnet_service(
                    owner_home,
                    rpc=status_fn,
                    own_address=lambda: authority.local["address"],
                ),
                request_mailbox_ports=guarded_ports,
                deployed_issuer=lambda: ISSUER,
                sleep=lambda _s: None,
                now=lambda: NOW,
            )
            with pytest.raises(OrgNetworkError) as guard_err:
                guarded_svc.set_request_policy(ORG, True)
            assert guard_err.value.code == expected_code, label
            assert guarded_mailbox.created_calls == [], label

        serialized_logs = json.dumps(logs)
        assert "cap-hidden" not in serialized_logs
        assert ADDRESS_V2_SCHEME not in serialized_logs
        assert key("server-node-owner") not in serialized_logs
        assert successor["serverPublic"] not in serialized_logs
    finally:
        close_org_cell_actors(owner_app)
        network.forget("node-member")
        network.forget("node-owner")
        member_rt.close()
        owner_rt.close()
        member_hosts.shutdown(5.0)
        actor_hosts.shutdown(5.0)


def test_policy_operation_lock_serializes_concurrent_enable_and_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = FakeNetwork()
    authority = FakeMembershipSidecar(owner=OWNER, device_id="node-owner", now_ms=None)
    gate = {
        "block_create": False,
        "create_entered": threading.Event(),
        "create_release": threading.Event(),
        "second_create_entered": threading.Event(),
        "close_entered": threading.Event(),
        "create_count": 0,
    }

    def on_create() -> None:
        gate["create_count"] += 1
        if gate["block_create"]:
            if not gate["create_entered"].is_set():
                gate["create_entered"].set()
                assert gate["create_release"].wait(timeout=5.0)
            else:
                gate["second_create_entered"].set()

    def on_close() -> None:
        gate["close_entered"].set()

    mailbox_port = _FakeMailboxPort(on_create=on_create, on_close=on_close)
    ports = RequestMailboxPorts(
        mailbox=mailbox_port,
        verifier=_UnusedPort(),
        issuer=_UnusedPort(),
        deployed_issuer=lambda: ISSUER,
    )
    owner_home = _write_home(tmp_path / "owner-home", authority)
    actor_hosts = ActorHostRegistry()
    owner_rt = OrgFsRuntime(
        tmp_path / "owner-state",
        node_id="node-owner",
        author=f"user:{OWNER}",
        actor_host=actor_hosts.host_for("orgfs"),
    )
    owner_rt.bind_transport(
        network.add_node("node-owner"),
        supplier_online=network.online_for("node-owner"),
        holder_candidates=lambda: network.peers_of("node-owner"),
        observe_supplier_online=network.observe_for("node-owner"),
    )
    owner_svc = make_org_network_service(
        fs=owner_rt.facade,
        home=owner_home,
        node_id="node-owner",
        owner=OWNER,
        invalid_devices=InvalidDeviceDiagnostics(),
        map_peer=lambda _p, _a: 41000,
        read_own_address=lambda: authority.local["address"],
        tailnet=make_tailnet_service(
            owner_home,
            rpc=authority.membership_request,
            own_address=lambda: authority.local["address"],
        ),
        request_mailbox_ports=ports,
        deployed_issuer=lambda: ISSUER,
        join_timeout_seconds=5.0,
        sleep=lambda _s: None,
        now=lambda: NOW,
    )
    owner_app = CellRuntimeApp(
        mobe_home=owner_home,
        owner=OWNER,
        node_id="node-owner",
        user_issuer=ISSUER,
        _actor_hosts=actor_hosts,
        _request_mailbox_ports=ports,
        _require_orgfs_runtime=lambda: owner_rt,
    )
    try:
        created = owner_svc.create(ORG)
        space_id = created["spaceId"]
        monkeypatch.setattr(org_ipc, "_request_service", lambda _app: owner_svc)

        gate["block_create"] = True
        results: dict[str, Any] = {}
        errors: list[BaseException] = []

        def run_call(label: str, accept: bool) -> None:
            try:
                results[label] = ipc_org_request_policy_set(
                    owner_app, {"org": ORG, "accept": accept}
                )
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        t1 = threading.Thread(target=run_call, args=("first", True), daemon=True)
        t2 = threading.Thread(target=run_call, args=("second", True), daemon=True)
        t1.start()
        assert gate["create_entered"].wait(timeout=3.0)
        t2.start()
        assert not gate["second_create_entered"].wait(timeout=0.15)
        gate["create_release"].set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        assert not errors
        assert results["first"] == {"org": ORG, "accept": True}
        assert results["second"] == {"org": ORG, "accept": True}
        assert len(mailbox_port.created_calls) == 1
        assert read_accept_requests(owner_rt.facade, space_id) is True

        gate["block_create"] = False
        assert ipc_org_request_policy_set(owner_app, {"org": ORG, "accept": False}) == {
            "org": ORG,
            "accept": False,
        }
        assert len(mailbox_port.closed_calls) == 0

        mailbox_port._by_org_id.clear()
        write_private_mailbox(
            owner_home,
            org=ORG,
            space_id=space_id,
            issuer=ISSUER,
            mailbox_id="mbx-1",
            state="closed",
            now_ms=1_791_028_800_000,
        )
        gate["create_entered"] = threading.Event()
        gate["create_release"] = threading.Event()
        gate["close_entered"] = threading.Event()
        gate["block_create"] = True
        results.clear()

        t_enable = threading.Thread(target=run_call, args=("enable", True), daemon=True)
        t_close = threading.Thread(target=run_call, args=("close", False), daemon=True)
        t_enable.start()
        assert gate["create_entered"].wait(timeout=3.0)
        t_close.start()
        assert not gate["close_entered"].wait(timeout=0.15)
        gate["create_release"].set()
        t_enable.join(timeout=5.0)
        t_close.join(timeout=5.0)
        assert not errors
        assert results["enable"] == {"org": ORG, "accept": True}
        assert results["close"] == {"org": ORG, "accept": False}
        assert len(mailbox_port.created_calls) == 2
        assert mailbox_port.closed_calls == []
        assert read_accept_requests(owner_rt.facade, space_id) is False
        meta = json.loads(owner_rt.facade.read_text(space_id, ORG_META_DOC)[0])
        assert meta["requestMailbox"] == {"issuer": ISSUER, "mailboxId": "mbx-2"}
        priv = read_private_mailbox(owner_home, space_id)
        assert priv is not None and priv["state"] == "active"
    finally:
        close_org_cell_actors(owner_app)
        network.forget("node-owner")
        owner_rt.close()
        actor_hosts.shutdown(5.0)
