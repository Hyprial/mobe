"""Account admission when the previous authority cannot serve its mailbox."""

from contextlib import contextmanager
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle
from mobe.core.domain.cells.kinds.org.network.authorities.login import activate_authority
from mobe.core.domain.cells.kinds.org.network.request.address import decode_address_v2
from mobe.core.domain.cells.kinds.org.network.request import read_request_mailbox_ref
from mobe.core.domain.cells.kinds.org.network.request.ports import (
    MailboxCapacityReached,
    MailboxCreationThrottled,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.user.interface import MailboxPrincipalMismatch
from mobe.core.runtime.ports import Scope, TailnetError
from mobe.identity import (
    MailboxPrincipal,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRecord,
    OrgRegistryUnavailable,
)
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.tailnet_membership import key

from .support import IsolatedOrgApp, UID, canonical_uuid4

ISSUER = "https://issuer.example.invalid"


def test_login_takes_authority_without_requesting_the_offline_device(tmp_path):
    app = IsolatedOrgApp(tmp_path, node_id="new", user_issuer=ISSUER)
    app.stop_event = Event()
    app._orgfs_runtime = app._runtime
    org_id = canonical_uuid4()
    record = OrgRegistryRecord(org_id, "personal", UID, 100, "old-locator")
    calls = []
    registry = SimpleNamespace(
        list_orgs=lambda: [record],
        set_join_address=lambda root, address: calls.append((root, address)),
        upsert_self=lambda root: None,
    )
    mailbox = SimpleNamespace(
        lookup_mailbox_for_org=lambda root: None,
        create_mailbox=lambda root: SimpleNamespace(mailbox_id="new-mailbox", issuer=ISSUER),
    )
    admission = OrgRequestAdmission(app, lambda *_: mailbox, None)
    app._request_mailbox_ports = admission.authority_ports
    app.org_request_admission = admission
    admission.principal = lambda: MailboxPrincipal(ISSUER, UID, app.owner, 1)
    admission.org_registry_claim = lambda: registry
    admission.request = lambda address, **kw: calls.append(("unexpected", address)) or {"spaceId": org_id}
    try:
        OrgRegistryLifecycle(admission).discover()
        assert calls[0][0] == org_id
        locator = decode_address_v2(calls[0][1])
        assert locator.org_id == org_id
        assert locator.mailbox_id == "new-mailbox"
        assert locator.authority_server_public == key("server-new")
        assert app._org_waiting_authorities[org_id].previous_address == "old-locator"
        assert not app.space_ids()
        assert app._tailnet_service.status(app._tailnet_service.bind(
            Scope(local_scope_id=org_id)
        )).tailnet(org_id).role == "authority"
    finally:
        app.close()


def test_authority_merges_the_original_replica_and_preserves_members(tmp_path, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.authorities import read_policy
    from mobe.core.domain.cells.kinds.org.network.authorities.login import WaitingAuthority, waiting
    from mobe.core.domain.cells.kinds.org.network.authorities.sync import _finish
    from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org
    from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
    from tests.daemon.org.cell_actor.replica_support import link_replicas
    from tests.support.tailnet_membership import member
    from .support import FakeOrgRegistryBackend
    from .test_org_uuid_claim import _direct_service

    first = IsolatedOrgApp(tmp_path, node_id="first", registry_claim=FakeOrgRegistryBackend())
    second = IsolatedOrgApp(tmp_path, node_id="second", user_issuer=ISSUER)
    try:
        created = claim_and_create_default_org(first, "Original").created
        root, acl = created["spaceId"], created["aclSpaceId"]
        source = first._runtime.facade
        source.write_text(root, "original.txt", "before authority went offline")
        source.invite(root, "user:member", "rw")
        source.invite(acl, "user:member", "ro")
        link_replicas(first, second)
        service = _direct_service(second)
        port = second._tailnet_service
        pending = WaitingAuthority(created["org"], OrgAddressV2(root, ISSUER, "box", key("server-second")), "session")
        second.org_request_admission = SimpleNamespace(principal=lambda: "session")
        second._org_waiting_authorities = {root: pending}
        sidecar = second._forwarding_supervisor
        sidecar.seed(root, members=[sidecar.local, member(first.owner, "first")])
        monkeypatch.setattr(service, "_connect_tailnet_peers", lambda target: None)
        _finish(second, service, pending, port.bind(Scope(local_scope_id=root)))
        assert not waiting(second)
        assert service._fs.read_text(root, "original.txt")[0] == "before authority went offline"
        assert any(row.user == "user:member" for row in service._fs.members(root))
        assert read_policy(source, acl)[0].authorities == ("first", "second")
        assert port.status(port.bind(Scope(local_scope_id=root))).tailnet(root).authority_device_ids == ("first", "second")
        from mobe.core.domain.cells.kinds.org.network.request import read_accept_requests, read_request_mailbox_ref

        assert read_accept_requests(service._fs, root) is False
        assert read_request_mailbox_ref(service._fs, root) == (ISSUER, "box")
    finally:
        second.close()
        first.close()


OURS, THEIRS = "box", "mbx-other-device"


@contextmanager
def _synced_while_waiting(tmp_path, monkeypatch, *, held=False):
    """A second authority whose directory arrives with a mailbox another device published."""

    from mobe.core.domain.cells.kinds.org.network.authorities import login, sync
    from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org
    from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
    from mobe.core.domain.cells.kinds.org.network.request.policy import record_mailbox
    from tests.daemon.org.cell_actor.replica_support import link_replicas
    from tests.support.tailnet_membership import member
    from .support import FakeOrgRegistryBackend
    from .test_org_uuid_claim import _direct_service

    first = IsolatedOrgApp(tmp_path, node_id="first", registry_claim=FakeOrgRegistryBackend())
    second = IsolatedOrgApp(tmp_path, node_id="second", user_issuer=ISSUER)
    try:
        created = claim_and_create_default_org(first, "Original").created
        root = created["spaceId"]
        meta = json.loads(first._runtime.facade.read_text(root, "directory/org.json")[0])
        meta["requestMailbox"] = {"issuer": ISSUER, "mailboxId": THEIRS}
        first._runtime.facade.write_text(root, "directory/org.json", json.dumps(meta))
        link_replicas(first, second)
        service, port = _direct_service(second), second._tailnet_service
        ours = OrgAddressV2(root, ISSUER, OURS, key("server-second"))
        pending = login.WaitingAuthority(created["org"], ours, "session")
        registered = {root: encode_address_v2(ours)}
        registry = SimpleNamespace(
            get_join_address=lambda org_id, *, timeout=None: registered[org_id],
            set_join_address=lambda org_id, locator, *, timeout=None: registered.update({org_id: locator}),
        )
        second.org_request_admission = SimpleNamespace(
            principal=lambda: "session", org_registry_claim=lambda: registry,
        )
        second._request_mailbox_ports = SimpleNamespace(mailbox=SimpleNamespace(
            holds_mailbox=lambda mailbox_id: held,
            local_mailboxes=lambda: (SimpleNamespace(org_id=root, mailbox_id=OURS, created_at_ms=1),),
        ))
        second._org_waiting_authorities = {root: pending}
        record_mailbox(service, created["org"], root, ISSUER, OURS)
        sidecar = second._forwarding_supervisor
        sidecar.seed(root, members=[sidecar.local, member(first.owner, "first")])
        monkeypatch.setattr(service, "_connect_tailnet_peers", lambda target: None)
        yield SimpleNamespace(
            sync=sync, root=root, home=Path(second.mobe_home), pending=pending, registered=registered, ours=ours,
            waiting=lambda: login.waiting(second), registry=registry,
            finish=lambda: sync._finish(second, service, pending, port.bind(Scope(local_scope_id=root))),
            published=lambda: read_request_mailbox_ref(service._fs, root),
        )
    finally:
        second.close()
        first.close()


@pytest.mark.parametrize("known", [True, False], ids=["previous-address", "no-previous-address"])
def test_finishing_the_sync_keeps_a_mailbox_of_another_authority(tmp_path, monkeypatch, known):
    from dataclasses import replace

    from mobe.core.domain.cells.kinds.org.network.request.address import encode_address_v2
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import releasing

    with _synced_while_waiting(tmp_path, monkeypatch) as state:
        theirs = encode_address_v2(replace(state.ours, mailbox_id=THEIRS, authority_server_public=key("server-first")))
        if known:
            object.__setattr__(state.pending, "previous_address", theirs)
        state.finish()
        assert state.published() == (ISSUER, THEIRS)
        assert state.registered == {state.root: theirs if known else None}
        assert not state.waiting()
        assert releasing(state.home, OURS)


def test_finishing_the_sync_leaves_an_address_registered_since(tmp_path, monkeypatch):
    with _synced_while_waiting(tmp_path, monkeypatch) as state:
        state.registered[state.root] = "registered-by-the-other-device"
        state.finish()
        assert state.registered == {state.root: "registered-by-the-other-device"}


def test_finishing_the_sync_waits_while_the_registry_is_unavailable(tmp_path, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import releasing

    with _synced_while_waiting(tmp_path, monkeypatch) as state:
        def refuse(*_args, **_options):
            raise OrgRegistryUnavailable("server-error")

        state.registry.set_join_address = refuse
        with pytest.raises(OrgRegistryUnavailable):
            state.finish()
        assert state.waiting()
        assert not releasing(state.home, OURS)


def test_finishing_the_sync_replaces_a_mailbox_backfill_would_rebuild(tmp_path, monkeypatch):
    with _synced_while_waiting(tmp_path, monkeypatch, held=True) as state:
        state.finish()
        assert state.published() == (ISSUER, OURS)
        assert not state.waiting()


def test_finishing_the_sync_waits_for_a_readable_directory(tmp_path, monkeypatch):
    with _synced_while_waiting(tmp_path, monkeypatch) as state:
        monkeypatch.setattr(state.sync, "planned_mailbox", lambda *_: (None, False), raising=False)
        with pytest.raises(OrgNetworkError):
            state.finish()
        assert state.published() == (ISSUER, THEIRS)
        assert state.waiting()


def test_finishing_the_sync_compares_again_when_it_writes(tmp_path, monkeypatch):
    with _synced_while_waiting(tmp_path, monkeypatch) as state:
        monkeypatch.setattr(state.sync, "planned_mailbox", lambda *_: (None, True), raising=False)
        with pytest.raises(OrgNetworkError):
            state.finish()
        assert state.published() == (ISSUER, THEIRS)
        assert state.waiting()


def test_holder_can_offer_only_to_the_org_owner_and_matching_server(tmp_path, monkeypatch):
    from dataclasses import asdict
    import pytest
    from mobe.core.domain.cells.kinds.org.network.authorities.sync import nonce, supply
    from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org
    from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
    from mobe.core.domain.cells.kinds.org.network.request.ports import MailboxRequestItem
    from mobe.kernel import DaemonRequestError
    from .support import FakeOrgRegistryBackend

    app = IsolatedOrgApp(tmp_path, node_id="supplier", registry_claim=FakeOrgRegistryBackend())
    try:
        created = claim_and_create_default_org(app, "Research").created
        root = created["spaceId"]
        address = OrgAddressV2(root, ISSUER, "new-mailbox", key("server-new"))
        checked = SimpleNamespace(
            device_public_key=address.authority_server_public, preferred_username="other",
            nonce=nonce("owner", root, address.authority_server_public),
        )
        from .test_org_uuid_claim import _direct_service

        app.org_request_admission = SimpleNamespace(authority_service=lambda: _direct_service(app))
        app._request_mailbox_ports = SimpleNamespace(
            verifier=SimpleNamespace(verify_request=lambda *args, **kwargs: checked)
        )
        offered = []
        monkeypatch.setattr(app._tailnet_service, "offer_replica", lambda target, pin: offered.append(target.tailnet_id))
        payload = {
            "authority": {"serverPublic": address.authority_server_public, "owner": app.owner},
            "proof": asdict(MailboxRequestItem("request", address.mailbox_id, "pending")),
        }
        with pytest.raises(DaemonRequestError):
            supply(app, address, payload)
        checked.preferred_username = app.owner
        checked.device_public_key = key("unrelated")
        with pytest.raises(DaemonRequestError):
            supply(app, address, payload)
        assert offered == []
        checked.device_public_key = address.authority_server_public
        assert supply(app, address, payload)["spaceId"] == root
        assert offered == [root]
    finally:
        app.close()


@contextmanager
def _replica_activation(tmp_path, *, accept, failure, write_failure=None):
    from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org
    from .support import FakeOrgRegistryBackend

    app = IsolatedOrgApp(tmp_path, node_id="owner", user_issuer=ISSUER, registry_claim=FakeOrgRegistryBackend())
    try:
        created = claim_and_create_default_org(app, "Research").created
        root = created["spaceId"]
        app.stop_event = Event()
        app._orgfs_runtime = app._runtime
        fs = app._runtime.facade
        meta = json.loads(fs.read_text(root, "directory/org.json")[0])
        fs.write_text(root, "directory/org.json", json.dumps({**meta, "acceptRequests": accept}))
        opened, addresses = [], []

        def create_mailbox(local_id):
            opened.append(local_id)
            if failure is not None:
                raise failure
            return SimpleNamespace(mailbox_id="new-mailbox", issuer=ISSUER)

        mailbox = SimpleNamespace(
            lookup_mailbox_for_org=lambda local_id: None,
            local_mailboxes=lambda: (),
            create_mailbox=create_mailbox,
        )
        admission = OrgRequestAdmission(app, lambda *_: mailbox, None)
        app._request_mailbox_ports = admission.authority_ports
        app.org_request_admission = admission
        principal = MailboxPrincipal(ISSUER, UID, app.owner, 1)
        admission.principal = lambda: principal

        def set_join_address(space, address):
            if write_failure is not None:
                raise write_failure
            addresses.append(address)

        registry = SimpleNamespace(set_join_address=set_join_address)

        def activate():
            return activate_authority(
                admission, registry, OrgRegistryRecord(root, "personal", UID, 100, None),
                principal, SimpleNamespace(name=created["org"], seat="active"),
            )

        yield SimpleNamespace(
            app=app, activate=activate, opened=opened, addresses=addresses, org=created["org"],
            published=lambda: read_request_mailbox_ref(fs, root),
        )
    finally:
        app.close()


def test_replica_activation_publishes_the_mailbox_with_the_switch_off(tmp_path):
    with _replica_activation(tmp_path, accept=False, failure=None) as state:
        assert state.activate() is True
        assert state.published() == (ISSUER, "new-mailbox")
        assert len(state.addresses) == 1


@pytest.mark.parametrize(
    "failure",
    [MailboxCapacityReached(), MailboxCreationThrottled(5000), RuntimeError("unavailable")],
    ids=["capacity", "throttled", "unavailable"],
)
def test_replica_activation_with_the_switch_off_survives_a_refused_mailbox(tmp_path, failure):
    with _replica_activation(tmp_path, accept=False, failure=failure) as state:
        before = len(state.app.events)
        assert state.activate() is True
        assert len(state.opened) == 1
        assert state.published() is None
        assert state.addresses == []
        assert not any(level == "error" for level, _event, _fields in state.app.events)
        assert ("info", "org.org.authority.mailbox_later") in {
            (level, event) for level, event, _ in state.app.events
        }
        if not isinstance(failure, RuntimeError):
            assert [event for level, event, _ in state.app.events[before:] if level == "warn"] == []


def test_replica_activation_with_the_switch_on_still_raises(tmp_path):
    with _replica_activation(tmp_path, accept=True, failure=MailboxCapacityReached()) as state:
        with pytest.raises(DaemonRequestError) as raised:
            state.activate()
        assert raised.value.code == ipc_errors.ORG_MAILBOX_LIMIT_REACHED


def test_replica_activation_still_raises_when_the_identity_changed(tmp_path):
    with _replica_activation(tmp_path, accept=False, failure=MailboxPrincipalMismatch("changed")) as state:
        with pytest.raises(DaemonRequestError) as raised:
            state.activate()
        assert raised.value.code == ipc_errors.IDENTITY_CONFLICT


def _fail_at(monkeypatch, step, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(f"mobe.core.domain.cells.kinds.org.network.authorities.login.{step}", fail)


@pytest.mark.parametrize(
    "step",
    ["execute_mailbox_create", "authority_server_public", "commit_request_policy_set"],
)
@pytest.mark.parametrize(
    "error",
    [
        OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "no authority key"),
        OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", "not the authority device"),
        TailnetError("sidecar unavailable"),
    ],
    ids=["membership", "authority", "tailnet"],
)
def test_replica_activation_with_the_switch_off_survives_any_mailbox_step(tmp_path, monkeypatch, step, error):
    with _replica_activation(tmp_path, accept=False, failure=None) as state:
        _fail_at(monkeypatch, step, error)
        assert state.activate() is True
        assert state.addresses == []
        assert ("info", "org.org.authority.mailbox_later") in {
            (level, event) for level, event, _ in state.app.events
        }


@pytest.mark.parametrize(
    "step",
    ["execute_mailbox_create", "authority_server_public", "commit_request_policy_set"],
)
def test_replica_activation_with_the_switch_on_raises_at_every_mailbox_step(tmp_path, monkeypatch, step):
    with _replica_activation(tmp_path, accept=True, failure=None) as state:
        _fail_at(monkeypatch, step, OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "no authority key"))
        with pytest.raises(DaemonRequestError) as raised:
            state.activate()
        assert raised.value.code == "MEMBERSHIP_NOT_INITIALIZED"


@pytest.mark.parametrize("step", ["update_policy", "execute_mailbox_create"])
def test_replica_activation_with_the_switch_off_raises_policy_and_identity_errors(tmp_path, monkeypatch, step):
    code = "MEMBERSHIP_NOT_INITIALIZED" if step == "update_policy" else ipc_errors.IDENTITY_CONFLICT
    with _replica_activation(tmp_path, accept=False, failure=None) as state:
        _fail_at(monkeypatch, step, OrgNetworkError(code, "refused"))
        with pytest.raises(DaemonRequestError) as raised:
            state.activate()
        assert raised.value.code == code
        assert state.opened == []


def test_replica_activation_with_the_switch_off_raises_a_reconcile_error(tmp_path, monkeypatch):
    def reconcile(org):
        raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "no authority key")

    with _replica_activation(tmp_path, accept=False, failure=None) as state:
        admission = state.app.org_request_admission
        build = admission.authority_service

        def service():
            built = build()
            monkeypatch.setattr(built, "reconcile_authorities", reconcile)
            return built

        monkeypatch.setattr(admission, "authority_service", service)
        with pytest.raises(DaemonRequestError) as raised:
            state.activate()
        assert raised.value.code == "MEMBERSHIP_NOT_INITIALIZED"
        assert state.opened == []


def test_replica_activation_with_the_switch_off_survives_a_refused_address_write(tmp_path):
    with _replica_activation(
        tmp_path, accept=False, failure=None, write_failure=OrgRegistryUnavailable("server-error"),
    ) as state:
        state.app._public_addresses = dict.fromkeys([state.org], (None, 0.0, True))
        assert state.activate() is True
        assert state.published() == (ISSUER, "new-mailbox")
        assert state.app._public_addresses == {}


@pytest.mark.parametrize(
    "accept, error",
    [
        (True, OrgRegistryUnavailable("server-error")),
        (False, OrgRegistryPrincipalMismatch("identity-changed")),
    ],
    ids=["switch-on", "identity"],
)
def test_replica_activation_still_raises_an_address_write_failure(tmp_path, accept, error):
    with _replica_activation(tmp_path, accept=accept, failure=None, write_failure=error) as state:
        with pytest.raises(type(error)):
            state.activate()


@pytest.mark.parametrize("accept", [True, False], ids=["switch-on", "switch-off"])
def test_replica_activation_keeps_a_mailbox_published_in_the_meantime(tmp_path, monkeypatch, accept):
    from mobe.core.domain.cells.kinds.org.network.authorities import login

    with _replica_activation(tmp_path, accept=accept, failure=None) as state:
        fs, public_key = state.app._runtime.facade, login.authority_server_public

        def another_device_publishes(service, root):
            meta = json.loads(fs.read_text(root, "directory/org.json")[0])
            meta["requestMailbox"] = {"issuer": ISSUER, "mailboxId": "other-device"}
            fs.write_text(root, "directory/org.json", json.dumps(meta))
            return public_key(service, root)

        monkeypatch.setattr(login, "authority_server_public", another_device_publishes)
        assert state.activate() is True
        assert state.published() == (ISSUER, "other-device")
        assert state.addresses == []


def test_activation_without_a_replica_still_raises_a_refused_mailbox(tmp_path):
    app = IsolatedOrgApp(tmp_path, node_id="new", user_issuer=ISSUER)
    app.stop_event = Event()
    app._orgfs_runtime = app._runtime
    org_id = canonical_uuid4()

    def create_mailbox(local_id):
        raise MailboxCapacityReached()

    mailbox = SimpleNamespace(
        lookup_mailbox_for_org=lambda local_id: None,
        local_mailboxes=lambda: (),
        create_mailbox=create_mailbox,
    )
    admission = OrgRequestAdmission(app, lambda *_: mailbox, None)
    app._request_mailbox_ports = admission.authority_ports
    app.org_request_admission = admission
    principal = MailboxPrincipal(ISSUER, UID, app.owner, 1)
    admission.principal = lambda: principal
    try:
        with pytest.raises(DaemonRequestError) as raised:
            activate_authority(
                admission, SimpleNamespace(), OrgRegistryRecord(org_id, "personal", UID, 100, None),
                principal, None,
            )
        assert raised.value.code == ipc_errors.ORG_MAILBOX_LIMIT_REACHED
    finally:
        app.close()
