"""Doctor checks for route-session failures and recovery evidence."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.cli.commands.doctor.commands as doctor_module
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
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
        [{"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.failed", "errorCode": "SOMETHING_ELSE", "level": "error", "component": "daemon"}],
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
            {"ts": _route_session_ts(10), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED", "level": "error", "component": "daemon"},
            {"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.settled", "kind": "drop", "level": "info", "component": "daemon"},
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
            {"ts": _route_session_ts(10), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED", "level": "error", "component": "daemon"},
            {"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.settled", "kind": "create", "level": "info", "component": "daemon"},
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
            {"ts": _route_session_ts(10), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED", "level": "error", "component": "daemon"},
            {
                "ts": _route_session_ts(5),
                "event": "daemon.lifecycle.operation.settled",
                "kind": "create",
                "level": "error",
                "errorCode": "ROUTE_IO_FAILED",
                "component": "daemon",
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
                "level": "warn",
                "component": "inbox",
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
                "level": "warn",
                "component": "inbox",
            },
            {
                "ts": route_ts,
                "event": "daemon.lifecycle.operation.failed",
                "errorCode": "ROUTE_IO_FAILED",
                "level": "error",
                "component": "daemon",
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
                "level": "error",
                "component": "daemon",
            },
            {
                "ts": inbox_ts,
                "event": "inbox.fetch_receipt.publish_failed",
                "detail": "ZError: session closed",
                "level": "warn",
                "component": "inbox",
            },
            {
                "ts": create_ts,
                "event": "daemon.lifecycle.operation.settled",
                "kind": "create",
                "level": "info",
                "component": "daemon",
            },
            {
                "ts": last_route_ts,
                "event": "daemon.lifecycle.operation.failed",
                "errorCode": "ROUTE_IO_FAILED",
                "level": "error",
                "component": "daemon",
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
                "level": "warn",
                "component": "inbox",
            },
            {"ts": _route_session_ts(5), "event": "daemon.lifecycle.operation.settled", "kind": "create", "level": "info", "component": "daemon"},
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


_NON_OBJECT_LINES = ['"a bare string"', "42", "[1, 2]", "null", "true"]
_NAIVE_TS_LINE = '{"ts": "2026-12-08T00:00:00", "level": "info", "component": "daemon", "event": "x.naive"}'


def _write_lines(monkeypatch, tmp_path: Path, lines: list[str]) -> Path:
    """Write the daemon log as raw lines, so that a line can be anything at all."""

    state = tmp_path / "state"
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    path = state / "logs" / "daemon.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return state


def _shown_by_the_log_command(state: Path) -> list[str]:
    """The events ``mobe log`` shows for this state directory."""

    import mobe.cli.commands.common.services as services_module
    import mobe.cli.commands.log.history as history

    original = services_module.get_services
    services_module.get_services = lambda: SimpleNamespace(_state_dir=lambda: state)
    try:
        history.get_services = services_module.get_services
        entries, _skipped = history._read_log_history()
    finally:
        services_module.get_services = original
        history.get_services = original
    return [entry["event"] for entry in entries]


@pytest.mark.parametrize("line", _NON_OBJECT_LINES, ids=["string", "number", "array", "null", "true"])
def test_route_session_survives_a_log_line_that_is_json_but_not_an_object(
    monkeypatch, tmp_path: Path, line: str
) -> None:
    """A line that parses but has no fields must not take the whole report down.

    The check called ``.get`` on whatever ``json.loads`` returned, so one
    such line raised AttributeError and ``mobe doctor`` ended in a traceback
    with every other check lost. ``mobe log`` skips the line. KP-295.
    """

    state = _write_lines(monkeypatch, tmp_path, [json.dumps(_route_failure()), line])

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["routeIoFailed"] == 1
    assert _shown_by_the_log_command(state) == ["daemon.lifecycle.operation.failed"]


def test_route_session_survives_a_log_entry_whose_timestamp_has_no_zone(
    monkeypatch, tmp_path: Path
) -> None:
    """A timestamp without a zone cannot be placed on the window's timeline.

    Comparing it with the aware cutoff raised TypeError, which also ended the
    whole report. ``mobe log`` treats such a line as no entry. KP-295.
    """

    state = _write_lines(monkeypatch, tmp_path, [_NAIVE_TS_LINE, json.dumps(_route_failure())])

    check = doctor_module._route_session_doctor_check()

    assert check is not None
    assert check["status"] == "fail"
    assert check["metrics"]["routeIoFailed"] == 1
    assert _shown_by_the_log_command(state) == ["daemon.lifecycle.operation.failed"]


def test_route_session_counts_what_the_log_command_shows(monkeypatch, tmp_path: Path) -> None:
    """A line without a component is not a log entry: ``mobe log`` hides it, so the check must not count it.

    The two read the same file. If the check counted lines the log command
    cannot show, a row would name failures the user has no command to read.
    KP-295.
    """

    failure = _route_failure()
    del failure["component"]
    state = _write_lines(monkeypatch, tmp_path, [json.dumps(failure)])

    assert _shown_by_the_log_command(state) == []
    assert doctor_module._route_session_doctor_check() is None


def test_doctor_report_survives_a_malformed_log_line(monkeypatch, tmp_path: Path) -> None:
    """``mobe doctor`` returns its report; the route-session row is in it."""

    _write_lines(monkeypatch, tmp_path, [json.dumps(_route_failure()), '"a bare string"', "{not json"])

    result = run_doctor(monkeypatch, running_ps(None))

    rows = [item for item in result["checks"] if item["name"] == "route-session"]
    assert [item["status"] for item in rows] == ["fail"]
