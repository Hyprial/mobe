from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from mobe.core.edge.services.forwarding import ForwardingControllerAuthority, ForwardingSidecarError
from mobe.core.edge.services.forwarding.authority import _MembershipSidecar, _SidecarReply
from mobe.core.edge.services.forwarding.controller import ForwardingSidecarController
from tests.support.runtime.parked_calls import (
    ParkedCall,
    assert_still_parked,
    release,
    returns_while_parked,
)


def test_native_sidecar_io_has_one_typed_owner_and_immutable_status(actor_host) -> None:
    calls: list[str] = []

    class Controller:
        pid = 123
        peers_reported = True

        def status(self):  # type: ignore[no-untyped-def]
            calls.append("status")
            return ("peer-a",), {}

        def map_peer(self, peer: str, address: str, slot: str) -> str:
            calls.append(f"map:{peer}:{address}:{slot}")
            return slot

        def unmap_peer(self, peer: str) -> None:
            calls.append(f"unmap:{peer}")

        def close(self) -> None:
            calls.append("close")

    owner = ForwardingControllerAuthority(Controller(), actor_host=actor_host)
    assert owner.pid == 123
    assert owner.status() == (("peer-a",), {})
    assert owner.peers_reported is True
    assert owner.map_peer("peer-a", "tailcat://peer-a", "/s/slot-00") == "/s/slot-00"
    owner.unmap_peer("peer-a")
    owner.close()
    assert calls == [
        "status", "map:peer-a:tailcat://peer-a:/s/slot-00", "unmap:peer-a", "close",
    ]


def test_blocked_native_call_keeps_close_ordered_behind_it(actor_host) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    class Controller:
        def status(self):  # type: ignore[no-untyped-def]
            entered.set()
            assert release.wait(2)
            calls.append("status")
            return (), {}

        def close(self) -> None:
            calls.append("close")

    owner = ForwardingControllerAuthority(Controller(), actor_host=actor_host)
    worker = threading.Thread(target=owner.status)
    worker.start()
    assert entered.wait(1)
    closed = threading.Event()
    closer = threading.Thread(target=lambda: (owner.close(), closed.set()))
    closer.start()
    assert not closed.wait(0.02)
    release.set()
    worker.join(2)
    closer.join(2)
    assert closed.is_set()
    assert calls == ["status", "close"]


def test_membership_calls_from_a_request_path_are_bounded_with_a_stable_code(actor_host) -> None:
    """A stalled membership command must not hang an IPC reply (0.5.5.1 hotfix).

    The sidecar I/O owner is serial and gave every membership command a 35s
    allowance; from a CLI request path (`invite-create`, redeem, status) that
    is past the CLI's 15s roundtrip.  A caller-supplied bound returns a
    ForwardingSidecarError with the stable MEMBERSHIP_SIDECAR_TIMEOUT code.

    #1975: judged by the event, not by "the error came within 2s".  The
    controller's command is parked until this test releases it, so it cannot
    finish on its own, and the error must surface while that command is still
    parked.  A slower machine changes only when the error surfaces.  A product
    that kept waiting for the command would not raise within the guard's
    bound, which fails with the command's state.  The command is released
    before close(), because the owner lane is serial and close() queues
    behind it.
    """
    import pytest

    from mobe.core.edge.services.forwarding import ForwardingSidecarError
    from mobe.kernel import ipc_errors
    from mobe.kernel.impl.contracts.channels.forwarding import (
        MEMBERSHIP_REPLY_MARGIN_SECONDS,
    )

    parked = ParkedCall()
    command_timeout = 0.05

    class Controller:
        def membership_request(self, op: str, params: dict, *, timeout=None) -> dict:  # type: ignore[type-arg]
            parked()
            return {"op": op, **params}

        def close(self) -> None:
            pass

    owner = ForwardingControllerAuthority(Controller(), actor_host=actor_host)
    try:
        with pytest.raises(ForwardingSidecarError) as caught:
            returns_while_parked(
                owner.membership_request,
                "invite-create",
                {"tailnetId": "t"},
                timeout=command_timeout,
                parked=parked,
                patience=command_timeout + MEMBERSHIP_REPLY_MARGIN_SECONDS,
                patience_name="command timeout + MEMBERSHIP_REPLY_MARGIN_SECONDS",
            )
        assert_still_parked(parked, "membership command")
        assert caught.value.code == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
        assert parked.entered.is_set()
    finally:
        release(parked)
        owner.close()


def test_membership_operations_log_durations_and_outcomes(actor_host) -> None:
    events: list[tuple[str, dict[str, object]]] = []
    actor_threads: set[int] = set()
    logger_threads: set[int] = set()

    def log(_level, event, **fields):
        logger_threads.add(threading.get_ident())
        events.append((event, fields))

    class Controller:
        def membership_request(self, op: str, params: dict, *, timeout=None) -> dict:  # type: ignore[type-arg]
            actor_threads.add(threading.get_ident())
            raise ForwardingSidecarError(
                f"{op} failed with {params}", code="FORWARD_PROTOCOL", cause="remote-error"
            )

        def close(self) -> None:
            pass

    owner = ForwardingControllerAuthority(Controller(), actor_host=actor_host, logger=log)
    params = {"organization": "private-org", "deviceId": "private-node", "member": "private-member"}
    try:
        with pytest.raises(ForwardingSidecarError):
            owner.membership_request("membership-status", params)
        with pytest.raises(ForwardingSidecarError):
            owner.membership_request("dm-roster", params)
        with pytest.raises(ForwardingSidecarError):
            owner.membership_request("invite-create", params)
    finally:
        owner.close()

    assert actor_threads and actor_threads.isdisjoint(logger_threads)
    assert logger_threads == {threading.get_ident()}
    assert [event for event, _fields in events] == ["forwarding.operation.finished"] * 3
    for event, fields in events:
        assert event == "forwarding.operation.finished"
        assert fields["operation"] in {"membership-status", "dm-roster", "invite-create"}
        assert fields["totalDurationMs"] >= fields["queueDurationMs"] >= 0
        assert fields["leg"] == fields["operation"]
        assert fields["outcome"] == "error"
        assert fields["code"] == "FORWARD_PROTOCOL"
        assert fields["cause"] == "remote-error"
        assert set(fields) == {
            "operation", "totalDurationMs", "queueDurationMs", "leg", "outcome", "code", "cause",
            "suppressed",
        }
        assert all(value not in repr(fields) for value in params.values())


def test_duration_logging_suppresses_repeated_outcomes_and_reports_the_count() -> None:
    events: list[tuple[str, dict[str, object]]] = []
    owner = object.__new__(ForwardingControllerAuthority)
    owner._logger = lambda _level, event, **fields: events.append((event, fields))
    owner._duration_logs = {}
    owner._guard = threading.Lock()
    command = _MembershipSidecar("operation", "membership-status", {}, 1.0, 1.0)
    reply = _SidecarReply()
    reply.admitted_at = 0.0
    reply.started_at = 0.5
    reply.leg = "membership-status"

    owner._log_operation(command, reply, None, 2.0)
    assert not events
    owner._log_operation(command, reply, None, 2.5)
    assert events[-1][1] == {
        "operation": "membership-status", "totalDurationMs": 2500.0, "queueDurationMs": 500.0,
        "leg": "membership-status", "outcome": "success", "suppressed": 0,
    }
    owner._log_operation(command, reply, ForwardingSidecarError(
        "failed", code="FORWARD_PROTOCOL", cause="remote-error",
    ), 3.0)
    owner._log_operation(command, reply, ForwardingSidecarError(
        "closed", code="FORWARD_PROTOCOL", cause="pipe-closed",
    ), 4.0)
    owner._log_operation(command, reply, ForwardingSidecarError(
        "failed", code="FORWARD_PROTOCOL", cause="remote-error",
    ), 14.0)

    assert len(events) == 3
    assert events[-1][1]["suppressed"] == 1


def test_failed_operations_log_each_error_code_and_count_them_apart() -> None:
    events: list[dict[str, object]] = []
    owner = object.__new__(ForwardingControllerAuthority)
    owner._logger = lambda _level, _event, **fields: events.append(fields)
    owner._duration_logs = {}
    owner._guard = threading.Lock()
    command = _MembershipSidecar("operation", "dm-roster", {}, 1.0, 1.0)
    reply = _SidecarReply()
    reply.admitted_at = 0.0

    unreachable = ForwardingSidecarError("private-peer", code="AUTHORITY_UNREACHABLE")
    owner._log_operation(command, reply, unreachable, 1.0)
    owner._log_operation(command, reply, ForwardingSidecarError("private-peer", code="MEMBER_CONFLICT"), 2.0)
    owner._log_operation(command, reply, RuntimeError("private-peer"), 3.0)
    owner._log_operation(command, reply, unreachable, 4.0)
    owner._log_operation(command, reply, unreachable, 12.0)

    assert [(fields["code"], fields["suppressed"]) for fields in events] == [
        ("AUTHORITY_UNREACHABLE", 0), ("MEMBER_CONFLICT", 0), ("RuntimeError", 0),
        ("AUTHORITY_UNREACHABLE", 1),
    ]
    assert "private-peer" not in repr(events)


def _logging_owner(events: list[dict[str, object]]) -> ForwardingControllerAuthority:
    owner = object.__new__(ForwardingControllerAuthority)
    owner._logger = lambda _level, _event, **fields: events.append(fields)
    owner._duration_logs = {}
    owner._guard = threading.Lock()
    return owner


def _failed_command() -> tuple[_MembershipSidecar, _SidecarReply]:
    reply = _SidecarReply()
    reply.admitted_at = 0.0
    return _MembershipSidecar("operation", "dm-roster", {}, 1.0, 1.0), reply


def _error_from_sidecar_frame(code: object, *, membership: bool) -> ForwardingSidecarError:
    """The error the real conversion builds from a sidecar error frame."""
    if not membership:
        return ForwardingSidecarController._forwarding_error({"event": "error", "code": code})
    controller = object.__new__(ForwardingSidecarController)
    controller._next = lambda _waiter, *, deadline: {"event": "error", "op": "dm-roster", "code": code}
    with pytest.raises(ForwardingSidecarError) as caught:
        controller._membership_response("dm-roster", "request", 1.0, None, 1.0)
    return caught.value


_PROBE_SOURCE = "internal/relay/probe.go"
_PROBE_ENV = ("TS_DEBUG_ADDR", "TS_DEBUG_DERP_WS_CLIENT", "TS_DEBUG_USE_DERP_HTTP")
_PROBE_ERRORS = {
    "INVALID_RELAY": "internal/relay/config.go",
    "RELAY_CERTIFICATE_INVALID": _PROBE_SOURCE,
    "RELAY_FORWARD_FAILED": _PROBE_SOURCE,
    "RELAY_UNREACHABLE": _PROBE_SOURCE,
}


@pytest.mark.parametrize("membership", [True, False], ids=["membership", "forwarding"])
@pytest.mark.parametrize("code, logged", [
    ("BAD_REQUEST", "BAD_REQUEST"),
    *((code, "OTHER") for code in _PROBE_ERRORS),
    ("MEMBER_CONFLICT", "MEMBER_CONFLICT"),
    ("SERVICE_UNAVAILABLE", "SERVICE_UNAVAILABLE"),
    ("PRIVATE_MEMBER_123", "OTHER"),
    (7, "OTHER"),
    (13800000000, "OTHER"),
    ("tcp://10.0.0.10:7447", "OTHER"),
    ("MEMBER_CONFLICT\nforged", "OTHER"),
    ("member_conflict", "OTHER"),
    ({"name": "private"}, "OTHER"),
])
def test_only_known_codes_from_a_sidecar_frame_reach_the_log(code, logged, membership) -> None:
    events: list[dict[str, object]] = []
    owner = _logging_owner(events)

    owner._log_operation(*_failed_command(), _error_from_sidecar_frame(code, membership=membership), 1.0)

    assert [fields["code"] for fields in events] == [logged]


@pytest.mark.parametrize("code", ["", 7])
def test_a_code_that_is_not_a_known_string_is_logged_as_other(code) -> None:
    events: list[dict[str, object]] = []
    owner = _logging_owner(events)

    owner._log_operation(*_failed_command(), ForwardingSidecarError("failed", code=code), 1.0)

    assert [fields["code"] for fields in events] == ["OTHER"]


def test_many_different_error_codes_share_one_log_entry_after_the_limit() -> None:
    from mobe.kernel import ipc_errors

    events: list[dict[str, object]] = []
    owner = _logging_owner(events)
    codes = sorted(ipc_errors.ALL_CODES)
    assert len(codes) > 100

    for code in codes:
        owner._log_operation(*_failed_command(), ForwardingSidecarError("failed", code=code), 1.0)
    owner._log_operation(*_failed_command(), ForwardingSidecarError("failed", code=codes[0]), 12.0)

    assert len(owner._duration_logs) == 65
    assert [fields["code"] for fields in events] == [*codes[:64], "OTHER", codes[0]]


def _sidecar_codes(path: str, source: str) -> set[str]:
    """The shared parser's INVALID_RELAY becomes BAD_REQUEST on the forward path."""
    calls = [f'errors.New("{code}")' for code, origin in _PROBE_ERRORS.items() if path == origin]
    if path == _PROBE_SOURCE:
        calls.extend(f'os.Getenv("{name}")' for name in _PROBE_ENV)
    for call in calls:
        assert source.count(call) == 1, (path, call)
        source = source.replace(call, "", 1)
    not_codes = {
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "MOBE_PROXY",
        "IN_TS_TEST", "TS_DEBUG_ALWAYS_USE_DERP",
    }
    if path == "internal/membership/runtime.go":
        not_codes.update({
            "NO_WRITE_MEMBER_CONFLICT", "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED",
            "NO_WRITE_INVITE_INVALID", "NO_WRITE_AUTHORITY_REQUIRED",
        })
    return set(re.findall(r'"([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"', source)) - not_codes


def test_every_code_in_the_sidecar_source_may_be_logged() -> None:
    from mobe.core.edge.services.forwarding.policy import SIDECAR_CODES
    from mobe.kernel import ipc_errors

    repo = Path(__file__).resolve().parents[4]
    contract = repo / "contract" / "sidecar-tailcat" / "relay-v1.jsonl"
    examples = [json.loads(line) for line in contract.read_text(encoding="utf-8").splitlines()]
    assert sorted(row["error"] for row in examples if row["ok"] is False) == sorted(_PROBE_ERRORS)
    root = repo / "sidecar" / "mobe-tailcat"
    sources = {
        path.relative_to(root).as_posix(): path
        for path in root.rglob("*.go") if not path.name.endswith("_test.go")
    }
    assert set(_PROBE_ERRORS.values()) <= sources.keys()
    codes = {
        code for name, path in sources.items()
        for code in _sidecar_codes(name, path.read_text(encoding="utf-8"))
    }
    assert {"MEMBER_CONFLICT", "BAD_REQUEST"} <= codes
    assert codes - SIDECAR_CODES - ipc_errors.ALL_CODES == set()


@pytest.mark.parametrize("name", [
    *_PROBE_ERRORS, *_PROBE_ENV, "RELAY_NEW_ERROR", "TS_DEBUG_NEW", "NO_WRITE_NEW_ERROR",
])
def test_relay_literals_elsewhere_still_require_a_known_code(name: str) -> None:
    from mobe.core.edge.services.forwarding.policy import SIDECAR_CODES
    from mobe.kernel import ipc_errors

    call = "os.Getenv" if name in _PROBE_ENV else "errors.New"
    codes = _sidecar_codes("internal/relay/other.go", f'{call}("{name}")')
    assert codes - SIDECAR_CODES - ipc_errors.ALL_CODES == {name}


def test_probe_source_does_not_hide_additional_literals() -> None:
    root = Path(__file__).resolve().parents[4] / "sidecar" / "mobe-tailcat"
    source = (root / _PROBE_SOURCE).read_text(encoding="utf-8")
    extra = 'return "RELAY_UNREACHABLE", "TS_DEBUG_ADDR", "RELAY_NEW_ERROR"'
    assert _sidecar_codes(_PROBE_SOURCE, source + extra) >= {
        "RELAY_UNREACHABLE", "TS_DEBUG_ADDR", "RELAY_NEW_ERROR",
    }


def test_membership_wait_budget_nests_inside_the_cli_roundtrip() -> None:
    """Request and background paths share operation budgets with explicit overrides."""
    from mobe.core.edge.services.forwarding.policy import membership_wait_seconds
    from mobe.kernel import MEMBERSHIP_BUDGETS

    assert membership_wait_seconds("invite-redeem", None) == 65
    assert membership_wait_seconds("invite-redeem", 60) == 60
    assert membership_wait_seconds("member-announce", None) == 35
    assert membership_wait_seconds("membership-status", None) == 10
    assert membership_wait_seconds("invite-redeem", 120) == 65
    assert MEMBERSHIP_BUDGETS["join-cli"].seconds > MEMBERSHIP_BUDGETS["join"].seconds
