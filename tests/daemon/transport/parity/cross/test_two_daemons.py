"""One message between two real isolated daemons, for every implementation pair.

Decision record (file header; no inline comments by repository rule):
- The harness is the repository's own, not a new one: ``IsolatedDaemon`` in
  contract/e2e/_daemon_runner.py (an isolated MOBE_HOME and state dir per
  daemon, loopback endpoints only, peer discovery off, no service install) and
  the fake codex member of contract/e2e/_fake_codex_member.py. Nothing stages,
  signs in, touches a Lark App or the production daemon.
- The target is a STARTED member, not a created persona. ``agent create`` alone
  announces no actor liveliness: the actor token belongs to the harness route
  registration (lifecycle_ops.py::_lifecycle_spec), so a daemon that only
  created a persona is never a reachable target and the send is held in the
  outbox. Measured with such a persona, identically on this line and on dev
  b7af27856d: ``target-not-visible``, ``actor-unknown``,
  ``outbox.offline_hold``, no delivery after 100 s. With a started member the
  same message arrives in about half a second on both trees.
- The implementation of each daemon is chosen through MOBE_TRANSPORT_IMPL, but
  the test asserts what the daemon reports about itself
  (``ps().zenoh.transport.impl``): the pair under test is the pair that
  actually loaded. A rust daemon whose binding is missing fails at start; no
  combination is skipped.
- Arrival is awaited on the receiving daemon's own inbox listing, never by a
  sleep. The two daemons are given time to see each other before the send, so
  the measured path is delivery and not the outbox's 60 s offline recheck.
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
    login_arguments,
    minted_session,
    start_arguments,
)
from contract.e2e._runner_shared.probe_support import free_tcp_endpoint, teardown_guard
from tests.support.runtime._tmp import mobe_test_tmp_root

DRIVER = "parity-driver"
MEMBER = "parity-member"
PAIRS = (("python", "python"), ("rust", "rust"), ("python", "rust"), ("rust", "python"))
MESSAGE = "one-message-between-daemons"
DELIVERY_SECONDS = 90.0


class Daemons:
    """Two started daemons, a sender on the left and a started member on the right."""

    def __init__(
        self, left: IsolatedDaemon, right: IsolatedDaemon, personalities: dict[str, Path]
    ) -> None:
        self.left = left
        self.right = right
        self.personalities = personalities
        self.sender = ""
        self.member = ""
        self.session = ""

    def transport(self, side: IsolatedDaemon) -> str:
        return str(side.ps()["zenoh"]["transport"]["impl"])

    def pending(self) -> list[dict[str, object]]:
        result = self.right.request(
            "message.pending.list", {"actor": self.member, "sessionRef": self.session}
        )
        rows = result.get("messages")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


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


def _prepare(daemons: Daemons) -> Daemons:
    left, right = daemons.left, daemons.right
    daemons.sender = _create(left, DRIVER, daemons.personalities["left"])
    daemons.member = _create(right, MEMBER, daemons.personalities["right"])
    right.command(*login_arguments(MEMBER, right.root))
    workspace = right.root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    started = right.command(*start_arguments(MEMBER, workspace), timeout=MEMBER_START_TIMEOUT)
    if started.get("running") is not True:
        raise AssertionError(f"the receiving member did not start: {started}")
    daemons.session = minted_session(right.root, daemons.member)
    left.wait(
        lambda: left.command("host", "list", "--json"),
        lambda value: any(
            item.get("nodeId") == right.node_id for item in value.get("hosts", []) if isinstance(item, dict)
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


def test_a_message_crosses_between_two_isolated_daemons(daemons: Daemons) -> None:
    left_impl, right_impl = daemons.left.env["MOBE_TRANSPORT_IMPL"], daemons.right.env["MOBE_TRANSPORT_IMPL"]
    assert daemons.transport(daemons.left) == left_impl, "the sending daemon loaded another transport"
    assert daemons.transport(daemons.right) == right_impl, "the receiving daemon loaded another transport"

    outbound = daemons.left.command(
        "message", "send", "--from", DRIVER, "--to", daemons.member,
        "--summary", MESSAGE, MESSAGE, "--json", timeout=60.0,
    )
    message_id = outbound.get("messageId")
    assert isinstance(message_id, str) and message_id, f"the send returned no message id: {outbound}"
    assert outbound["deliveries"][0]["target"] == daemons.member

    started = time.monotonic()
    rows = daemons.right.wait(
        daemons.pending,
        lambda value: any(row.get("messageId") == message_id for row in value),
        timeout=DELIVERY_SECONDS,
    )
    delivered = next(row for row in rows if row.get("messageId") == message_id)
    assert len(rows) == 1, f"the receiving inbox holds more than the one message sent: {json.dumps(rows)[:600]}"
    assert delivered.get("summary") == MESSAGE
    print(
        f"two-daemon delivery {left_impl}->{right_impl} in {time.monotonic() - started:.1f}s "
        f"messageId={message_id}",
        flush=True,
    )
