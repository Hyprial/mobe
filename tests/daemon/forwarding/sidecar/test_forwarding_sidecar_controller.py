from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import pytest
from mobe.core.edge.services.forwarding import (
    FORWARD_PROTOCOL_VERSION,
    ForwardingSidecarController,
    ForwardingSidecarError,
)
from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies
from tests.daemon.forwarding.launch_home import direct_sidecar_home
from tests.support.windows_suite.host import pid_alive


FIXTURE = Path(__file__).resolve().parents[4] / 'tests/fixtures/network/fake_forwarding_sidecar.py'

#: The directory view the daemon-side tests pin: two org members, self excluded.
DIRECTORY = {
    "100.64.20.2": "tcPeerTwo",
    "100.64.20.3": "tcPeerThree",
}


def _slots(tmp_path: Path) -> list[str]:
    return [str(tmp_path / "slots/slot-00"), str(tmp_path / "slots/slot-01")]


def _up(tmp_path: Path) -> dict[str, object]:
    return {
        "v": FORWARD_PROTOCOL_VERSION, "requestId": "up-fixture",
        "op": "up",
        "keyFile": str(tmp_path / "device-key.json"),
        "membershipStore": str(tmp_path / 'membership.json'),
        "owner": "fixture", "deviceId": "device", "controlPort": 7448,
        "addressFile": str(tmp_path / "state/tailcat/address"),
        "inboundTarget": 'unix:' + str(tmp_path / 'zenoh.sock'),
        "peerPort": 7447,
        # The fixed slot pool is the only mapping shape (no legacy
        # per-peer loopback ports); every up carries its slots.
        "slots": _slots(tmp_path),
    }


@pytest.mark.parametrize('op', ['org-roster-evidence', 'org-roster-seal', 'org-roster-open'])
def test_reject_empty_local_roster_result(tmp_path: Path, op: str) -> None:
    receipt = tmp_path / 'commands.jsonl'
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)), _up(tmp_path),
        environ={'FAKE_FORWARD_RECEIPT': str(receipt), 'FAKE_INVALID_ORG_RESULT': '1'},
    )
    try:
        assert controller.org_read_local_capable
        with pytest.raises(ForwardingSidecarError) as exc:
            controller.membership_request(op, {})
        assert exc.value.code == 'BAD_REQUEST'
        assert controller.status() == ((), {})
        assert [json.loads(line)['op'] for line in receipt.read_text().splitlines()] == ['up', op, 'status']
    finally:
        controller.close()


def test_old_sidecar_never_receives_local_roster_commands(tmp_path: Path) -> None:
    receipt = tmp_path / 'commands.jsonl'
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)), _up(tmp_path),
        environ={'FAKE_FORWARD_RECEIPT': str(receipt)},
    )
    try:
        assert controller.org_read_local_capable is False
        for op in ('org-roster-evidence', 'org-roster-seal', 'org-roster-open', 'signed-roster-get', 'signed-roster-put'):
            with pytest.raises(ForwardingSidecarError) as exc:
                controller.membership_request(op, {})
            assert exc.value.code == 'PEER_UPGRADE_REQUIRED'
        assert controller.status() == ((), {})
        assert [json.loads(line)['op'] for line in receipt.read_text().splitlines()] == ['up', 'status']
    finally:
        controller.close()


def test_the_signed_list_needs_the_announced_capability(tmp_path: Path) -> None:
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)), _up(tmp_path),
        environ={'FAKE_FORWARD_RECEIPT': str(tmp_path / 'commands.jsonl'), 'FAKE_SIGNED_ROSTER': '1'},
    )
    try:
        assert controller._signed_roster_capable is True
    finally:
        controller.close()


def test_old_sidecar_startup_drops_retired_read_and_answers_roster(tmp_path: Path) -> None:
    receipt = tmp_path / "commands.jsonl"
    calls = []

    def roster(*args):
        calls.append(args)
        return {"seats": []}

    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)), _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(receipt), "FAKE_FORWARD_STARTUP_CALLBACKS": "1"},
        dm_roster_source=roster,
    )
    try:
        assert controller.status() == ((), {})
        assert calls == [("root", "child", "peer", {})]
        commands = [json.loads(line) for line in receipt.read_text().splitlines()]
        assert [cmd["op"] for cmd in commands] == ["up", "dm-roster-description", "status"]
        assert commands[1] == {
            "v": 8, "op": "dm-roster-description", "requestId": "dm-2", "description": {"seats": []},
        }
    finally:
        controller.close()


def test_controller_owns_v5_process_and_exact_map_lifecycle(tmp_path: Path, forwarding_slots) -> None:
    receipt = tmp_path / "receipt.jsonl"
    up = _up(tmp_path)
    if forwarding_slots.initial_tcp_specs:
        up["slots"] = list(forwarding_slots.initial_tcp_specs)
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        up,
        environ={"FAKE_FORWARD_RECEIPT": str(receipt)},
    )
    slot = (forwarding_slots.resolved_tcp_specs or _slots(tmp_path))[0]
    try:
        assert controller.status() == ((), {})
        assert controller.map_peer("100.64.20.2", "tcPeerTwo", slot) == slot
        assert controller.status() == (("100.64.20.2",), {"100.64.20.2": slot})
        assert not hasattr(controller, 'allow')
        controller.unmap_peer("100.64.20.2")
    finally:
        controller.close()

    commands = [json.loads(line) for line in receipt.read_text().splitlines()]
    assert commands[0] == up
    assert [item["op"] for item in commands] == [
        "up",
        "status",
        "map-peer",
        "status",
        "unmap-peer",
        "down",
    ]


@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        ("map_peer", ("peer-a", "tailcat://missing-tc-prefix", "/tmp/s/slot-00")),
    ],
)
def test_invalid_forwarding_values_are_rejected_locally_without_buffering(
    tmp_path: Path, operation: str, arguments: tuple[object, ...]
) -> None:
    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(receipt)},
        timeout=10.0,
    )
    try:
        started = time.monotonic()
        with pytest.raises(ForwardingSidecarError, match="BAD_REQUEST"):
            getattr(controller, operation)(*arguments)
        assert time.monotonic() - started < 1.0
        assert not controller._replies._waiters
        assert controller._replies._untagged_waiter is None
        commands = [json.loads(line) for line in receipt.read_text().splitlines()]
        assert [item["op"] for item in commands] == ["up"]
    finally:
        controller.close()


def test_derive_client_key_uses_v5_public_only_operation(tmp_path: Path) -> None:
    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(receipt)},
    )
    server_public = "nodekey:" + "a" * 64
    try:
        derived = controller.derive_client_key(server_public)
    finally:
        controller.close()
    assert derived.startswith("nodekey:") and derived != server_public
    commands = [json.loads(line) for line in receipt.read_text().splitlines()]
    derive = commands[1]
    assert derive["v"] == 8
    assert derive["op"] == "derive-client-key"
    assert derive["serverPublic"] == server_public
    assert isinstance(derive.get("requestId"), str) and derive["requestId"]
    assert "private" not in json.dumps(derive).lower()


@pytest.mark.parametrize("reply_id", ["missing", "wrong"])
def test_derive_client_key_rejects_uncorrelated_v5_reply(
    tmp_path: Path, reply_id: str
) -> None:
    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={
            "FAKE_FORWARD_RECEIPT": str(receipt),
            "FAKE_FORWARD_DERIVE_REQUEST_ID": reply_id,
        },
    )
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(controller, "_timeout", 0.1)
            with pytest.raises(ForwardingSidecarError, match="response timed out"):
                controller.derive_client_key("nodekey:" + "b" * 64)
    finally:
        controller.close()


def test_up_requires_the_v5_device_key_shape(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=f"protocol v{FORWARD_PROTOCOL_VERSION}"):
        ForwardingSidecarController(
            (sys.executable, str(FIXTURE)),
            {"v": 2, "op": "up", "resume": True},
            environ={"FAKE_FORWARD_RECEIPT": str(tmp_path / "r.jsonl")},
        )
    up = _up(tmp_path)
    del up["keyFile"]
    with pytest.raises(ValueError, match="keyFile"):
        ForwardingSidecarController(
            (sys.executable, str(FIXTURE)),
            up,
            environ={"FAKE_FORWARD_RECEIPT": str(tmp_path / "r.jsonl")},
        )


def test_reader_protocol_mismatch_is_sticky_and_names_both_versions(
    tmp_path: Path,
) -> None:
    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={
            "FAKE_FORWARD_RECEIPT": str(receipt),
            "FAKE_FORWARD_STATUS_NON_V5_ONCE": "1",
        },
        timeout=0.3,
    )
    try:
        for _attempt in range(2):
            started = time.monotonic()
            with pytest.raises(
                ForwardingSidecarError, match="expected v8, saw v4"
            ):
                controller.status()
            assert time.monotonic() - started < 0.2
    finally:
        controller.close()


def test_status_treats_a_missing_peers_key_as_no_peers_yet(tmp_path: Path) -> None:
    """A sidecar that omits the key answered "no mapped peer yet"."""

    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={
            "FAKE_FORWARD_RECEIPT": str(receipt),
            "FAKE_FORWARD_STATUS_OMITS_PEERS": "1",
        },
    )
    try:
        assert controller.status() == ((), {})
    finally:
        controller.close()


def test_only_the_relay_region_line_reaches_the_daemon_log(tmp_path: Path) -> None:
    """Why the sidecar kept or changed its relay must outlive the process."""

    def notes(line: str) -> list[str]:
        seen: list[str] = []
        controller = ForwardingSidecarController(
            (sys.executable, str(FIXTURE)),
            _up(tmp_path),
            environ={"FAKE_FORWARD_RECEIPT": str(tmp_path / "receipt.jsonl"), "FAKE_FORWARD_STDERR": line},
            on_relay_region=seen.append,
        )
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not controller.stderr_tail:
                time.sleep(0.01)
            assert controller.stderr_tail == (line,)
        finally:
            controller.close()
        return seen

    assert notes("mobe-tailcat: relay region kept: same as before") == ["relay region kept: same as before"]
    assert notes("mobe-tailcat: another diagnostic") == []


_REQUEST_LINE = (
    'control-log request {"op":"roster-fetch","id":"9f86d081","stage":"dial","dialMs":0,"totalMs":0,'
    '"bytesReceived":0,"code":"AUTHORITY_UNREACHABLE"}'
)
_SERVED_LINE = 'control-log served {"op":"none","id":"","frameMs":0,"answerMs":0,"code":"incomplete"}'


def test_control_lines_reach_the_daemon_log_and_stay_out_of_the_stderr_tail(tmp_path: Path) -> None:
    """A real stderr line becomes a log event; the tail keeps only real errors."""

    seen: list[tuple[str, dict[str, object]]] = []
    written = [
        f"mobe-tailcat: {_REQUEST_LINE}",
        f"mobe-tailcat: {_SERVED_LINE}",
        'mobe-tailcat: control-log omitted {"count":10}',
        "mobe-tailcat: control-log served someone@example.com",
        f"mobe-tailcat: {_SERVED_LINE.replace('incomplete', 'PRIVATE_MEMBER_123')}",
        "mobe-tailcat: a real error",
    ]
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(tmp_path / "receipt.jsonl"), "FAKE_FORWARD_STDERR": "\n".join(written)},
        on_control_line=lambda event, fields: seen.append((event, fields)),
    )
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not controller.stderr_tail:
            time.sleep(0.01)
        assert controller.stderr_tail == ("mobe-tailcat: a real error",)
    finally:
        controller.close()
    assert [event for event, _fields in seen] == [
        "forwarding.control.request", "forwarding.control.served", "forwarding.control.omitted",
        "forwarding.control.served",
    ]
    assert seen[3][1]["code"] == "OTHER"
    assert "PRIVATE_MEMBER_123" not in repr(seen)
    assert seen[0][1] == {
        "op": "roster-fetch", "id": "9f86d081", "stage": "dial", "dialMs": 0, "totalMs": 0,
        "bytesReceived": 0, "code": "AUTHORITY_UNREACHABLE",
    }


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"roster-fetch"', '"someone@example.com"'),
        ('"roster-fetch"', '"none"'),
        ('"9f86d081"', '"someone@"'),
        ('"dial"', '"elsewhere"'),
        ('"dialMs":0', '"dialMs":99999999999999999999'),
        ('"dialMs":0', '"dialMs":-1'),
        ('"dialMs":0', '"dialMs":true'),
        ('"dialMs":0', f'"dialMs":{"9" * 600}'),
        ('"dialMs":0,', ""),
        ('"dialMs":0', '"dialMs":0,"peer":"someone@example.com"'),
        ('"AUTHORITY_UNREACHABLE"', "7"),
        ("control-log request", "control-log unknown"),
    ],
)
def test_a_control_line_of_any_other_shape_is_dropped(old: str, new: str) -> None:
    from mobe.core.edge.services.forwarding.policy import control_log_entry

    assert control_log_entry(_REQUEST_LINE) is not None
    assert old in _REQUEST_LINE
    assert control_log_entry(_REQUEST_LINE.replace(old, new)) is None


def test_a_control_line_code_outside_the_list_is_logged_as_other() -> None:
    from mobe.core.edge.services.forwarding.policy import control_log_entry

    entry = control_log_entry(_REQUEST_LINE.replace("AUTHORITY_UNREACHABLE", "PRIVATE_MEMBER_123"))
    assert entry is not None
    assert entry[1]["code"] == "OTHER"


def test_an_op_the_daemon_does_not_know_is_logged_as_other() -> None:
    from mobe.core.edge.services.forwarding.policy import control_log_entry

    for line in (_REQUEST_LINE.replace("roster-fetch", "a-new-op"), _SERVED_LINE.replace('"none"', '"a-new-op"')):
        entry = control_log_entry(line)
        assert entry is not None
        assert entry[1]["op"] == "other"


def test_control_ops_match_the_sidecar_source() -> None:
    from mobe.core.edge.services.forwarding.policy import CONTROL_OPS

    package = Path(__file__).resolve().parents[4] / "sidecar/mobe-tailcat/internal/membership"
    source = "".join(path.read_text(encoding="utf-8") for path in package.glob("*.go"))
    names = dict(re.findall(r'\b(\w+Op)\s*=\s*"([a-z0-9-]+)"', source))
    case = re.search(r"func IsOp\(op string\) bool \{\s*switch op \{\s*case (.*?):\n", source)
    assert case is not None
    ops = {term.strip('"') if term.startswith('"') else names[term] for term in case.group(1).split(", ")}
    assert ops == CONTROL_OPS


def test_sidecar_stderr_is_retained_and_attached_to_a_status_fault(
    tmp_path: Path,
) -> None:
    """The sidecar's stderr is the only place a failure explains itself."""

    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={
            "FAKE_FORWARD_RECEIPT": str(receipt),
            "FAKE_FORWARD_STATUS_PEERS_BAD": "1",
            "FAKE_FORWARD_STDERR": "sidecar: cannot read node status",
        },
    )
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not controller.stderr_tail:
            time.sleep(0.01)
        assert controller.stderr_tail == ("sidecar: cannot read node status",)
        with pytest.raises(ForwardingSidecarError) as raised:
            controller.status()
        assert "invalid peers" in str(raised.value)
        assert "sidecar: cannot read node status" in str(raised.value)
    finally:
        controller.close()


def test_controller_snapshots_proxy_environment_but_strips_ts(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    original_popen = subprocess.Popen
    spawned = []
    def recording_popen(*args, **kwargs):
        spawned.append(dict(kwargs['env']))
        return original_popen(*args, **kwargs)
    monkeypatch.setattr(subprocess, 'Popen', recording_popen)
    receipt = tmp_path / "receipt.jsonl"
    environment = {
        "FAKE_FORWARD_RECEIPT": str(receipt),
        "TS_AUTHKEY": "must-not-reach-child",
        "HTTPS_PROXY": "http://fake-user:fake-proxy-secret@127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:10",
        "HTTP_PROXY": "http://127.0.0.1:11",
        "http_proxy": "http://127.0.0.1:12",
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "localhost",
        "ALL_PROXY": "socks5://must-not-reach-child",
        "all_proxy": "socks5://must-not-reach-child",
    }
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)), _up(tmp_path), environ=environment
    )
    controller.close()
    assert spawned == [controller.child_environment]
    assert "TS_AUTHKEY" not in spawned[0]
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"):
        assert controller.child_environment[key] == environment[key]
    environment["HTTPS_PROXY"] = "changed-after-launch"
    assert "fake-proxy-secret" in controller.child_environment["HTTPS_PROXY"]
    assert "ALL_PROXY" not in controller.child_environment
    assert "all_proxy" not in controller.child_environment
    assert "fake-proxy-secret" not in "\n".join(controller.stderr_tail)


def test_abnormal_exit_is_reported_without_waiting_for_next_discovery(
    tmp_path: Path,
) -> None:
    receipt = tmp_path / "receipt.jsonl"
    exits: list[int] = []
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={
            "FAKE_FORWARD_RECEIPT": str(receipt),
            "FAKE_FORWARD_EXIT_AFTER_READY": "17",
        },
        on_exit=exits.append,
    )
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and not exits:
        time.sleep(0.01)
    assert exits == [17]
    controller.close()


def test_controller_close_is_idempotent_and_owns_only_its_child(tmp_path: Path) -> None:
    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(receipt), **os.environ},
    )
    pid = controller.pid
    controller.close()
    controller.close()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            break
        time.sleep(0.01)
    else:
        raise AssertionError(f"owned sidecar pid {pid} survived close")


def test_daemon_starts_the_configured_candidate_sidecar_and_dials_the_slot_set(
    tmp_path: Path, monkeypatch, own_daemon_application, forwarding_slots
) -> None:
    home = direct_sidecar_home(tmp_path)
    receipt = tmp_path / "receipt.jsonl"
    up = _up(tmp_path)
    monkeypatch.setenv("MOBE_ZENOH_SLOT_POOL", "2")
    monkeypatch.setenv(
        "MOBE_FORWARDING_COMMAND", json.dumps([sys.executable, str(FIXTURE)])
    )
    monkeypatch.setenv("MOBE_FORWARDING_UP", json.dumps(up))
    monkeypatch.setenv("FAKE_FORWARD_RECEIPT", str(receipt))
    # Coexist default: without this pin the daemon would also dial the
    # command-directory mid-test.
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    app = own_daemon_application(DaemonApplication(
        state_dir=tmp_path / "daemon-state",
        socket_path=tmp_path / "daemon-state/daemon.sock",
        node_id="forward-node",
        mobe_home=home,
        owner="tester",
    **_deep_module_daemon_dependencies()))
    monkeypatch.setattr(app, "_tailcat_directory_peers", lambda: DIRECTORY)
    try:
        assert app._discover_peer_endpoints() == forwarding_slots.running
    finally:
        app._close()
    commands = [json.loads(line) for line in receipt.read_text(encoding="utf-8").splitlines()]
    assert [command["op"] for command in commands] == ["up", "status", "down"]
    if forwarding_slots.initial_tcp_specs:
        assert commands[0]["slots"] == list(forwarding_slots.initial_tcp_specs)
    else:
        assert commands[0]["slots"] == up["slots"]


def test_configured_sidecar_start_failure_is_logged_without_directory_fallback(
    tmp_path: Path, monkeypatch, own_daemon_application, forwarding_slots
) -> None:
    home = direct_sidecar_home(tmp_path)
    monkeypatch.setenv("MOBE_ZENOH_SLOT_POOL", "2")
    monkeypatch.setenv("MOBE_FORWARDING_COMMAND", '["/missing/candidate","forward"]')
    monkeypatch.setenv("MOBE_FORWARDING_UP", json.dumps(_up(tmp_path)))
    # Pin the discovery half off: a failing sidecar must not make the test
    # daemon dial anywhere else looking for endpoints.
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    app = own_daemon_application(DaemonApplication(
        state_dir=tmp_path / "daemon-state",
        socket_path=tmp_path / "daemon-state/daemon.sock",
        node_id="forward-node",
        mobe_home=home,
        owner="tester",
    **_deep_module_daemon_dependencies()))
    events: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        app,
        "_log",
        lambda _level, _component, event, **fields: events.append((event, fields)),
    )
    try:
        assert app._discover_peer_endpoints() == forwarding_slots.before_start
    finally:
        app._close()
    names = [event for event, _fields in events]
    # The first two events are synchronous and therefore deterministic: the
    # failure itself, then the bounded relaunch the supervisor schedules
    # (the relaunch timer is cancelled by _close; how many of its attempts
    # landed before that is timing and not asserted here).
    assert names[0] == "zenoh.forwarding.start_failed"
    assert events[0][1]["errorType"] == "FileNotFoundError"
    assert "zenoh.forwarding.restarting" in names
    restarting = [
        fields for event, fields in events if event == "zenoh.forwarding.restarting"
    ][0]
    assert restarting["reason"] == "start-failed"
    assert restarting["failures"] == 1
    assert isinstance(restarting["delaySeconds"], float)
    assert restarting["delaySeconds"] > 0


def test_empty_peers_omitted_by_the_sidecar():
    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {"v": 5, "event": "state"}
    assert controller.status() == ((), {})


@pytest.mark.parametrize("peers", [None, "100.64.20.2", [None], [{"peer": 1}]])
def test_explicit_invalid_peers_still_rejected(peers):
    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {"v": 5, "event": "state", "peers": peers}
    with pytest.raises(ForwardingSidecarError, match="invalid peers"):
        controller.status()


def test_status_parses_legacy_port_only_connection_telemetry() -> None:
    telemetry = {
        "ringCapacity": 16,
        "slots": [
            {
                "peer": "100.64.20.2",
                "mapPort": 43000,
                "closedCount": 2,
                "errorCounts": {"eof": 2, "reset": 1, "canceled": 1},
                "recent": [
                    {
                        "peer": "100.64.20.2",
                        "mapPort": 43000,
                        "bytesIn": 17,
                        "bytesOut": 19,
                        "durationMs": 23,
                        "closeSide": "peer",
                        "errors": {"in": "reset", "out": "canceled"},
                    }
                ],
            }
        ],
    }
    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {
        "v": 5,
        "event": "state",
        "peers": [{"peer": "100.64.20.2", "slot": "tcp:127.0.0.1:43000"}],
        "connectionTelemetry": telemetry,
    }

    assert controller.status() == (
        ("100.64.20.2",),
        {"100.64.20.2": "tcp:127.0.0.1:43000"},
    )
    assert controller.connection_telemetry == telemetry


def test_status_preserves_redacted_dial_failure_telemetry() -> None:
    telemetry = {
        "ringCapacity": 16,
        "slots": [
            {
                "peer": "100.64.20.2",
                "slot": "tcp:127.0.0.1:43000",
                "mapPort": 43000,
                "dialAttempts": 3,
                "dialFailures": 3,
                "dialFailureReasons": {
                    "timeout": 0,
                    "refused": 3,
                    "neterr": 0,
                    "other": 0,
                },
                "splicesEstablished": 0,
                "closedCount": 0,
                "closeReasons": {},
                "lastDialAtMs": 1792680000000,
                "lastDialError": "refused",
                "errorCounts": {},
                "recent": [],
            }
        ],
    }
    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {
        "v": 5,
        "event": "state",
        "peers": [],
        "connectionTelemetry": telemetry,
    }

    controller.status()

    assert controller.connection_telemetry == telemetry


def test_status_rejects_invalid_connection_telemetry() -> None:
    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {
        "v": 5,
        "event": "state",
        "peers": [],
        "connectionTelemetry": {"ringCapacity": 16, "slots": "not-a-list"},
    }

    with pytest.raises(ForwardingSidecarError, match="connection telemetry"):
        controller.status()


def _telemetry_for_slot(*, slot: object, map_port: object) -> dict:
    telemetry = _telemetry_with_errors(error_in="eof", error_out="canceled")
    telemetry_slot = telemetry["slots"][0]
    telemetry_slot["slot"] = slot
    telemetry_slot["mapPort"] = map_port
    telemetry_slot["recent"][0]["slot"] = slot
    telemetry_slot["recent"][0]["mapPort"] = map_port
    return telemetry


def test_status_accepts_v5_tcp_slot_and_numeric_port() -> None:
    telemetry = _telemetry_for_slot(slot="tcp:127.0.0.1:43000", map_port=43000)
    assert _status_for_telemetry(telemetry) == ((), {})


def test_status_accepts_v5_unix_slot_and_null_port() -> None:
    telemetry = _telemetry_for_slot(slot="/tmp/mobe/slot-00", map_port=None)
    assert _status_for_telemetry(telemetry) == ((), {})


def test_status_rejects_null_port_without_slot() -> None:
    telemetry = _telemetry_with_errors(error_in="eof", error_out="canceled")
    telemetry["slots"][0]["mapPort"] = None
    telemetry["slots"][0]["recent"][0]["mapPort"] = None
    with pytest.raises(ForwardingSidecarError, match="connection telemetry"):
        _status_for_telemetry(telemetry)


@pytest.mark.parametrize("slot", [None, 7, ""])
def test_status_rejects_non_string_or_empty_slot(slot: object) -> None:
    telemetry = _telemetry_for_slot(slot=slot, map_port=43000)
    with pytest.raises(ForwardingSidecarError, match="connection telemetry"):
        _status_for_telemetry(telemetry)


@pytest.mark.parametrize("map_port", [True, "43000", 1.5])
def test_status_rejects_non_integer_non_null_port(map_port: object) -> None:
    telemetry = _telemetry_for_slot(slot="tcp:127.0.0.1:43000", map_port=map_port)
    with pytest.raises(ForwardingSidecarError, match="connection telemetry"):
        _status_for_telemetry(telemetry)


def test_status_records_whether_the_sidecar_reported_peers():
    """An absent key must stay tellable from an explicit empty list."""

    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {"v": 5, "event": "state"}
    assert controller.status() == ((), {})
    assert controller.peers_reported is False

    controller._request = lambda *_: {"v": 5, "event": "state", "peers": []}
    assert controller.status() == ((), {})
    assert controller.peers_reported is True


def test_map_peer_slot_binds_and_reports_the_slot(tmp_path: Path) -> None:
    """Protocol v5: map-peer with a slot answers peer-mapped {peer, slot}."""

    receipt = tmp_path / "receipt.jsonl"
    up = _up(tmp_path)
    up["slots"] = ["/tmp/mobe-slots/slot-00", "/tmp/mobe-slots/slot-01"]
    up["slotHoldMs"] = 10000
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        up,
        environ={"FAKE_FORWARD_RECEIPT": str(receipt)},
    )
    try:
        assert (
            controller.map_peer(
                "100.64.20.2", "tcPeerTwo", slot="/tmp/mobe-slots/slot-00"
            )
            == "/tmp/mobe-slots/slot-00"
        )
        # The status peers entry carries the slot instead of a localPort.
        assert controller.status() == (
            ("100.64.20.2",),
            {"100.64.20.2": "/tmp/mobe-slots/slot-00"},
        )
        # A relative slot is rejected locally, before touching the wire.
        with pytest.raises(ForwardingSidecarError, match="BAD_REQUEST"):
            controller.map_peer("100.64.20.3", "tcPeerThree", slot="relative.sock")
        commands = [json.loads(line) for line in receipt.read_text().splitlines()]
        assert commands[0]["slots"] == up["slots"]
        map_commands = [item for item in commands if item["op"] == "map-peer"]
        assert len(map_commands) == 1
        assert map_commands[0].items() >= {
            "v": 8,
            "op": "map-peer",
            "peer": "100.64.20.2",
            "address": "tcPeerTwo",
            "slot": "/tmp/mobe-slots/slot-00",
        }.items()
        assert isinstance(map_commands[0].get("requestId"), str)
        assert map_commands[0]["requestId"]
    finally:
        controller.close()


def test_authority_map_peer_passes_the_slot_through(actor_host) -> None:
    from mobe.core.edge.services.forwarding import ForwardingControllerAuthority

    class _StubController:
        def map_peer(self, peer: str, address: str, slot: str) -> str:
            return slot

        def close(self) -> None:
            return None

    authority = ForwardingControllerAuthority(_StubController(), actor_host=actor_host)
    try:
        assert authority.map_peer("peer-a", "tcPeerTwo", "/tmp/slots/slot-00") == (
            "/tmp/slots/slot-00"
        )
    finally:
        authority.close()


def _telemetry_with_errors(*, error_in: object, error_out: object) -> dict:
    return {
        "ringCapacity": 16,
        "slots": [
            {
                "peer": "100.64.20.2",
                "mapPort": 43000,
                "closedCount": 1,
                "errorCounts": {"eof": 1},
                "recent": [
                    {
                        "peer": "100.64.20.2",
                        "mapPort": 43000,
                        "bytesIn": 17,
                        "bytesOut": 19,
                        "durationMs": 23,
                        "closeSide": "peer",
                        "errors": {"in": error_in, "out": error_out},
                    }
                ],
            }
        ],
    }


def _status_for_telemetry(connection_telemetry: object):
    controller = object.__new__(ForwardingSidecarController)
    payload = {"v": 5, "event": "state", "peers": []}
    if connection_telemetry is not None:
        payload["connectionTelemetry"] = connection_telemetry
    controller._request = lambda *_: payload
    return controller.status()


@pytest.mark.parametrize("side", ["in", "out"])
@pytest.mark.parametrize("value", [["x"], {"x": 1}, 7])
def test_recent_error_classes_reject_non_strings(side: str, value: object) -> None:
    other = "eof" if side == "out" else "reset"
    telemetry = _telemetry_with_errors(
        error_in=value if side == "in" else other,
        error_out=value if side == "out" else other,
    )

    with pytest.raises(ForwardingSidecarError, match="connection telemetry"):
        _status_for_telemetry(telemetry)


@pytest.mark.parametrize("value", ["eof", "reset", "timeout", "canceled", "other:custom"])
def test_recent_error_classes_accept_normalized_strings(value: str) -> None:
    telemetry = _telemetry_with_errors(error_in=value, error_out=value)

    assert _status_for_telemetry(telemetry) == ((), {})


def test_null_or_absent_connection_telemetry_is_accepted() -> None:
    assert _status_for_telemetry(None) == ((), {})
    controller = object.__new__(ForwardingSidecarController)
    controller._request = lambda *_: {"v": 5, "event": "state", "peers": []}
    assert controller.status() == ((), {})


def test_mobile_expose_lifecycle_and_capability_gate(tmp_path: Path) -> None:
    receipt = tmp_path / "receipt.jsonl"
    controller = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={"FAKE_FORWARD_RECEIPT": str(receipt), "FAKE_MOBILE_LOCAL": "1"},
    )
    try:
        assert controller.mobile_expose_capable is True
        assert controller.mobile_exposed_port is None
        target = "local:" + "3d" * 16
        result = controller.mobile_expose(7449, target)
        assert result == {"port": 7449, "target": target, "proxyProtocol": "v2"}
        assert controller.mobile_exposed_port == 7449

        with pytest.raises(ForwardingSidecarError) as tcp_err:
            controller.mobile_expose(7449, "tcp:127.0.0.1:8080")
        assert tcp_err.value.code == "BAD_REQUEST"

        with pytest.raises(ForwardingSidecarError) as conflict_err:
            controller.mobile_expose(7448, target)
        assert conflict_err.value.code == "PORT_IN_USE"

        controller.mobile_unexpose(7449)
        assert controller.mobile_exposed_port is None
    finally:
        controller.close()

    legacy_receipt = tmp_path / "legacy.jsonl"
    legacy = ForwardingSidecarController(
        (sys.executable, str(FIXTURE)),
        _up(tmp_path),
        environ={
            "FAKE_FORWARD_RECEIPT": str(legacy_receipt),
            "FAKE_FORWARD_NO_MOBILE_EXPOSE": "1",
        },
    )
    try:
        assert legacy.mobile_expose_capable is False
        with pytest.raises(ForwardingSidecarError) as unsup_err:
            legacy.mobile_expose(7449, f"unix:{tmp_path / 'mobile.sock'}")
        assert unsup_err.value.code == "SIDECAR_EXPOSE_UNSUPPORTED"
    finally:
        legacy.close()


def test_mobile_local_requires_negotiation_and_exact_target(tmp_path: Path) -> None:
    vectors = Path(__file__).resolve().parents[4] / "contract/sidecar-tailcat/mobile-local-v1.json"
    cases = json.loads(vectors.read_text())
    target = cases["valid"][0]
    for enabled in (False, True):
        receipt = tmp_path / f"local-{enabled}.jsonl"
        controller = ForwardingSidecarController(
            (sys.executable, str(FIXTURE)), _up(tmp_path),
            environ={"FAKE_FORWARD_RECEIPT": str(receipt), "FAKE_MOBILE_LOCAL": str(int(enabled))},
        )
        try:
            assert controller.mobile_expose_capable is enabled
            if enabled:
                for invalid in [*cases["invalid"], f"unix:{tmp_path / 'legacy.sock'}"]:
                    with pytest.raises(ForwardingSidecarError, match="BAD_REQUEST"):
                        controller.mobile_expose(7449, invalid)
                for valid in cases["valid"]:
                    assert controller.mobile_expose(7449, valid)["target"] == valid
                    controller.mobile_unexpose(7449)
            else:
                with pytest.raises(ForwardingSidecarError) as exc:
                    controller.mobile_expose(7449, target)
                assert exc.value.code == "SIDECAR_EXPOSE_UNSUPPORTED"
        finally:
            controller.close()
        commands = [json.loads(line) for line in receipt.read_text().splitlines()]
        assert [c["target"] for c in commands if c["op"] == "mobile-expose"] == (cases["valid"] if enabled else [])


def test_mobile_expose_rejects_another_listen_generation() -> None:
    controller = object.__new__(ForwardingSidecarController)
    controller._mobile_expose_capable = True
    controller._mobile_exposed_port = None
    controller._request = lambda *_: {"port": 7449, "target": "local:" + "a" * 32, "proxyProtocol": "v2"}
    with pytest.raises(ForwardingSidecarError, match="does not match"):
        controller.mobile_expose(7449, "local:" + "b" * 32)
    assert controller.mobile_exposed_port is None
