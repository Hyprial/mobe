"""Bidirectional messages with receipts between two real isolated daemons.

Decision record (file header; no inline comments by repository rule):
- The harness is the repository's own, not a new one: ``IsolatedDaemon`` in
  contract/e2e/_daemon_runner.py (an isolated MOBE_HOME and state dir per
  daemon, MOBE_NETWORK_ISOLATED=1, loopback endpoints only, peer discovery
  off, no service install) and the fake codex member of
  contract/e2e/_fake_codex_member.py. Nothing stages, signs in, touches a Lark
  App or the production daemon.
- Both sides run a STARTED member, not merely a created persona. ``agent
  create`` alone announces no actor liveliness: the actor token belongs to the
  harness route registration (lifecycle_ops.py::_lifecycle_spec), so a daemon
  that only created a persona is never a reachable target and the send is held
  in the outbox.
- The implementation of each daemon is chosen through MOBE_TRANSPORT_IMPL, but
  the test asserts what the daemon reports about itself
  (``ps().zenoh.transport.impl``): the pair under test is the pair that
  actually loaded. A rust daemon whose binding is missing fails at start; no
  combination is skipped.
- Each direction (left->right and right->left) proves:
  1. Arrival on the receiving daemon's ``message.pending.list``.
  2. Delivery receipt settled on the sending daemon (sender's ``outbox.list``
     contains no entry for the message).
  3. Acknowledgement on the receiving daemon (``message.ack``) and terminal
     receipt observation on the sending daemon via ``message status``
     (``state == 'fetched'`` across the mesh).
- A daemon that does not start is reported with the start failure from its own
  log. The CLI answer names only the phase, and the log is deleted with the home.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from contract.e2e._daemon_runner import IsolatedDaemon, mobe_executable
from contract.e2e._fake_codex_member import (
    MEMBER_START_TIMEOUT,
    install_fake_codex,
    minted_session,
    start_arguments,
)
from contract.e2e._runner_shared.probe_support import free_tcp_endpoint, teardown_guard
from tests.support.runtime._tmp import mobe_test_tmp_root

LEFT_MEMBER = "parity-left-member"
RIGHT_MEMBER = "parity-right-member"
PAIRS = (("python", "python"), ("rust", "rust"), ("python", "rust"), ("rust", "python"))
MESSAGE_LR = "left-to-right-between-daemons"
MESSAGE_RL = "right-to-left-between-daemons"
DELIVERY_SECONDS = 90.0


class Daemons:
    """Two started daemons, each hosting a started member for bidirectional exchange."""

    def __init__(
        self, left: IsolatedDaemon, right: IsolatedDaemon, personalities: dict[str, Path]
    ) -> None:
        self.left = left
        self.right = right
        self.personalities = personalities
        self.left_member = ""
        self.left_session = ""
        self.right_member = ""
        self.right_session = ""

    def transport(self, side: IsolatedDaemon) -> str:
        return str(side.ps()["zenoh"]["transport"]["impl"])

    def pending(self, side: IsolatedDaemon, member: str, session: str) -> list[dict[str, object]]:
        result = side.request(
            "message.pending.list", {"actor": member, "sessionRef": session}
        )
        rows = result.get("messages")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    def outbox_ids(self, side: IsolatedDaemon) -> set[str]:
        result = side.request("outbox.list", {})
        entries = result.get("entries")
        if not isinstance(entries, list):
            return set()
        return {
            str(entry["messageId"])
            for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("messageId"), str)
        }


def _start_side(
    executable: Path, root: Path, node_id: str, impl: str, *, listen: str | None, connect: str | None
) -> tuple[IsolatedDaemon, Path]:
    daemon = IsolatedDaemon(executable, root, node_id, listen=listen, connect=connect)
    daemon.env["MOBE_TRANSPORT_IMPL"] = impl
    personality = install_fake_codex(daemon.root, daemon.env)
    try:
        daemon.start()
    except AssertionError as error:
        failures = [
            line
            for log in root.rglob("daemon.jsonl")
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
            if "daemon.start.failed" in line
        ]
        raise AssertionError(f"{error}\n{node_id} recorded: {failures}") from error
    return daemon, personality


def _create(daemon: IsolatedDaemon, name: str, personality: Path) -> str:
    created = daemon.command("agent", "create", "--name", name, "--config", str(personality), "--json")
    agent = created.get("agent")
    uri = agent.get("uri") if isinstance(agent, dict) else None
    if not isinstance(uri, str) or not uri.startswith("agent:") or ":a." not in uri:
        raise AssertionError(f"agent {name!r} did not return its canonical address: {created}")
    return uri


def _start_member(daemon: IsolatedDaemon, name: str, personality: Path) -> tuple[str, str]:
    uri = _create(daemon, name, personality)
    workspace = daemon.root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    started = daemon.command(*start_arguments(name, workspace), timeout=MEMBER_START_TIMEOUT)
    if started.get("running") is not True:
        raise AssertionError(f"member {name!r} did not start: {started}")
    return uri, minted_session(daemon.root, uri)


def _prepare(daemons: Daemons) -> Daemons:
    left, right = daemons.left, daemons.right
    daemons.left_member, daemons.left_session = _start_member(
        left, LEFT_MEMBER, daemons.personalities["left"]
    )
    daemons.right_member, daemons.right_session = _start_member(
        right, RIGHT_MEMBER, daemons.personalities["right"]
    )
    for observer, target in ((left, right), (right, left)):
        observer.wait(
            lambda obs=observer: obs.command("host", "list", "--json"),
            lambda value, nid=target.node_id: any(
                item.get("nodeId") == nid
                for item in value.get("hosts", [])
                if isinstance(item, dict)
            ),
            timeout=60.0,
        )
    return daemons


def _stop(daemon: IsolatedDaemon) -> None:
    daemon.stop()
    daemon.wait_stopped()


@pytest.fixture
def daemons(request: pytest.FixtureRequest) -> Iterator[Daemons]:
    """Two daemons of the requested implementations, torn down after the test."""

    left_impl, right_impl = request.param
    endpoint = free_tcp_endpoint()
    executable = mobe_executable()
    with tempfile.TemporaryDirectory(prefix="parity-daemons-", dir=mobe_test_tmp_root()) as temporary:
        root = Path(temporary)
        left, left_personality = _start_side(
            executable, root / "left", "parity-left", left_impl, listen=endpoint, connect=None
        )
        try:
            right, right_personality = _start_side(
                executable, root / "right", "parity-right", right_impl, listen=None, connect=endpoint
            )
        except BaseException:
            left.stop()
            left.wait_stopped()
            raise
        pair = Daemons(left, right, {"left": left_personality, "right": right_personality})
        with teardown_guard(
            lambda: _stop(right),
            lambda: _stop(left),
            record=lambda text: print(f"teardown: {text}", file=sys.stderr),
        ):
            yield _prepare(pair)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "daemons" in metafunc.fixturenames:
        metafunc.parametrize("daemons", PAIRS, ids=[f"{left}-{right}" for left, right in PAIRS], indirect=True)


def _status_records(status: dict[str, object]) -> list[dict[str, object]]:
    for key in ("records", "messages", "statuses"):
        value = status.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    return []


def _exchange_with_receipt(
    daemons: Daemons,
    *,
    sender_daemon: IsolatedDaemon,
    sender_name: str,
    receiver_daemon: IsolatedDaemon,
    receiver_member: str,
    receiver_session: str,
    body: str,
) -> str:
    outbound = sender_daemon.command(
        "message", "send", "--from", sender_name, "--to", receiver_member,
        "--summary", body, body, "--json", timeout=60.0,
    )
    message_id = outbound.get("messageId")
    assert isinstance(message_id, str) and message_id, f"the send returned no message id: {outbound}"
    assert outbound["deliveries"][0]["target"] == receiver_member

    started = time.monotonic()
    rows = receiver_daemon.wait(
        lambda: daemons.pending(receiver_daemon, receiver_member, receiver_session),
        lambda value: any(row.get("messageId") == message_id for row in value),
        timeout=DELIVERY_SECONDS,
    )
    delivered = next(row for row in rows if row.get("messageId") == message_id)
    assert len(rows) == 1, f"the receiving inbox holds more than the one message sent: {json.dumps(rows)[:600]}"
    assert delivered.get("summary") == body

    sender_daemon.wait(
        lambda: daemons.outbox_ids(sender_daemon),
        lambda ids: message_id not in ids,
        timeout=DELIVERY_SECONDS,
    )

    ack = receiver_daemon.request(
        "message.ack",
        {"actor": receiver_member, "sessionRef": receiver_session, "messageId": message_id},
    )
    assert ack.get("acknowledged") is True, f"message.ack did not confirm acknowledgement: {ack}"

    status = sender_daemon.wait(
        lambda: sender_daemon.command(
            "message", "status", "--from", sender_name, "--message-id", message_id, "--json"
        ),
        lambda value: any(
            row.get("messageId") == message_id and row.get("state") == "fetched"
            for row in _status_records(value)
        ),
        timeout=DELIVERY_SECONDS,
    )
    record = next(
        row for row in _status_records(status) if row.get("messageId") == message_id
    )
    assert record.get("state") == "fetched"
    assert record.get("recipient") == receiver_member

    sender_impl = sender_daemon.env["MOBE_TRANSPORT_IMPL"]
    receiver_impl = receiver_daemon.env["MOBE_TRANSPORT_IMPL"]
    print(
        f"two-daemon delivery+receipt {sender_impl}->{receiver_impl} in "
        f"{time.monotonic() - started:.1f}s messageId={message_id}",
        flush=True,
    )
    return message_id


def test_a_message_crosses_each_way_with_receipts_between_two_isolated_daemons(
    daemons: Daemons,
) -> None:
    left_impl, right_impl = (
        daemons.left.env["MOBE_TRANSPORT_IMPL"],
        daemons.right.env["MOBE_TRANSPORT_IMPL"],
    )
    assert daemons.left.env["MOBE_NETWORK_ISOLATED"] == "1"
    assert daemons.right.env["MOBE_NETWORK_ISOLATED"] == "1"
    assert daemons.transport(daemons.left) == left_impl, "the left daemon loaded another transport"
    assert daemons.transport(daemons.right) == right_impl, "the right daemon loaded another transport"

    first_id = _exchange_with_receipt(
        daemons,
        sender_daemon=daemons.left,
        sender_name=LEFT_MEMBER,
        receiver_daemon=daemons.right,
        receiver_member=daemons.right_member,
        receiver_session=daemons.right_session,
        body=MESSAGE_LR,
    )
    second_id = _exchange_with_receipt(
        daemons,
        sender_daemon=daemons.right,
        sender_name=RIGHT_MEMBER,
        receiver_daemon=daemons.left,
        receiver_member=daemons.left_member,
        receiver_session=daemons.left_session,
        body=MESSAGE_RL,
    )
    assert first_id != second_id
