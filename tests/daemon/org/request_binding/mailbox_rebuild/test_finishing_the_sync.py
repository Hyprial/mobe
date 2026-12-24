"""Which mailbox stays when a device that waited for its organization receives it."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from threading import Event
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.domain.cells.kinds.org.network.authorities import login, sync
from mobe.core.domain.cells.kinds.org.network.create.metadata import org_key_for_space_id
from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org
from mobe.core.domain.cells.kinds.org.network.request import (
    MailboxReplyReceipt, MailboxRequestItem, MailboxRequestPage, read_request_mailbox_ref, write_private_mailbox,
)
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
from mobe.core.domain.cells.kinds.org.network.request.worker import _poll_space_for_app
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError, OrgNetworkService
from mobe.core.runtime.ports import Scope
from mobe.identity import ORG_META_DOC, MailboxPrincipal, OrgRegistryUnavailable
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import CAROL_UID
from tests.daemon.org.cell_actor.replica_support import link_replicas
from tests.daemon.org.network.uuid_claim.support import OWNER, UID, FakeOrgRegistryBackend, IsolatedOrgApp
from tests.daemon.org.request_binding.test_worker_same_account import NONCE
from tests.support.tailnet_membership import key, member

from .support import Proofs, Registry

ISSUER = "https://issuer.example.invalid"
NAMES = ("first", "second", "third")
FIRST = "mbx-first"


class Issuer:
    """Mailboxes and requests of the whole account; like the service, it lists only unanswered requests."""

    def __init__(self) -> None:
        self.open: set[str] = set()
        self.requests: list[MailboxRequestItem] = []
        self.answers: dict[str, str] = {}

    def ask(self, mailbox_id: str) -> str:
        number = len(self.requests) + 1
        self.requests.append(MailboxRequestItem(
            mailbox_id=mailbox_id, request_id=f"req-sync-{number}", status="pending",
            request_jwt="synthetic-signed-proof", expires_at_ms=int(time.time() * 1000) + 3_600_000,
            uid=CAROL_UID, device_public_key=key(f"requester-{number}"), nonce=NONCE,
        ))
        return self.requests[-1].request_id


class DeviceMailboxes:
    def __init__(self, issuer: Issuer, issuer_url: str) -> None:
        self.issuer, self.url = issuer, issuer_url
        self.held: dict[str, str] = {}

    def local_mailboxes(self) -> tuple[Any, ...]:
        return tuple(SimpleNamespace(org_id=org, mailbox_id=box, created_at_ms=1) for box, org in self.held.items())

    def holds_mailbox(self, mailbox_id: str) -> bool:
        return mailbox_id in self.held

    def list_requests(self, mailbox_id: str, **_: Any) -> MailboxRequestPage:
        assert mailbox_id in self.held and mailbox_id in self.issuer.open
        return MailboxRequestPage(items=tuple(
            item for item in self.issuer.requests
            if item.mailbox_id == mailbox_id and item.request_id not in self.issuer.answers
        ), next_cursor=None)

    def reply_request(self, mailbox_id: str, request_id: str, *, decision: str, **_: Any) -> MailboxReplyReceipt:
        assert mailbox_id in self.held and mailbox_id in self.issuer.open
        assert request_id not in self.issuer.answers
        self.issuer.answers[request_id] = decision
        return MailboxReplyReceipt(mailbox_id, request_id, "replied")

    def close_mailbox(self, mailbox_id: str, **_: Any) -> None:
        self.issuer.open.discard(mailbox_id)
        self.held.pop(mailbox_id)

    def forget_mailbox_capability(self, mailbox_id: str) -> bool:
        return self.held.pop(mailbox_id, None) is not None


class Device:
    """A real home, directory replica and worker; the seat check of the applicant answers "no member"."""

    def __init__(self, tmp_path: Path, name: str, world: World) -> None:
        self.world, self.name, self.box = world, name, f"mbx-{name}"
        self.app = app = IsolatedOrgApp(tmp_path, node_id=name, user_issuer=ISSUER)
        app.stop_event = Event()
        app._orgfs_runtime = app._runtime
        self.link = link_replicas(world.first, app)
        self.mailboxes = DeviceMailboxes(world.issuer, ISSUER)
        principal = MailboxPrincipal(ISSUER, UID, OWNER, 1)
        admission = OrgRequestAdmission(
            app, lambda *_: self.mailboxes, Proofs("carol"), registry_claim_factory=lambda *_: world.registry,
        )
        admission.principal = lambda: principal
        admission.authority_ports = replace(
            admission.authority_ports, account_generation=lambda: (OWNER, UID, ISSUER, 1), seat_version=None,
            precheck=SimpleNamespace(precheck_admission=lambda **_: ""),
        )
        app.org_request_admission = admission
        app._request_mailbox_ports = admission.authority_ports
        sidecar = app._forwarding_supervisor
        sidecar.seed(world.root, members=[
            sidecar.local, *(member(OWNER, other) for other in NAMES if other != name),
        ])
        self.clock = 0.0
        self._upkeep = upkeep.mailbox_upkeep(
            Path(app.mobe_home), admission.authority_ports, app._log, clock=lambda: self.clock,
        )

    def address(self) -> str:
        return encode_address_v2(OrgAddressV2(self.world.root, ISSUER, self.box, key(f"server-{self.name}")))

    def register_and_wait(self) -> None:
        """What a login without a replica leaves behind."""

        root = self.world.root
        self.world.issuer.open.add(self.box)
        self.mailboxes.held[self.box] = root
        write_private_mailbox(
            Path(self.app.mobe_home), org=self.world.org, space_id=root, issuer=ISSUER, mailbox_id=self.box,
            state="active", now_ms=int(time.time() * 1000),
        )
        self.app._org_waiting_authorities = {root: login.WaitingAuthority(
            self.world.org, OrgAddressV2(root, ISSUER, self.box, key(f"server-{self.name}")),
            self.app.org_request_admission.principal(),
        )}
        self.world.registry.names[root] = self.address()

    @property
    def waiting(self) -> bool:
        return self.world.root in login.waiting(self.app)

    def finish(self) -> None:
        self.world.settle()
        root = self.world.root
        sync._finish(
            self.app, self.app.org_request_admission.authority_service(), login.waiting(self.app)[root],
            self.app._tailnet_service.bind(Scope(local_scope_id=root)),
        )

    def poll(self) -> None:
        self.world.settle()
        _poll_space_for_app(self.app, self.world.root)

    def drive(self, rounds: int = 3) -> None:
        """What the worker does over some hours."""

        for _ in range(rounds):
            self.app.__dict__.pop("_replaced_due", None)
            self.clock += 8_000.0
            self.poll()
            self._upkeep()

    def published(self) -> tuple[str, str] | None:
        self.world.settle()
        return read_request_mailbox_ref(self.app._runtime.facade, self.world.root)


class World:
    """The device that created the organization, and devices that sign in later."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.first = IsolatedOrgApp(tmp_path, node_id="first", registry_claim=FakeOrgRegistryBackend())
        self.root = claim_and_create_default_org(self.first, "Original").created["spaceId"]
        self.org = org_key_for_space_id(self.root)
        self.acl = self.first._runtime.facade.space_meta(self.root)["aclSpaceId"]
        self.issuer = Issuer()
        self.registry = Registry(UID, {})
        self.devices: list[Device] = []

    def publish_first(self) -> None:
        fs = self.first._runtime.facade
        meta = json.loads(fs.read_text(self.root, ORG_META_DOC)[0])
        meta["requestMailbox"] = {"issuer": ISSUER, "mailboxId": FIRST}
        fs.write_text(self.root, ORG_META_DOC, json.dumps(meta))

    def first_address(self) -> str:
        return encode_address_v2(OrgAddressV2(self.root, ISSUER, FIRST, key("server-first")))

    def device(self, name: str) -> Device:
        self.devices.append(Device(self.tmp_path, name, self))
        return self.devices[-1]

    def settle(self) -> None:
        for _ in range(2):
            for device in self.devices:
                for space in (self.root, self.acl):
                    device.link.settle(space)

    def close(self) -> None:
        for device in self.devices:
            device.app.close()
        self.first.close()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(OrgNetworkService, "_connect_tailnet_peers", lambda *_args, **_options: None)
    fixture = World(tmp_path)
    try:
        yield fixture
    finally:
        fixture.close()


@pytest.fixture
def second(world: World) -> Device:
    """The ordinary case: the first device published, then the second signed in and waits."""

    world.publish_first()
    world.registry.names[world.root] = world.first_address()
    device = world.device("second")
    device.register_and_wait()
    return device


def test_the_registered_mailbox_is_published_and_answers_what_it_received_while_waiting(second: Device) -> None:
    world = second.world
    request = world.issuer.ask(second.box)

    second.finish()

    assert second.published() == (ISSUER, second.box)
    assert not second.waiting
    second.drive()
    assert world.issuer.answers.keys() == {request}
    assert world.registry.names == {world.root: second.address()}
    assert world.issuer.open == {second.box}


def test_a_mailbox_registered_by_another_device_stays_and_ours_is_answered_then_released(second: Device) -> None:
    world = second.world
    request = world.issuer.ask(second.box)
    world.registry.names[world.root] = world.first_address()

    second.finish()

    assert not second.waiting
    assert not upkeep.releasing(Path(second.app.mobe_home), second.box)
    second.poll()
    assert world.issuer.answers.keys() == {request}
    assert second.box in world.issuer.open
    second.drive()
    assert world.issuer.open == set()
    assert second.published() == (ISSUER, FIRST)
    assert world.registry.names == {world.root: world.first_address()}


def test_an_unreadable_registry_decides_nothing_and_a_later_poll_finishes(second: Device) -> None:
    world = second.world
    request = world.issuer.ask(second.box)
    world.registry.fault = OrgRegistryUnavailable("server-error")

    with pytest.raises(OrgRegistryUnavailable):
        second.finish()

    assert second.waiting
    assert second.published() == (ISSUER, FIRST)
    assert not upkeep.releasing(Path(second.app.mobe_home), second.box)
    assert second.app.org_request_admission.locator(world.org) == second.address()

    world.registry.fault = None
    second.poll()

    assert not second.waiting
    assert second.published() == (ISSUER, second.box)
    second.drive()
    assert world.issuer.answers.keys() == {request}


@pytest.mark.parametrize("changed", [False, True])
def test_the_registry_is_read_after_the_directory(
    second: Device, monkeypatch: pytest.MonkeyPatch, changed: bool,
) -> None:
    world, read = second.world, sync.planned_mailbox

    def read_then_changed(*args: Any) -> Any:
        found = read(*args)
        if changed:
            world.registry.names[world.root] = world.first_address()
        return found

    monkeypatch.setattr(sync, "planned_mailbox", read_then_changed)

    second.finish()

    assert second.published() == (ISSUER, FIRST if changed else second.box)


def test_a_mailbox_backfill_would_rebuild_is_replaced_whatever_is_registered(second: Device) -> None:
    second.mailboxes.held[FIRST] = second.world.root
    second.world.registry.names[second.world.root] = second.world.first_address()

    second.finish()

    assert second.published() == (ISSUER, second.box)
    assert not second.waiting


@pytest.mark.parametrize("found", [(None, False), (None, True)], ids=["unreadable", "published-since"])
def test_finishing_waits_for_a_readable_directory_that_did_not_change(
    second: Device, monkeypatch: pytest.MonkeyPatch, found: Any,
) -> None:
    monkeypatch.setattr(sync, "planned_mailbox", lambda *_: found)

    with pytest.raises(OrgNetworkError):
        second.finish()

    assert second.published() == (ISSUER, FIRST)
    assert second.waiting


@pytest.mark.parametrize("order", [("second", "third"), ("third", "second")], ids="-then-".join)
@pytest.mark.parametrize("first_published", [True, False])
def test_two_waiting_devices_settle_on_one_mailbox(world: World, order: tuple[str, str], first_published: bool) -> None:
    if first_published:
        world.publish_first()
    devices = {name: world.device(name) for name in ("second", "third")}
    for device in devices.values():
        device.register_and_wait()
    requests = {world.issuer.ask(device.box) for device in devices.values()}

    for name in order:
        devices[name].finish()
        devices[name].drive()

    for device in devices.values():
        device.drive()
    kept = devices["third"].published()
    registered = dict(world.registry.names)
    assert kept is not None and world.issuer.open == {kept[1]}
    assert registered == {
        world.root: next(device.address() for device in devices.values() if device.box == kept[1]),
    }
    assert world.issuer.answers.keys() == requests

    for _ in range(3):
        for device in devices.values():
            device.drive(rounds=1)
            assert device.published() == kept
            assert world.registry.names == registered
