"""Part 1 of #2271 with two real daemons on Linux: the link between them is cut
for longer than the lease and then restored, and neither daemon is restarted.

Decision record (file header; no inline comments by repository rule):
- The daemons are real processes, started by the repository's own isolated
  runner (``contract/e2e/_daemon_runner.IsolatedDaemon``): ``mobe init
  --no-service --json``, an isolated ``MOBE_HOME`` per daemon, a separate
  ``HOME`` per daemon, ``MOBE_NETWORK_ISOLATED=1`` and
  ``MOBE_SERVICE_AUTOINSTALL=0``. The runner refuses a daemon that does not
  report itself isolated, and it never touches a user service or a production
  home. The executable is the one of this checkout's virtual environment, so
  the daemons run the transport this task tests.
- The fault is the same real relay as the transport-level test
  (``relay.py``): the right daemon dials the relay, the relay dials the left
  daemon, and the cut silently drops every byte until the lease runs out. No
  firewall and no network setting is touched. The daemons get the same short
  lease as the transport tests through ``MOBE_ZENOH_LEASE_MS``, and fast
  redials through the retry variables the product reads.
- Messages are real product messages between actors attached with
  ``agent.attach``: sent with ``mobe message send``, read from the receiver's
  durable inbox with ``message.pending.list`` and ``message.read_body``, and
  acknowledged with ``message.ack``. During the cut each receiver's pending
  list must stay empty, which does not depend on whether the sender accepted
  the message into its outbox. After the restore, the messages accepted during
  the cut must arrive, and new messages must arrive both ways.
- Online declarations are read the way an operator reads them: the remote
  actor appears in ``mobe message targets``. Queries are read through the
  delivery-status pull (``mobe message delivery``), which asks the other
  holders over the mesh for the terminal record of one message; the answer
  must name the message that was just delivered.
- Both daemons are stopped at the end and the stop is printed, including the
  runner's full teardown boundary (the daemon lock is free).
- Linux only: the issue's acceptance asks for one run with two isolated
  daemons on Linux and an honest UNKNOWN for macOS and Windows. Skipping on
  another platform is that UNKNOWN, not a pass.
- Every wait has a deadline; the non-arrival windows are bounded.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

from .conftest import CONNECT_RETRY_INITIAL_MS, CONNECT_RETRY_MAX_MS, LEASE_MS
from .relay import Relay, endpoint, free_port, nothing_listens
from .support import snapshot_text
from .test_cut import _cut_for_longer_than_the_lease

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contract.e2e._daemon_runner import IsolatedDaemon, mobe_executable  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="the two-daemon acceptance run is proven on Linux; macOS and Windows are UNKNOWN",
)

OWNER = "reopen-owner"
OPERATOR = f"user:{OWNER}"
SEND_SECONDS = 90.0
SILENCE_SECONDS = 3.0
RECOVER_SECONDS = 120.0


def label(prefix: str) -> str:
    return f"{prefix}-{time.time_ns():x}"


def on_behalf(actor: str) -> dict[str, str]:
    return {"from": OPERATOR, "onBehalfOf": actor}


def pending_ids(daemon: IsolatedDaemon, actor: str) -> list[str]:
    value = daemon.request("message.pending.list", on_behalf(actor))
    return [
        str(item["messageId"])
        for item in value.get("messages", [])
        if isinstance(item, dict) and isinstance(item.get("messageId"), str)
    ]


def attach(daemon: IsolatedDaemon, name: str) -> str:
    attached = daemon.request("agent.attach", {"name": name})
    if attached.get("attached") is not True:
        raise AssertionError(f"attach failed: {attached}")
    return str(attached["actor"])


def send(daemon: IsolatedDaemon, sender: str, target: str, text: str, *, exits=(0,)) -> dict:
    return daemon.command(
        "message", "send", "--from", sender, "--to", target,
        "--summary", text, text, "--json",
        exits=exits, timeout=SEND_SECONDS,
    )


def visible(daemon: IsolatedDaemon, actor: str) -> None:
    daemon.wait(
        lambda: daemon.command("message", "targets", "--json"),
        lambda value: any(
            isinstance(item, dict) and item.get("actor") == actor
            for item in value.get("targets", [])
        ),
        timeout=RECOVER_SECONDS,
    )


def receive(daemon: IsolatedDaemon, actor: str, message_id: str, text: str) -> None:
    def arrived() -> bool:
        return message_id in pending_ids(daemon, actor)

    deadline = time.monotonic() + RECOVER_SECONDS
    while not arrived():
        if time.monotonic() >= deadline:
            raise AssertionError(f"message {message_id} did not reach {actor}: {pending_ids(daemon, actor)}")
        time.sleep(0.2)
    body = daemon.request("message.read_body", {**on_behalf(actor), "messageId": message_id})
    if body.get("message") != text:
        raise AssertionError(f"delivered body mismatch: {body}")
    result = daemon.request("message.ack", {**on_behalf(actor), "messageId": message_id})
    if result.get("acknowledged") is not True:
        raise AssertionError(f"acknowledgement failed: {result}")
    print(f"  {actor} received and acknowledged {text}", flush=True)


def still_nothing(daemon: IsolatedDaemon, actor: str, stage: str) -> None:
    deadline = time.monotonic() + SILENCE_SECONDS
    while time.monotonic() < deadline:
        pending = pending_ids(daemon, actor)
        if pending:
            raise AssertionError(f"{stage}: a message reached {actor} during the cut: {pending}")
        time.sleep(0.2)
    print(f"  {stage}: nothing reached {actor} for {SILENCE_SECONDS:.0f}s", flush=True)


def delivery_query(daemon: IsolatedDaemon, sender: str, message_id: str) -> None:
    result = daemon.command(
        "message", "delivery", "status", "--from", sender, "--message-id", message_id,
        "--json", timeout=60.0,
    )
    if result.get("ok") is not True or message_id not in json.dumps(result):
        raise AssertionError(f"the delivery-status query did not return the message: {result}")
    print(f"  the delivery-status query on {sender} returned the message {message_id}", flush=True)


def isolated(root: Path, node: str, *, listen: str | None, connect: str | None) -> IsolatedDaemon:
    daemon = IsolatedDaemon(mobe_executable(), root, node, listen=listen, connect=connect)
    home = root / "user-home"
    home.mkdir(parents=True, exist_ok=True)
    daemon.env["HOME"] = str(home)
    daemon.env["MOBE_OWNER"] = OWNER
    daemon.env["MOBE_ZENOH_LEASE_MS"] = str(LEASE_MS)
    daemon.env["MOBE_ZENOH_CONNECT_RETRY_INITIAL_MS"] = str(CONNECT_RETRY_INITIAL_MS)
    daemon.env["MOBE_ZENOH_CONNECT_RETRY_MAX_MS"] = str(CONNECT_RETRY_MAX_MS)
    implementation = os.environ.get("MOBE_TRANSPORT_IMPL")
    if implementation:
        daemon.env["MOBE_TRANSPORT_IMPL"] = implementation
    else:
        daemon.env.pop("MOBE_TRANSPORT_IMPL", None)
    return daemon


def stop_and_show(daemon: IsolatedDaemon) -> None:
    daemon.stop()
    daemon.wait_stopped(timeout=60.0)
    print(f"  {daemon.node_id}: daemon stopped and its lock is free", flush=True)


def test_two_isolated_daemons_recover_from_a_real_cut_without_a_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MOBE_E2E_EXPECT_SHA", raising=False)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    executable = Path(sys.executable).with_name("mobe")
    assert executable.exists(), f"this checkout's mobe executable is missing: {executable}"
    monkeypatch.setenv("MOBE_BIN", str(executable))
    root = Path(tempfile.mkdtemp(prefix="mobe-reopen-daemons-"))
    target = free_port()
    relay = Relay(target)
    left = isolated(root / "left", "reopen-left", listen=endpoint(target), connect=None)
    right = isolated(root / "right", "reopen-right", listen=None, connect=relay.endpoint())
    try:
        print(
            f"the right daemon dials the relay on port {relay.port}; the relay dials the left daemon "
            f"on port {relay.target_port}; transport={os.environ.get('MOBE_TRANSPORT_IMPL', 'default')}",
            flush=True,
        )
        left.start()
        right.start()
        left_name = label("left-actor")
        right_name = label("right-actor")
        left_actor = attach(left, left_name)
        right_actor = attach(right, right_name)
        visible(left, right_actor)
        visible(right, left_actor)
        print(f"  before the cut both daemons see the other's actor: {left_actor}, {right_actor}", flush=True)

        text = label("baseline-left-to-right")
        sent = send(left, left_name, right_actor, text)
        receive(right, right_actor, str(sent["messageId"]), text)
        text = label("baseline-right-to-left")
        sent = send(right, right_name, left_actor, text)
        receive(left, left_actor, str(sent["messageId"]), text)
        before = relay.snapshot()
        print(snapshot_text("before the cut", before), flush=True)
        assert before.open == 1, "exactly one open connection before the cut"
        assert before.to_listening > 0 and before.from_listening > 0, "the relay carried both directions"

        relay.cut()
        at_cut = relay.at_cut
        assert nothing_listens(relay.port), "the relay still listens after the cut"
        print("the relay is cut: it does not listen and drops every byte", flush=True)
        accepted: list[tuple[IsolatedDaemon, str, str, str]] = []
        for daemon, sender, receiver_daemon, receiver_actor, stage in (
            (left, left_name, right, right_actor, "during-left-to-right"),
            (right, right_name, left, left_actor, "during-right-to-left"),
        ):
            text = label(stage)
            result = send(daemon, sender, receiver_actor, text, exits=(0, 1))
            print(f"  a send during the cut returned: {json.dumps(result)[:400]}", flush=True)
            if result.get("ok") is True and result.get("messageId"):
                accepted.append((receiver_daemon, receiver_actor, str(result["messageId"]), text))

        still_nothing(right, right_actor, "right after the cut")
        still_nothing(left, left_actor, "right after the cut")
        _cut_for_longer_than_the_lease(relay)
        during = relay.snapshot()
        print(snapshot_text("during the cut", during), flush=True)
        assert during.connections == at_cut.connections, "a new connection appeared during the cut"
        assert during.forwarded == at_cut.forwarded, "the relay forwarded bytes during the cut"
        assert during.discarded > at_cut.discarded, "nothing was sent during the cut"
        still_nothing(right, right_actor, "after the lease ran out, still cut")
        still_nothing(left, left_actor, "after the lease ran out, still cut")

        relay.restore()
        assert relay.wait_until(
            "a daemon connects through the relay again",
            lambda snapshot: snapshot.connections > during.connections,
            timeout=RECOVER_SECONDS,
        ) is not None, "no new connection after the restore"
        print(f"  a new connection reached the relay {relay.seconds_since_restore():.3f}s after the restore", flush=True)

        for receiver_daemon, receiver_actor, message_id, text in accepted:
            receive(receiver_daemon, receiver_actor, message_id, text)
        print("  every message accepted during the cut arrived after the restore", flush=True)

        text = label("after-left-to-right")
        sent = send(left, left_name, right_actor, text)
        left_message = str(sent["messageId"])
        receive(right, right_actor, left_message, text)
        text = label("after-right-to-left")
        sent = send(right, right_name, left_actor, text)
        right_message = str(sent["messageId"])
        receive(left, left_actor, right_message, text)

        visible(left, right_actor)
        visible(right, left_actor)
        print("  after the restore both daemons see the other's actor again", flush=True)
        delivery_query(left, left_name, left_message)
        delivery_query(right, right_name, right_message)
        after = relay.snapshot()
        print(snapshot_text("after the restore", after), flush=True)
        assert after.to_listening > during.to_listening, "nothing went to the left daemon after the restore"
        assert after.from_listening > during.from_listening, "nothing came from it after the restore"
    finally:
        stop_error = None
        for daemon in (right, left):
            try:
                stop_and_show(daemon)
            except Exception as error:  # noqa: BLE001 - both stops must be attempted and reported
                stop_error = error
                print(f"  {daemon.node_id}: stop failed: {error}", flush=True)
        relay.close()
        shutil.rmtree(root, ignore_errors=True)
        if stop_error is not None:
            raise stop_error
