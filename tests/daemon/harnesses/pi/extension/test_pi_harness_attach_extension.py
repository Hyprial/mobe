"""Behavioural tests for the pi interactive attach carrier extension.

Same approach as tests/daemon/harnesses/pi/extension/test_pi_mobe_extension.py:
the shipped ``pi_harness_attach.ts`` runs under plain node with a stubbed
ExtensionAPI, against the member-mode rig of ``_pi_attach_support`` (a member
relay plus the worker channel, both speaking the real version-1 IPC).  The
attach carrier is *reactive* (poll loop, pi events), so the driver is a
long-lived process steered over stdin: pytest watches the logged frames and
fires pi events (session_start, message_start, agent_end, agent_settled,
session_shutdown) at the exact moments a real pi runtime would.

What is pinned here:

* the carrier greets its member relay on session_start, refuses to load
  without a member launch configuration or worker identity, and never speaks
  the legacy session protocol (no register, refresh, heartbeat, unregister);
* pending-list polling is observation-only; ``message.pending.batch`` is the
  sole consuming read at the injection boundary;
* injection is ALWAYS sendUserMessage(..., {deliverAs: "followUp"}) and the
  extension never consults ctx.isIdle() (the stub throws if it does);
* consumption is proven only by the exact injected text entering a run;
* SESSION_SUPERSEDED -> quiet (never greet again); STALE_SESSION -> greet
  again; daemon down -> backoff and recovery without crashing.

S9 decisions: the guarded-registration, long-poll wait and cursor-replay
tests covered legacy-only branches and were deleted with them; a member
re-wake never replays a cursor, so the mid-batch re-wake test now pins that
nothing is injected while the batch is in flight.
"""

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.daemon.harnesses.pi.extension._pi_attach_support import (
    ACTOR,
    HELLO,
    MEMBER,
    POLL_MS,
    REPORT_TOKEN,
    SESSION_REF,
    Carrier,
    FakeDaemon,
    SDK_AVAILABLE,
    TURN_REFRESH,
    carrier_for,
    request_message,
)

pytestmark = pytest.mark.skipif(
    not SDK_AVAILABLE,
    reason="node and a pi installation (bundled typebox) are required",
)


@pytest.fixture()
def carrier(tmp_path: Path):
    with carrier_for(tmp_path) as rig:
        yield rig


def test_greets_the_member_relay_on_session_start(carrier: Carrier) -> None:
    answer = carrier.command({"cmd": "start"})
    assert answer["ready"] is True

    frame = carrier.wait_for_frames(HELLO, 1)[0]
    assert frame["version"] == 1
    params = frame["params"]
    assert params["actor"] == ACTOR
    assert params["sessionRef"] == SESSION_REF
    assert params["member"] == MEMBER
    assert params["reportToken"] == REPORT_TOKEN
    assert isinstance(params["producerEpoch"], str) and params["producerEpoch"]
    assert params["capabilities"]["wholeSessionTurns"] is True
    carrier.wait_for_frames("message.pending.list", 1)
    assert not [m for m in carrier.daemon.methods() if m.startswith("session.")]


def test_unready_handshake_is_retried_and_never_lists(carrier: Carrier) -> None:
    """A relay that does not confirm the member carrier must not count as registered."""

    carrier.daemon.ready = False
    answer = carrier.command({"cmd": "start"})
    assert answer["ready"] is True
    carrier.wait_for_frames(HELLO, 2)
    assert carrier.daemon.frames_for("message.pending.list") == []
    assert carrier.daemon.frames_for(TURN_REFRESH) == []


def test_poll_observes_without_marking_fetched(carrier: Carrier) -> None:
    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.list", 1)

    for frame in carrier.daemon.frames_for("message.pending.list"):
        assert "fetched" not in frame["params"]


def test_new_message_uses_batch_as_the_only_consumption_boundary(
    carrier: Carrier,
) -> None:
    carrier.daemon.pending.append(request_message("m-1", "status?"))
    carrier.command({"cmd": "start"})

    carrier.wait_for_frames("message.pending.list", 1)
    answer = _wait_injection(carrier)
    assert answer["sent"] == [
        {
            "text": "[Fake daemon inbox batch cursor=cursor-pi-attach-1]\nm-1",
            "options": {"deliverAs": "followUp"},
        }
    ]

    assert all(
        "fetched" not in frame["params"]
        for frame in carrier.daemon.frames_for("message.pending.list")
    )
    (batch,) = carrier.daemon.frames_for("message.pending.batch")
    assert batch["params"]["actor"] == ACTOR
    assert batch["params"]["sessionRef"] == SESSION_REF
    # accepted != delivered: no reply/ack before the run actually settles.
    assert carrier.daemon.frames_for("message.reply") == []
    assert carrier.daemon.frames_for("message.ack") == []


def test_injection_is_the_daemon_batch_text_byte_for_byte(carrier: Carrier) -> None:
    sentinel = "[Harness Network inbox batch cursor=pi-attach]\nBYTE-EXACT-秘密"
    carrier.daemon.batch_text = sentinel
    carrier.daemon.pending.append(request_message("m-1", "must not be rendered"))
    carrier.command({"cmd": "start"})

    answer = _wait_injection(carrier)

    assert answer["sent"] == [
        {"text": sentinel, "options": {"deliverAs": "followUp"}}
    ]
    (frame,) = carrier.daemon.frames_for("message.pending.batch")
    assert frame["params"]["actor"] == ACTOR
    assert frame["params"]["sessionRef"] == SESSION_REF


def test_sender_metadata_is_not_rendered_again_by_pi(carrier: Carrier) -> None:
    sentinel = "[Daemon-rendered sender standing]\nBYTE-EXACT-来源"
    carrier.daemon.batch_text = sentinel
    message = request_message("m-1", "status?")
    message["from"] = "adapter:lark:hq-feishu"
    message["to"] = ACTOR
    message["origin"] = {
        "chatType": "p2p",
        "provider": "lark",
        "sender": {
            "displayName": "林懿伦",
            "owner": "bob.smith@example.com",
            "standing": "observed",
        },
    }
    carrier.daemon.pending.append(message)
    carrier.command({"cmd": "start"})
    answer = _wait_injection(carrier)

    assert answer["sent"][0]["text"] == sentinel



def test_two_pending_requests_batch_into_one_injection(carrier: Carrier) -> None:
    carrier.daemon.pending.append(request_message("m-1", "first?"))
    carrier.daemon.pending.append(request_message("m-2", "second?"))
    carrier.command({"cmd": "start"})
    answer = _wait_injection(carrier)

    assert len(answer["sent"]) == 1
    assert "m-1" in answer["sent"][0]["text"]
    assert "m-2" in answer["sent"][0]["text"]

    carrier.command({"cmd": "consumed"})
    carrier.command({"cmd": "agent_end"})
    carrier.command({"cmd": "settled"})
    acks = carrier.wait_for_frames("message.ack", 2)
    assert {f["params"]["messageId"] for f in acks} == {"m-1", "m-2"}
    assert carrier.daemon.frames_for("message.reply") == []


def test_completed_message_is_never_reinjected(carrier: Carrier) -> None:
    # The daemon keeps the row pending (no ack processed server-side here);
    # the carrier's own completion memory must still prevent a second turn.
    carrier.daemon.pending.append(request_message("m-1", "status?"))
    carrier.command({"cmd": "start"})
    answer = _wait_injection(carrier)
    carrier.command({"cmd": "consumed"})
    carrier.command({"cmd": "agent_end"})
    carrier.command({"cmd": "settled"})
    carrier.wait_for_frames("message.ack", 1)

    polls_before = len(carrier.daemon.frames_for("message.pending.list"))
    time.sleep(POLL_MS * 8 / 1000)
    answer = carrier.command({"cmd": "noop"})
    assert len(answer["sent"]) == 1
    assert len(carrier.daemon.frames_for("message.pending.list")) > polls_before


def test_outstanding_batch_blocks_second_injection(carrier: Carrier) -> None:
    carrier.daemon.pending.append(request_message("m-1", "first?"))
    carrier.command({"cmd": "start"})
    answer = _wait_injection(carrier)
    # A second message arrives while the first batch is mid-run.
    carrier.daemon.pending.append(request_message("m-2", "second?"))
    time.sleep(POLL_MS * 8 / 1000)
    answer = carrier.command({"cmd": "noop"})
    assert len(answer["sent"]) == 1

    # After the first batch completes, the second is injected next.
    carrier.command({"cmd": "consumed"})
    carrier.command({"cmd": "agent_end"})
    carrier.command({"cmd": "settled"})
    carrier.wait_for_frames("message.ack", 1)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        answer = carrier.command({"cmd": "noop"})
        if len(answer["sent"]) == 2:
            break
        time.sleep(0.05)
    assert "m-2" in answer["sent"][1]["text"]


def test_superseded_carrier_goes_quiet_and_never_reregisters(
    carrier: Carrier,
) -> None:
    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.list", 1)
    carrier.daemon.fail_next("message.pending.list", "SESSION_SUPERSEDED", times=100)

    time.sleep(POLL_MS * 10 / 1000)
    frames_before = len(carrier.daemon.frames)
    time.sleep(POLL_MS * 10 / 1000)
    assert len(carrier.daemon.frames) == frames_before


def test_stale_session_triggers_a_new_handshake(carrier: Carrier) -> None:
    """The poll lane greets the relay again before its next list."""

    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.list", 2)

    carrier.daemon.fail_next("message.pending.list", "STALE_SESSION")
    lists = len(carrier.daemon.frames_for("message.pending.list"))
    carrier.wait_for_frames("message.pending.list", lists + 2)
    methods = carrier.daemon.methods()
    rejected = [i for i, m in enumerate(methods) if m == "message.pending.list"][lists]
    following = methods.index("message.pending.list", rejected + 1)
    assert HELLO in methods[rejected + 1:following]


def test_daemon_down_backs_off_and_recovers(carrier: Carrier) -> None:
    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.list", 1)

    carrier.daemon.close()
    time.sleep(0.5)
    assert carrier.process.poll() is None

    carrier.daemon = FakeDaemon(carrier.state_dir)
    carrier.wait_for_frames("message.pending.list", 2, timeout=15.0)


def test_session_shutdown_stops_polling_without_unregistering(carrier: Carrier) -> None:
    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.list", 1)

    carrier.command({"cmd": "shutdown"})
    assert not [m for m in carrier.daemon.methods() if m.startswith("session.")]

    frames_before = len(carrier.daemon.frames)
    time.sleep(POLL_MS * 10 / 1000)
    assert len(carrier.daemon.frames) == frames_before


def test_dropped_queue_reinjects_then_completes(carrier: Carrier) -> None:
    carrier.daemon.pending.append(request_message("m-1", "status?"))
    carrier.command({"cmd": "start"})
    answer = _wait_injection(carrier)
    carrier.command({"cmd": "settled"})
    answer = carrier.command({"cmd": "noop"})
    assert len(answer["sent"]) == 2
    assert carrier.daemon.frames_for("message.reply") == []

    carrier.command({"cmd": "consumed"})
    carrier.command({"cmd": "agent_end"})
    carrier.command({"cmd": "settled"})
    (ack,) = carrier.wait_for_frames("message.ack", 1)
    assert ack["params"]["messageId"] == "m-1"


@pytest.mark.parametrize(
    ("member", "refusal"),
    [(False, "Invalid Pi member launch configuration"), (True, "Pi member identity is missing")],
)
def test_unmanaged_load_refuses_instead_of_running_without_a_carrier(
    tmp_path: Path, member: bool, refusal: str,
) -> None:
    """No worker identity: the extension refuses at load, with or without a member config."""

    rig = Carrier(tmp_path, managed=False, member=member)
    try:
        assert rig.process.wait(timeout=5) != 0
        assert refusal in rig.process.stderr.read()
        assert rig.daemon.frames == []
    finally:
        rig.stop()


def _wait_injection(carrier: Carrier, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    answer: dict[str, Any] = {}
    while time.monotonic() < deadline:
        answer = carrier.command({"cmd": "noop"})
        if answer.get("sent"):
            return answer
        time.sleep(0.05)
    raise TimeoutError(f"no injection; daemon saw {carrier.daemon.methods()}")


def test_a_message_arriving_mid_batch_is_injected_right_after_the_batch(
    carrier: Carrier,
) -> None:
    """Review 849 on #1155: completion injects the queued arrival at once."""

    carrier.daemon.pending.append(request_message("m-1", "first?"))
    carrier.command({"cmd": "start"})
    _wait_injection(carrier)
    carrier.daemon.pending.append(request_message("m-2", "second?"))
    time.sleep(POLL_MS * 5 / 1000)
    carrier.command({"cmd": "consumed"})
    carrier.command({"cmd": "agent_end"})
    finished = time.monotonic()
    carrier.command({"cmd": "settled"})

    deadline = finished + 10.0
    answer: dict[str, Any] = {}
    while time.monotonic() < deadline:
        answer = carrier.command({"cmd": "noop"})
        if len(answer["sent"]) >= 2:
            break
        time.sleep(0.02)
    assert len(answer["sent"]) == 2
    second = answer["sent"][1]["text"]
    assert "m-2" in second and "m-1" not in second
    assert time.monotonic() - finished < 1.5


def test_a_restart_rewake_injects_nothing_while_a_batch_is_in_flight(carrier: Carrier) -> None:
    """Review 849: a re-wake never re-injects a batch or the messages merely queued behind it."""

    carrier.daemon.pending.append(request_message("m-1", "first?"))
    carrier.command({"cmd": "start"})
    _wait_injection(carrier)
    carrier.daemon.pending.append(request_message("m-2", "second?"))
    time.sleep(POLL_MS * 5 / 1000)
    carrier.daemon.epoch = "epoch-2"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not carrier.daemon.refreshes_at("epoch-2"):
        time.sleep(0.02)
    assert carrier.daemon.refreshes_at("epoch-2")
    polls = len(carrier.daemon.frames_for("message.pending.list"))
    carrier.wait_for_frames("message.pending.list", polls + 6)

    assert len(carrier.command({"cmd": "noop"})["sent"]) == 1


def test_a_message_arriving_during_a_slow_batch_capture_is_not_lost(
    carrier: Carrier,
) -> None:
    """An arrival during the in-flight successor capture is not stranded."""

    carrier.daemon.pending.append(request_message("m-1", "first?"))
    carrier.command({"cmd": "start"})
    _wait_injection(carrier)
    carrier.daemon.pending.append(request_message("m-2", "second?"))
    time.sleep(POLL_MS * 5 / 1000)
    carrier.daemon.turn_delay["message.pending.batch"] = 0.4
    carrier.command({"cmd": "consumed"})
    carrier.command({"cmd": "agent_end"})
    arrival = threading.Timer(
        0.15,
        lambda: carrier.daemon.pending.append(request_message("m-3", "third?")),
    )
    arrival.start()
    carrier.command({"cmd": "settled"})
    arrival.join()

    deadline = time.monotonic() + 10.0
    texts: list[str] = []
    while time.monotonic() < deadline:
        answer = carrier.command({"cmd": "noop"})
        texts = [item["text"] for item in answer["sent"]]
        if any("m-3" in text for text in texts):
            break
        if len(answer["sent"]) >= 2 and "m-2" in texts[-1]:
            # m-2's batch is out; finish it so m-3 can follow.
            carrier.command({"cmd": "consumed"})
            carrier.command({"cmd": "agent_end"})
            carrier.command({"cmd": "settled"})
        time.sleep(0.05)
    assert any("m-3" in text for text in texts), texts


def test_a_tool_call_that_learns_superseded_silences_the_carrier(
    carrier: Carrier,
) -> None:
    """Review 849/851: a tool call that learns SESSION_SUPERSEDED stops both lanes."""

    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.list", 1)
    carrier.daemon.fail_next("message.ack", "SESSION_SUPERSEDED")
    carrier.command({"cmd": "tool", "name": "harness_ack", "args": {"messageId": "m-x"}})
    time.sleep(POLL_MS * 3 / 1000)
    frames_before = len(carrier.daemon.frames)
    time.sleep(POLL_MS * 10 / 1000)
    assert len(carrier.daemon.frames) == frames_before
