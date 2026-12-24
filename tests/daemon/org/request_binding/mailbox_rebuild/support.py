"""An authority home with real credential files, an issuer double, and power loss at any durable step.

Every change that outlives the process runs through ``Power.step``, so a test
can lose the power before or after the n-th one without naming the product's
order of steps, or before or after the next one of a given name.  ``PowerLoss`` is a ``BaseException``: no handler in the product
can turn it into an ordinary failure.  ``Home.restart`` drops all process state
and keeps the files, the directory and the issuer.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time
from typing import Any, Callable
import uuid

from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.domain.cells.kinds.org.cell_actor.registry import close_org_cell_actors
from mobe.core.domain.cells.kinds.org.network.request import (
    MailboxReplyReceipt,
    MailboxRequestItem,
    MailboxRequestPage,
    VerifiedMailboxRequest,
    read_private_mailbox,
    read_request_mailbox_ref,
    store,
)
from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
from mobe.core.domain.cells.kinds.org.network.request.worker import _poll_space_for_app
from mobe.core.domain.cells.kinds.user.interface import MailboxClosedError, MailboxCreated, MailboxUnauthorized
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import capability
from mobe.identity import ORG_META_DOC, OrgRegistryRecord
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import _close_app
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.daemon.org.request_binding.test_worker_same_account import MAILBOX_ID, NONCE, _prepare


class PowerLoss(BaseException):
    """The process ends here."""


class Power:
    def __init__(self) -> None:
        self.steps: list[str] = []
        self.armed: tuple[int | str, str] | None = None

    def step(self, name: str, change: Callable[[], Any]) -> Any:
        self.steps.append(name)
        number = len(self.steps)
        if self.armed in ((number, "before"), (name, "before")):
            raise PowerLoss(name)
        result = change()
        if self.armed in ((number, "after"), (name, "after")):
            raise PowerLoss(name)
        return result


class IssuerMailboxes:
    """The issuer's open mailboxes, and this home's credentials in the real store.

    The issuer keeps its own copy of each credential and refuses any other one.
    ``fault`` answers every authority call instead, when set.
    """

    def __init__(self, home: Path, issuer: str, power: Power) -> None:
        self.home, self.issuer, self.power = home, issuer, power
        self.account = {"issuer": issuer, "uid": ALICE_UID, "owner": ALICE_OWNER}
        self.open: set[str] = set()
        self.issued: dict[str, str] = {}
        self.fault: Exception | None = None
        self.created: list[str] = []
        self.created_for: list[str] = []
        self.pending: list[MailboxRequestItem] = []
        self.replies: list[dict[str, Any]] = []
        self.after_create: Callable[[], None] = lambda: None

    def adopt(self, mailbox_id: str, org_id: str) -> None:
        self._open_remotely(mailbox_id)
        self._save_credential(mailbox_id, org_id)

    def _open_remotely(self, mailbox_id: str) -> None:
        self.open.add(mailbox_id)
        self.issued[mailbox_id] = "cap-" + mailbox_id

    def _save_credential(self, mailbox_id: str, org_id: str) -> None:
        capability.save_capability(
            self.home, **self.account, org_id=org_id, created=MailboxCreated(mailbox_id, self.issuer),
            capability=self.issued[mailbox_id],
        )

    def damage_credential(self, mailbox_id: str) -> None:
        """Change the secret and keep the file well formed."""

        path = self.credential(mailbox_id)
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "capability": "cap-damaged"}))

    def orphans(self) -> frozenset[str]:
        """Open mailboxes this home has no credential for, so it can never close them."""

        return frozenset(self.open - {row.mailbox_id for row in self.local_mailboxes()})

    def credential(self, mailbox_id: str) -> Path:
        return capability._record_path(self.home, capability.normalize_issuer(self.issuer), mailbox_id)

    def create_mailbox(self, org_id: str, *, timeout: float | None = None) -> MailboxCreated:
        name = f"mbx-new-{len(self.created) + 1}"
        self.created.append(name)
        self.created_for.append(org_id)
        self.power.step("create", lambda: self._open_remotely(name))
        self.power.step("credential", lambda: self._save_credential(name, org_id))
        self.after_create()
        return MailboxCreated(name, self.issuer)

    def lookup_mailbox_for_org(self, org_id: str) -> MailboxCreated | None:
        return capability.lookup_mailbox_record_for_org(self.home, **self.account, org_id=org_id)

    def local_mailboxes(self) -> tuple[Any, ...]:
        return capability.list_local_mailboxes(self.home, **self.account)

    def holds_mailbox(self, mailbox_id: str) -> bool:
        return capability.capability_usable(self.home, **self.account, mailbox_id=mailbox_id)

    def _use(self, mailbox_id: str) -> None:
        held = capability.load_capability(self.home, **self.account, mailbox_id=mailbox_id)
        if self.fault is not None:
            raise self.fault
        if held.capability != self.issued[mailbox_id]:
            raise MailboxUnauthorized("authority-unauthenticated", remote_error="invalid_capability")
        if mailbox_id not in self.open:
            raise MailboxClosedError("mailbox-closed", status_code=410, remote_error="mailbox_closed")

    def list_requests(self, mailbox_id: str, **_: Any) -> MailboxRequestPage:
        self._use(mailbox_id)
        return MailboxRequestPage(
            items=tuple(item for item in self.pending if item.mailbox_id == mailbox_id), next_cursor=None,
        )

    def reply_request(self, mailbox_id: str, request_id: str, *, decision: str, **_: Any) -> MailboxReplyReceipt:
        self._use(mailbox_id)
        self.replies.append({"mailboxId": mailbox_id, "requestId": request_id, "decision": decision})
        return MailboxReplyReceipt(mailbox_id, request_id, "replied")

    def close_mailbox(self, mailbox_id: str, *, timeout: float | None = None) -> None:
        self._use(mailbox_id)
        self.power.step("close", lambda: self.open.discard(mailbox_id))
        self.forget_mailbox_capability(mailbox_id)

    def forget_mailbox_capability(self, mailbox_id: str) -> bool:
        return self.power.step(
            "forget", lambda: capability.delete_capability(self.home, issuer=self.issuer, mailbox_id=mailbox_id),
        )


class Registry:
    """The organization registry: one join address for each organization."""

    def __init__(self, creator: str, names: dict[str, str | None]) -> None:
        self.creator, self.names = creator, names
        self.reads = 0
        self.fault: Exception | None = None
        self.after_read: Callable[[], None] = lambda: None

    def get_join_address(self, org_id: str, *, timeout: float | None = None) -> str | None:
        self.reads += 1
        if self.fault is not None:
            raise self.fault
        found = self.names.get(org_id)
        self.after_read()
        return found

    def set_join_address(self, org_id: str, locator: str | None, *, timeout: float | None = None) -> None:
        self.names[org_id] = locator

    def get_org(self, org_id: str) -> OrgRegistryRecord:
        return OrgRegistryRecord(org_id, "personal", self.creator, 100, self.names.get(org_id))


class Proofs:
    def __init__(self, username: str) -> None:
        self.username = username

    def verify_request(self, item: MailboxRequestItem, *, expected_issuer: str, **_: Any) -> VerifiedMailboxRequest:
        now = int(time.time() * 1000)
        return VerifiedMailboxRequest(
            request_id=item.request_id, mailbox_id=item.mailbox_id, issuer=expected_issuer, sub=item.uid,
            preferred_username=self.username, device_public_key=item.device_public_key,
            iat_ms=now - 1_000, exp_ms=now + 240_000, nonce=item.nonce,
        )


class _Lowest:
    def uniform(self, low: float, _high: float) -> float:
        return low


class Home:
    def __init__(self, tmp_path: Path, monkeypatch: Any, *, scope: str = "root") -> None:
        self.state = _prepare(tmp_path, org_stem="group-rebuild", member_case="owner", scope=scope)
        self.app = self.state["app"]
        self.fs = self.app._orgfs_runtime.facade
        self.path = Path(self.app.mobe_home)
        self.org, self.space = self.state["org"], self.state["directory"]
        self.power = Power()
        self.issuer = IssuerMailboxes(self.path, self.app.user_issuer, self.power)
        self.issuer.adopt(MAILBOX_ID, self.space)
        self.clock = 0.0
        self.registry = Registry(self.app.user_id, {})
        self._count_durable_steps(monkeypatch)
        self.restart()

    def _count_durable_steps(self, monkeypatch: Any) -> None:
        step = self.power.step
        write, settle = store._write_json, upkeep._settle_records
        directory = type(self.app.org_request_admission.authority_service()._store)
        put = directory.put_org_meta

        def counted_write(path: Path, payload: Any) -> None:
            step(path.parent.name, lambda: write(path, payload))

        for module in (store, upkeep):
            monkeypatch.setattr(module, "_write_json", counted_write)
        monkeypatch.setattr(upkeep, "_settle_records", lambda *args: step("settle", lambda: settle(*args)))
        monkeypatch.setattr(
            directory, "put_org_meta", lambda *args: step("directory", lambda: put(*args)),
        )

    def restart(self) -> None:
        self.power.armed = None
        upkeep._RUN = uuid.uuid4().hex
        close_org_cell_actors(self.app)
        self.app._org_cell_actors_closed = False
        self.app.__dict__.pop("_public_addresses", None)
        self.app.__dict__.pop("_replaced_due", None)
        admission = OrgRequestAdmission(self.app, lambda *_: self.issuer, Proofs(ALICE_OWNER))
        admission.org_registry_claim = lambda: self.registry
        ports = replace(
            admission.authority_ports, account_generation=lambda: (ALICE_OWNER, ALICE_UID, self.app.user_issuer, 1),
        )
        admission.authority_ports = ports
        self.app.org_request_admission = admission
        self.app._request_mailbox_ports = ports
        self._backfill = upkeep.mailbox_backfill(
            self.app, clock=lambda: self.clock, rng=_Lowest(), is_live_authority=lambda _tailnet: True,
        )
        self._upkeep = upkeep.mailbox_upkeep(self.path, ports, self.app._log, clock=lambda: self.clock)

    def poll(self) -> None:
        _poll_space_for_app(self.app, self.space)

    def drive(self, rounds: int = 4) -> None:
        """What the mailbox worker does over some hours."""

        for _ in range(rounds):
            self.scan()
            self._upkeep()
            self._upkeep()
            self.poll()

    def scan(self) -> None:
        self.clock += 8_000.0
        self._backfill()

    def open_mailbox(self) -> Any:
        return self.app.org_request_admission.open_mailbox(self.org)

    def candidates(self) -> list[str]:
        return [space for space, *_ in upkeep._backfill_candidates(self.app, set(), lambda _tailnet: True)]

    def meta(self) -> dict[str, Any]:
        return json.loads(self.fs.read_text(self.space, ORG_META_DOC)[0])

    def publish_from_another_device(self, mailbox_id: str = "mbx-other-device") -> None:
        meta = {**self.meta(), "requestMailbox": {"issuer": self.app.user_issuer, "mailboxId": mailbox_id}}
        self.fs.write_text(self.space, ORG_META_DOC, json.dumps(meta, sort_keys=True))

    def published(self) -> str:
        ref = read_request_mailbox_ref(self.fs, self.space)
        assert ref is not None
        return ref[1]

    def recorded(self) -> str:
        record = read_private_mailbox(self.path, self.space)
        assert record is not None and record["state"] == "active"
        return record["mailboxId"]

    def answer_to_a_new_request(self) -> dict[str, Any] | None:
        """Send one request to the published mailbox and poll once."""

        request_id = self.ask(self.published())
        self.poll()
        return self.answer(request_id)

    def ask(self, mailbox_id: str) -> str:
        number = len(self.issuer.pending) + 1
        item = MailboxRequestItem(
            mailbox_id=mailbox_id, request_id=f"req-rebuild-{number}", status="pending",
            request_jwt="synthetic-signed-proof", expires_at_ms=int(time.time() * 1000) + 3_600_000,
            uid=self.state["sub"], device_public_key=self.state["peer"], nonce=NONCE,
        )
        self.issuer.pending.append(item)
        return item.request_id

    def answer(self, request_id: str) -> dict[str, Any] | None:
        found = [row for row in self.issuer.replies if row["requestId"] == request_id]
        assert len(found) < 2
        return found[0] if found else None

    def assert_receives(self, *, unreachable: frozenset[str] = frozenset()) -> None:
        """A request to the published address is approved, and no other mailbox of this home is left open."""

        published = self.published()
        assert self.answer_to_a_new_request() == {
            "mailboxId": published, "requestId": self.issuer.pending[-1].request_id, "decision": "approve",
        }
        assert self.recorded() == published
        assert self.issuer.open - unreachable == {published}
        assert [row.mailbox_id for row in self.issuer.local_mailboxes()] == [published]

    def close(self) -> None:
        self.power.armed = None
        _close_app(self.app)
