"""E1: the pi attach carrier publishes its current run set on recovery.

The extension opens a turn before it consumes a batch and on ``agent_start``.
On the member handshake and on a daemon-generation change it reports exactly
that open run (with producer-local elapsed time) to the member relay, so a
daemon that lost its receipt ledger recovers the state without any inbox
traffic or extra model turn.

S9 decisions: the extension runs in member mode only.  The legacy refusal
cache (``METHOD_NOT_FOUND`` cached per daemon generation) and the heartbeat
``observationGap`` hint belonged to the session protocol and their tests went
with it; in member mode any refused refresh stays owed and fails the
handshake, which is retried.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.daemon.harnesses.pi.extension._pi_attach_support import (
    REPORT_TOKEN,
    SDK_AVAILABLE,
    TURN_ENDED,
    TURN_REFRESH,
    TURN_STARTED,
    Carrier,
    carrier_for,
    request_message,
)

pytestmark = pytest.mark.skipif(
    not SDK_AVAILABLE,
    reason="node and a pi installation (bundled typebox) are required",
)

CAPABILITIES = {
    "wholeSessionTurns": True,
    "preparation": True,
    "permissionWait": False,
    "producerActivity": False,
}


@pytest.fixture()
def carrier(tmp_path: Path):
    with carrier_for(tmp_path) as rig:
        yield rig


def _wait_until(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise TimeoutError("condition not reached")


def _wait_refreshes(carrier: Carrier, count: int) -> list[dict[str, Any]]:
    _wait_until(lambda: len(carrier.daemon.frames_for(TURN_REFRESH)) >= count)
    return [frame["params"] for frame in carrier.daemon.frames_for(TURN_REFRESH)]


def _refresh_at(carrier: Carrier, epoch: str) -> dict[str, Any]:
    _wait_until(lambda: bool(carrier.daemon.refreshes_at(epoch)))
    return carrier.daemon.refreshes_at(epoch)[0]


@pytest.mark.parametrize('failure', ['unset', 'missing', 'malformed'])
def test_invalid_member_config_cannot_fall_back_to_daemon(tmp_path: Path, failure: str):
    extra_env = {}
    if failure != 'unset':
        path = tmp_path / 'member.json'
        extra_env['MOBE_PI_MEMBER_CONFIG'] = str(path)
        if failure == 'malformed':
            path.write_text('{', encoding='utf8')
            path.chmod(0o600)
    rig = Carrier(tmp_path, member=False, extra_env=extra_env)
    try:
        assert rig.process.wait(timeout=5) != 0
        assert 'Invalid Pi member launch configuration' in rig.process.stderr.read()
        assert rig.daemon.methods() == []
    finally:
        rig.stop()


def test_member_reconnect_refreshes_live_turn_and_settles_once(carrier: Carrier):
    relay = worker = carrier.daemon
    worker.pending.append(request_message('m-1', 'status?'))
    carrier.command({'cmd': 'start'})
    _wait_until(lambda: bool(relay.accepted_turns), timeout=3)
    first, = relay.accepted_turns
    assert first[0] == 'started'
    _wait_until(lambda: bool(carrier.command({'cmd': 'noop'})['sent']))
    carrier.command({'cmd': 'consumed'})
    carrier.command({'cmd': 'agent_start'})
    relay.epoch = 'epoch-2'
    current = _refresh_at(carrier, 'epoch-2')
    run, = current['openRuns']
    assert (run['reportId'], run['phase']) == (first[1], 'executing')
    assert current['producerEpoch'] == relay.accepted_refreshes[0]['producerEpoch']
    carrier.command({'cmd': 'settled'})
    assert len(carrier.command({'cmd': 'settled'})['sent']) == 1
    assert relay.accepted_turns == [first, ('ended', first[1], 'completed')]
    carrier.command({'cmd': 'shutdown'})
    assert set(worker.wire_methods('worker')) == {'worker.channel.request'}
    assert all(method.startswith('agent.member.') for method in relay.wire_methods('relay'))
    assert worker.methods().count('message.pending.batch') == worker.methods().count('message.ack') == 1
    assert REPORT_TOKEN not in json.dumps([wire for role, wire in worker.wire if role == 'worker'])
    assert not [method for method in worker.methods() if method.startswith('session.')]


def test_registration_reports_an_empty_current_run_set(carrier: Carrier) -> None:
    carrier.command({"cmd": "start"})
    params = _wait_refreshes(carrier, 1)[0]

    assert params["actor"] and params["sessionRef"]
    assert params["schemaVersion"] == 1
    assert params["daemonEpoch"] == carrier.daemon.epoch
    assert params["openRuns"] == []
    assert params["seq"] == 0
    assert isinstance(params["producerEpoch"], str) and params["producerEpoch"]
    assert params["capabilities"] == CAPABILITIES
    assert carrier.daemon.frames_for(TURN_STARTED) == []
    assert carrier.daemon.frames_for("message.pending.batch") == []
    assert carrier.command({"cmd": "noop"})["sent"] == []


def test_reconnect_reports_the_open_run_with_elapsed_time(carrier: Carrier) -> None:
    carrier.command({"cmd": "start"})
    first = _wait_refreshes(carrier, 1)[0]
    carrier.command({"cmd": "agent_start"})
    carrier.wait_for_frames(TURN_STARTED, 1)
    open_id = carrier.daemon.frames_for(TURN_STARTED)[0]["params"]["reportId"]

    carrier.daemon.epoch = "epoch-2"
    params = _refresh_at(carrier, "epoch-2")

    assert len(params["openRuns"]) == 1
    row = params["openRuns"][0]
    assert row["reportId"] == open_id
    assert row["phase"] == "executing"
    assert row["elapsedMs"] >= 0
    assert params["seq"] > first["seq"]
    assert params["producerEpoch"] == first["producerEpoch"]
    assert first["daemonEpoch"] != params["daemonEpoch"]


def test_a_queued_turn_is_reported_as_preparation(carrier: Carrier) -> None:
    carrier.daemon.pending.append(request_message("m-1", "status?"))
    carrier.command({"cmd": "start"})
    carrier.wait_for_frames(TURN_STARTED, 1)
    _wait_until(lambda: bool(carrier.command({"cmd": "noop"})["sent"]))
    carrier.daemon.epoch = "epoch-2"
    params = _refresh_at(carrier, "epoch-2")

    assert [row["phase"] for row in params["openRuns"]] == ["prepared"]


def test_a_read_refused_by_a_new_epoch_closes_its_turn_and_is_repeated(carrier: Carrier) -> None:
    """Without a message in hand the turn is empty: it ends, and the message opens the next one."""

    carrier.daemon.turn_delay["message.pending.batch"] = 0.3
    carrier.daemon.pending.append(request_message("m-1", "status?"))
    carrier.command({"cmd": "start"})
    carrier.wait_for_frames("message.pending.batch", 1)
    carrier.daemon.epoch = "epoch-2"

    assert _refresh_at(carrier, "epoch-2")["openRuns"] == []
    _wait_until(lambda: bool(carrier.command({"cmd": "noop"})["sent"]))
    first, ended, second = carrier.daemon.accepted_turns
    assert (first[0], ended[:2], second[0]) == ("started", ("ended", first[1]), "started")
    assert second[1] != first[1]


def test_reconnect_after_the_turn_ended_reports_no_open_run(carrier: Carrier) -> None:
    carrier.command({"cmd": "start"})
    carrier.command({"cmd": "agent_start"})
    carrier.wait_for_frames(TURN_STARTED, 1)
    carrier.command({"cmd": "settled"})
    carrier.wait_for_frames(TURN_ENDED, 1)

    carrier.daemon.epoch = "epoch-2"
    assert _refresh_at(carrier, "epoch-2")["openRuns"] == []


def test_a_lost_initial_refresh_is_recovered_by_ordinary_polling(
    carrier: Carrier,
) -> None:
    carrier.daemon.fail_next(TURN_REFRESH, "DAEMON_BUSY", times=2)
    carrier.daemon.pending.append(request_message("m-1", "status?"))
    carrier.command({"cmd": "start"})

    _wait_until(lambda: len(carrier.daemon.frames_for(TURN_REFRESH)) >= 3)
    assert carrier.daemon.frames_for(TURN_REFRESH)[-1]["params"]["seq"] >= 2
    carrier.wait_for_frames("message.pending.batch", 1)
    deadline = time.monotonic() + 10.0
    sent: dict[str, Any] = {}
    while time.monotonic() < deadline:
        sent = carrier.command({"cmd": "noop"})
        if len(sent["sent"]) >= 1:
            break
        time.sleep(0.03)
    assert len(sent["sent"]) == 1
    carrier.wait_for_frames(TURN_STARTED, 1)


def test_stale_daemon_epoch_refusal_keeps_refresh_owed(carrier: Carrier, monkeypatch) -> None:
    relay = carrier.daemon._relay
    attempts = []

    def refuse_once(request_id, method, params):
        answer = relay(request_id, method, params)
        if method == TURN_REFRESH:
            attempts.append(params)
            if len(attempts) == 1:
                answer["result"].update(applied=False, rejectionReason="stale_daemon_epoch")
        return answer

    monkeypatch.setattr(carrier.daemon, "_relay", refuse_once)
    carrier.command({"cmd": "start"})
    _wait_refreshes(carrier, 2)
    polls = len(carrier.daemon.frames_for("message.pending.list"))
    _wait_until(lambda: len(carrier.daemon.frames_for("message.pending.list")) >= polls + 8)
    assert len(attempts) == 2
    assert attempts[1]["seq"] > attempts[0]["seq"]
    assert attempts[1]["daemonEpoch"] == carrier.daemon.epoch
    assert carrier.daemon.frames_for("message.pending.batch") == []
