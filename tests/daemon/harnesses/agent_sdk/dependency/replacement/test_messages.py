"""Messages for an Agent whose worker is replaced while its SDK is prepared (#2279).

The durable inbox, the daemon's delivery pump and the production start path
around stand-in workers.  A message counts as handled when a worker has ended
its turn and the inbox has taken the result.  A message whose turn the old
worker had begun and not ended is recorded as fetched: the daemon never injects
it a second time, and it stays pending in the inbox for the Agent to answer.
Whatever a worker is offered again after it took it counts as ``repeated``; a
refusal by a worker that no longer runs is the daemon's ordinary retry and does
not.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.composition.cell_delivery import compose_headless_cell_delivery
from mobe.core.app.composition.cells import recheck_started_members
from mobe.core.app.runtime import DaemonEventBridge
from mobe.core.domain.messaging.inbox import (
    ConsumptionState,
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    MemoryDeliveryTransport,
)
from mobe.core.runtime.ports import HarnessDelivery, HarnessResult, HarnessResultStatus
from mobe.error.domain import DomainCommandError
from tests.daemon.application.actors.harness_args_lifecycle import test_policy_reconcile as base
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _digest,
    _member,
    _set_rules,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_application import _Download
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from tests.support.actor_hosts import new_actor_host


_EXTRA_DENY = "Bash(mobe agent stop:*)"
_TICK_SECONDS = 0.1


class _NoEvents:
    def publish(self, _event: object) -> None:
        return None


class _Worker(base._Process):
    """Ends every turn at once, or leaves it open while ``busy``."""

    def __init__(self, ready: dict[str, object], session_ref: str | None = None) -> None:
        super().__init__(ready, session_ref)
        self.dispatch_ready = True
        self.busy = False
        self.taken: list[str] = []
        self.repeated: list[str] = []
        self.ended: list[str] = []
        self._open: list[HarnessDelivery] = []
        self._results: list[HarnessResult] = []

    def enqueue(self, delivery: HarnessDelivery) -> bool:
        members = delivery.message_ids or (delivery.delivery_id,)
        repeated = [member for member in members if member in self.taken]
        self.repeated.extend(repeated)
        if not self.running or repeated:
            return False
        self.taken.extend(members)
        self._open.append(delivery)
        if not self.busy:
            self.end_turns()
        return True

    def end_turns(self) -> None:
        self.busy = False
        while self._open:
            delivery = self._open.pop(0)
            self.ended.extend(delivery.message_ids or (delivery.delivery_id,))
            self._results.append(
                HarnessResult(
                    delivery.delivery_id, delivery.recipient, HarnessResultStatus.COMPLETED,
                    output="done", message_ids=delivery.message_ids,
                )
            )

    def drain_results(self, limit: int | None = None) -> tuple[HarnessResult, ...]:
        results = self._results[:limit]
        del self._results[: len(results)]
        return tuple(results)

    def interrupt(self, _delivery_id: str, *, timeout: float = 1.0) -> bool:
        return True


class _Mail:
    """The inbox of the Agent and the pump between it and the running worker."""

    def __init__(self, download: _Download, root: Path) -> None:
        self.download = download
        app = download.app
        self._recipient = app.agents.require("foo").uri
        self._host = new_actor_host()
        app._harnesses._actor_host = self._host
        coordinator = DeliveryCustodyCoordinator(
            root / "inbox.sqlite3", MemoryDeliveryTransport(), _NoEvents(),
            node_id=app.node_id, actor_host=self._host,
        )
        self.inbox = DeliveryCustodyFacade(coordinator, root / "inbox.sqlite3")
        (root / "bridge").mkdir()
        self._bridge = DaemonEventBridge(
            state_dir=root / "bridge", node_id=app.node_id, desired_state=app.desired_state,
            transport=MemoryDeliveryTransport(), inbox=self.inbox, harnesses=app._harnesses,
            harness_actor_uri=app._harness_inbox_address,
            harness_read_keys=app._harness_consumer_read_keys,
            recipient_read_keys=app._consumer_read_keys, actor_host=self._host,
            cell_delivery=compose_headless_cell_delivery(app), actor_mode=True,
        )
        self._bridge.start()

    def send(self, message_id: str) -> None:
        now = time.time_ns() // 1_000_000
        message = InboxMessage(
            message_id=message_id, conversation_id=f"conversation-{message_id}",
            sender="agent:op:sender-node:dispatcher", recipient=self._recipient,
            payload=b'{"message":"do the work"}', intent="reply",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=now,
        )
        assert self.inbox.receive(message, now_ms=now).acknowledged

    def pump(self) -> None:
        """One tick; as in the daemon, a failed one is followed by the next.

        A tick can meet the old process in the moment it closes.
        """

        recheck_started_members(self.download.app)
        try:
            self._bridge.on_timer()
        except DomainCommandError as error:
            assert "process owner closed" in str(error)

    def pump_until(self, reached: Callable[[], bool]) -> None:
        """Tick with pauses, because the daemon does not tick without end either.

        The lifecycle manager drops a completion when the harness actor was
        given two commands while it recorded the step, and asks again after 2 s.
        """

        def pumped() -> bool:
            self.pump()
            return reached() or bool(time.sleep(_TICK_SECONDS))

        wait_until(pumped, timeout=30.0)

    def handled(self, message_id: str) -> bool:
        return self.inbox.consumption_state(message_id) is ConsumptionState.CONSUMED

    def left_to_the_agent(self, message_id: str) -> bool:
        pending = {row.message_id for row in self.inbox.pending_messages(self._recipient)}
        return message_id in pending and self.inbox.has_fetched(message_id)

    def workers(self) -> list[_Worker]:
        return [process for _, _, process in self.download.launcher.launches]

    def settle(self) -> None:
        for _ in range(5):
            self.pump()

    def tighten(self) -> tuple[str, str]:
        """Change the policy; answers the digest in use and the one now wanted."""

        allow, deny = _template_rules()
        _set_rules(self.download.app, "foo", allow=allow, deny=[*deny, _EXTRA_DENY])
        return _digest(allow, deny), _digest(allow, [*deny, _EXTRA_DENY])

    def digest(self) -> str:
        return _member(self.download.app, self.download.cell.cell_id).policy_digest

    def close(self) -> None:
        self._bridge.stop()
        self.inbox.close()
        self._host.shutdown()


@pytest.fixture(name="mail")
def _mail(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[_Mail]:
    monkeypatch.setattr(base, "_Process", _Worker)
    mail = _Mail(_Download(real_rig, monkeypatch), tmp_path)
    yield mail
    mail.download.finished.set()
    mail.close()


def test_every_message_around_a_policy_change_is_handled_once(mail: _Mail) -> None:
    """The old worker answers while it runs; what it has not taken goes to the new one."""

    [old] = mail.workers()
    mail.download.wait_limit = 20.0
    before, wanted = mail.tighten()
    assert mail.download.waiting.wait(20.0)
    for message_id in ("first", "second"):
        mail.send(message_id)
        mail.pump_until(lambda message_id=message_id: mail.handled(message_id))
    assert old.ended == ["first", "second"] and mail.workers() == [old]

    old.busy = True
    mail.send("open")
    mail.pump_until(lambda: "open" in old.taken)
    mail.send("behind")
    mail.settle()
    assert not mail.handled("open") and not mail.handled("behind")
    assert mail.digest() == before

    mail.download.finished.set()
    mail.pump_until(lambda: mail.digest() == wanted)
    mail.send("afterwards")
    mail.pump_until(lambda: mail.handled("behind") and mail.handled("afterwards"))
    mail.settle()
    old, new = mail.workers()
    assert new.running and not old.running
    assert old.taken == ["first", "second", "open"] and old.ended == ["first", "second"]
    assert new.taken == new.ended == ["behind", "afterwards"]
    assert mail.left_to_the_agent("open")
    assert old.repeated == new.repeated == []


def test_the_old_worker_takes_messages_after_a_policy_change_was_deferred(mail: _Mail) -> None:
    """The member no longer counts as admitting work, but messages do not ask that."""

    [old] = mail.workers()
    old.busy = True
    mail.send("open")
    mail.pump_until(lambda: "open" in old.taken)
    app, cell = mail.download.app, mail.download.cell
    before, _wanted = mail.tighten()
    wait_until(lambda: _member(app, cell.cell_id).last_error is not None, timeout=30.0)
    assert mail.digest() == before and not _member(app, cell.cell_id).admitting_work

    old.end_turns()
    mail.send("next")
    mail.pump_until(lambda: mail.handled("open") and mail.handled("next"))
    assert mail.workers() == [old] and old.running
    assert old.taken == old.ended == ["open", "next"]
    assert old.repeated == []


def test_every_message_around_a_start_is_handled_once(mail: _Mail) -> None:
    [old] = mail.workers()
    caller, refusals = mail.download.start_in_background()
    for message_id in ("first", "second"):
        mail.send(message_id)
        mail.pump_until(lambda message_id=message_id: mail.handled(message_id))
    assert mail.workers() == [old]
    old.busy = True
    mail.send("open")
    mail.pump_until(lambda: "open" in old.taken)
    mail.send("behind")
    mail.settle()
    mail.download.finished.set()
    while caller.is_alive():
        mail.pump()
        caller.join(_TICK_SECONDS)
    assert refusals == []
    mail.send("afterwards")
    mail.pump_until(lambda: mail.handled("behind") and mail.handled("afterwards"))
    mail.settle()
    old, new = mail.workers()
    assert new.running and not old.running
    assert old.taken == ["first", "second", "open"] and old.ended == ["first", "second"]
    assert new.taken == new.ended == ["behind", "afterwards"]
    assert mail.left_to_the_agent("open")
    assert old.repeated == new.repeated == []
