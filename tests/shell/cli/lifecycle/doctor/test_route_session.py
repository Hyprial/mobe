"""Doctor checks for route-session failures and recovery evidence."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import mobe.cli.commands.doctor.commands as doctor_module
from tests.shell.cli.lifecycle.doctor.doctor_support import doctor as run_doctor
from tests.shell.cli.lifecycle.doctor.doctor_support import running_ps


def _write_log(state: Path, entries: list[dict[str, Any]]) -> None:
    path = state / "logs" / "daemon.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n", encoding="utf-8")


def _point_at(monkeypatch, root: Path, entries: list[dict[str, Any]]) -> None:
    """Put the daemon log in the state directory at ``root / "state"`` and point the CLI at it."""

    state = root / "state"
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    _write_log(state, entries)


def _route_session_ts(minutes_ago: int) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    ).isoformat().replace("+00:00", "Z")


def test_route_session_doctor_check_is_ok_without_route_io_failures(monkeypatch, tmp_path: Path) -> None:
    _point_at(
        monkeypatch,
        tmp_path,
        [{"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.failed", "errorCode": "SOMETHING_ELSE"}],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "ok"
    assert check["metrics"]["routeIoFailed"] == 0


def test_route_session_doctor_check_fails_without_a_create_success_after(monkeypatch, tmp_path: Path) -> None:
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {"ts": _route_session_ts(10), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED"},
            {"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.settled", "kind": "drop"},
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["routeIoFailed"] == 1
    assert check["metrics"]["createSucceededAfterLastFailure"] is False


def test_route_session_doctor_check_warns_after_a_create_success(monkeypatch, tmp_path: Path) -> None:
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {"ts": _route_session_ts(10), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED"},
            {"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.settled", "kind": "create"},
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "warn"
    assert check["metrics"]["routeIoFailed"] == 1
    assert check["metrics"]["createSucceededAfterLastFailure"] is True


def test_route_session_doctor_check_is_unjudged_without_a_log(monkeypatch, tmp_path: Path) -> None:
    assert doctor_module._route_session_doctor_check() is None


def test_route_session_doctor_check_does_not_treat_an_error_settled_as_healed(monkeypatch, tmp_path: Path) -> None:
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {"ts": _route_session_ts(10), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED"},
            {
                "ts": _route_session_ts(5),
                "event": "daemon.lifecycle.operation.settled",
                "kind": "create",
                "level": "error",
                "errorCode": "ROUTE_IO_FAILED",
            },
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["createSucceededAfterLastFailure"] is False


def test_route_session_doctor_check_fails_on_inbox_fetch_receipt_session_closed(monkeypatch, tmp_path: Path) -> None:
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {
                "ts": _route_session_ts(10),
                "event": "inbox.fetch_receipt.publish_failed",
                "detail": "ZError: session closed",
            },
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["inboxFetchReceiptFailed"] == 1


def test_route_session_last_failure_is_the_newest_of_both_sources(monkeypatch, tmp_path: Path) -> None:
    """A later ROUTE_IO_FAILED must win over an earlier inbox failure.

    The inbox list only exists to widen the evidence; concatenating the lists
    and taking the last element reports the inbox timestamp whenever the
    inbox list is non-empty, even if the route failure is newer.
    """

    route_ts = _route_session_ts(5)
    inbox_ts = _route_session_ts(10)
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {
                "ts": inbox_ts,
                "event": "inbox.fetch_receipt.publish_failed",
                "detail": "ZError: session closed",
            },
            {
                "ts": route_ts,
                "event": "daemon.lifecycle.operation.failed",
                "errorCode": "ROUTE_IO_FAILED",
            },
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["metrics"]["lastFailureTs"] == route_ts


def test_route_session_interleaved_heal_then_newer_route_failure_is_fail(
    monkeypatch, tmp_path: Path,
) -> None:
    """A create heal is only a heal for failures before it.

    route fail -> inbox fail -> successful kind=create -> later route fail:
    the graph is blocked again (FAIL), and lastFailureTs is that last route
    failure.  This pins the downstream verdict independently of whichever
    timestamp field a future change decides to trust.
    """

    first_route_ts = _route_session_ts(20)
    inbox_ts = _route_session_ts(15)
    create_ts = _route_session_ts(10)
    last_route_ts = _route_session_ts(5)
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {
                "ts": first_route_ts,
                "event": "daemon.lifecycle.operation.failed",
                "errorCode": "ROUTE_IO_FAILED",
            },
            {
                "ts": inbox_ts,
                "event": "inbox.fetch_receipt.publish_failed",
                "detail": "ZError: session closed",
            },
            {
                "ts": create_ts,
                "event": "daemon.lifecycle.operation.settled",
                "kind": "create",
                "level": "info",
            },
            {
                "ts": last_route_ts,
                "event": "daemon.lifecycle.operation.failed",
                "errorCode": "ROUTE_IO_FAILED",
            },
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["createSucceededAfterLastFailure"] is False
    assert check["metrics"]["lastFailureTs"] == last_route_ts


def test_route_session_doctor_check_warns_after_an_inbox_heal(monkeypatch, tmp_path: Path) -> None:
    _point_at(
        monkeypatch,
        tmp_path,
        [
            {
                "ts": _route_session_ts(10),
                "event": "inbox.fetch_receipt.publish_failed",
                "detail": "ZError: session closed",
            },
            {"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.settled", "kind": "create", "level": "info"},
        ],
    )

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "warn"
    assert check["metrics"]["inboxFetchReceiptFailed"] == 1
    assert check["metrics"]["createSucceededAfterLastFailure"] is True


def _route_failure(minutes_ago: int = 5) -> dict[str, Any]:
    return {
        "ts": _route_session_ts(minutes_ago),
        "level": "error",
        "component": "daemon",
        "event": "daemon.lifecycle.operation.failed",
        "errorCode": "ROUTE_IO_FAILED",
    }


def test_route_session_reads_the_state_directory_the_log_command_reads(
    monkeypatch, tmp_path: Path
) -> None:
    """The daemon log is under the state directory, which need not be under the home.

    ``HARNESS_STATE_DIR`` moves it beside the home (the unit layout, the E2E
    runner). The check built ``<home>/state/logs`` on its own and found no
    file there, so a broken session was never reported. KP-294.
    """

    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    _write_log(state, [_route_failure()])

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["routeIoFailed"] == 1


def test_route_session_failure_outside_the_home_reaches_the_whole_report(
    monkeypatch, tmp_path: Path
) -> None:
    """A failure in the state directory beside the home is a row of ``mobe doctor``."""

    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    _write_log(state, [_route_failure()])

    result = run_doctor(monkeypatch, running_ps(None))

    rows = [item for item in result["checks"] if item["name"] == "route-session"]
    assert [item["status"] for item in rows] == ["fail"]


def test_route_session_still_reads_the_default_layout(monkeypatch, tmp_path: Path) -> None:
    """Without ``HARNESS_STATE_DIR`` the state directory is ``<home>/state``."""

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.delenv("HARNESS_STATE_DIR", raising=False)
    _write_log(home / "state", [_route_failure()])

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["routeIoFailed"] == 1
