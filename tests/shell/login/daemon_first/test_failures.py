"""Failures and Ctrl-C of a daemon-run first login.

Decision: daemon-first-z5-cli-failures-20261119.  Every terminal state of the
daemon's operation maps to one published error; a refusal of ``auth.login.begin``
is surfaced as the daemon wrote it; Ctrl-C sends exactly one
``auth.operation.cancel`` and, when the daemon answers that the identity is already
committed, ends with exit 130 and a notice instead of waiting on.
"""

from __future__ import annotations

import json

import pytest

from mobe.kernel import RequestPortError, ipc_errors

from .support import OPERATION_ID, answer


def _failure(world, result):
    payload = world.payload(result)
    assert result.exit_code == 1, (result.stdout, result.stderr)
    assert payload["ok"] is False
    return payload


@pytest.mark.parametrize(
    ("state", "code"),
    [
        ("denied", "ACCESS_DENIED"),
        ("expired", "DEVICE_CODE_EXPIRED"),
        ("cancelled", "CANCELLED"),
        ("unknown", "SUBMIT_OUTCOME_UNKNOWN"),
    ],
)
def test_a_terminal_state_maps_to_one_published_error(make_world, state, code):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [answer(state=state, stage="stopped", device=None, owner=None)]

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == code
    assert world.methods == ["ping", "auth.login.begin", "auth.operation.get"]
    assert world.launches == []


def test_a_stopped_daemon_after_the_commit_names_the_start_that_completes_it(make_world):
    world = make_world(cell="ownerless", phase="bootstrap")
    failure = {"code": "DAEMON_ERROR", "message": "the first login stopped before the daemon was serving"}
    world.answers["auth.operation.get"] = [answer(stage="stopped", failure=failure)]

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["identityCommitted"] is True
    assert payload["data"]["failure"] == failure
    assert payload["data"]["nextSteps"] == ["mobe daemon start"]


def test_a_wait_that_ends_without_a_terminal_stage_is_unknown_and_is_not_asked_again(make_world):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [answer(state="authenticated", stage="starting", device=None)]

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["stage"] == "starting"
    assert payload["data"]["nextSteps"] == ["mobe daemon status"]
    assert world.methods.count("auth.operation.get") == 1


@pytest.mark.parametrize("code", [ipc_errors.IDENTITY_CONFLICT, ipc_errors.OPERATION_IN_PROGRESS])
def test_a_refused_begin_is_the_daemons_answer_and_nothing_else_is_asked(make_world, code):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.login.begin"] = [RequestPortError(code, "daemon text", {"reason": "x"})]

    payload = _failure(world, world.login("--no-open"))

    assert (payload["code"], payload["error"], payload["data"]) == (code, "daemon text", {"reason": "x"})
    assert world.methods == ["ping", "auth.login.begin"]


def test_an_interrupt_sends_exactly_one_cancel_and_ends_as_interrupted(make_world):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [KeyboardInterrupt()]

    result = world.login("--no-open")

    payload = world.payload(result)
    assert result.exit_code == 1 and payload["code"] == "INTERRUPTED"
    assert world.methods == ["ping", "auth.login.begin", "auth.operation.get", "auth.operation.cancel"]
    assert world.calls[-1].params == {"operationId": OPERATION_ID}
    assert "cancelled" in result.stderr


@pytest.mark.parametrize("json_output", [True, False])
def test_an_interrupt_after_the_commit_exits_130_with_a_notice_and_does_not_wait(make_world, json_output):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [KeyboardInterrupt()]
    world.answers["auth.operation.cancel"] = [
        {"ok": True, "operationId": OPERATION_ID, "state": "authenticated", "cancelled": False,
         "reason": "identity-committed"}
    ]

    result = world.login("--no-open", json_output=json_output)

    assert result.exit_code == 130, (result.stdout, result.stderr)
    assert world.methods == ["ping", "auth.login.begin", "auth.operation.get", "auth.operation.cancel"]
    assert "the daemon is finishing" in result.stderr
    if json_output:
        payload = json.loads(result.stdout)
        assert payload["ok"] is False and payload["code"] == "INTERRUPTED"
        assert payload["data"]["identityCommitted"] is True
    else:
        assert result.stdout == ""


def test_a_cancel_that_cannot_be_sent_still_ends_the_command_once(make_world):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [KeyboardInterrupt()]
    world.answers["auth.operation.cancel"] = [ipc_errors.DaemonUnavailableError("gone")]

    result = world.login("--no-open")

    assert result.exit_code == 1 and world.payload(result)["code"] == "INTERRUPTED"
    assert world.methods.count("auth.operation.cancel") == 1


def _one_cancel(world, result, *, json_output=True):
    assert result.exit_code == 1, (result.stdout, result.stderr)
    if json_output:
        assert world.payload(result)["code"] == "INTERRUPTED"
    else:
        assert "login cancelled" in result.stderr
    assert world.methods == ["ping", "auth.login.begin", "auth.operation.cancel"]
    assert world.calls[-1].params == {"operationId": OPERATION_ID}


def test_an_interrupt_while_opening_the_browser_sends_exactly_one_cancel(make_world, monkeypatch):
    import mobe.core.app.login.flow as login_flow

    world = make_world(cell="ownerless", phase="bootstrap")

    def interrupted(url):
        raise KeyboardInterrupt

    monkeypatch.setattr(login_flow, "open_verification_uri", interrupted, raising=False)

    _one_cancel(world, world.login())


def test_an_interrupt_while_showing_the_code_sends_exactly_one_cancel(make_world, monkeypatch):
    from mobe.cli.commands.login import first_login

    world = make_world(cell="ownerless", phase="bootstrap")

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(first_login, "_show_device", interrupted)

    _one_cancel(world, world.login("--no-open", json_output=False), json_output=False)


@pytest.mark.parametrize(
    "failure",
    [ipc_errors.IpcTimeoutError("no answer"), ipc_errors.DaemonDisconnectedError("peer closed")],
    ids=["timeout", "disconnected"],
)
def test_a_wait_whose_transport_fails_is_an_unknown_outcome_and_is_not_retried(make_world, failure):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [failure]

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["nextSteps"] == ["mobe daemon status", "mobe login"]
    assert world.methods == ["ping", "auth.login.begin", "auth.operation.get"]


def test_serving_start_failure_in_launch_log_reports_real_code(make_world):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [
        answer(state="authenticated", stage="stopped", device=None)
    ]
    daemon_error_text = (
        "Managed networking requires a private Unix listener or a "
        "Windows loopback TCP listener; use forwarding=off for an "
        "isolated TCP lab."
    )
    (world.state / "daemon-launch.log").write_text(
        "mobe-launch-boundary:ca15c33a2a7446cd9a8418e8882ef402\n"
        + json.dumps(
            {
                "ok": False,
                "code": "FORWARDING_TARGET_INVALID",
                "error": daemon_error_text,
                "pid": 4242,
                "epoch": "epoch-serving",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == "FORWARDING_TARGET_INVALID"
    assert (
        payload["error"]
        == "the daemon stopped during serving start and reported FORWARDING_TARGET_INVALID"
    )
    assert daemon_error_text not in json.dumps(payload)
    assert "Managed networking requires" not in json.dumps(payload)
    assert payload["data"]["state"] == "authenticated"
    assert payload["data"]["stage"] == "stopped"
    assert payload["data"]["identityCommitted"] is True
    assert payload["data"]["nextSteps"] == ["mobe daemon start"]
    assert "logPath" not in payload["data"]
    assert str(world.state) not in json.dumps(payload)


def test_serving_start_failure_never_leaks_paths_or_exception_text_from_launch_log(make_world):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [
        answer(state="authenticated", stage="stopped", device=None)
    ]
    (world.state / "daemon-launch.log").write_text(
        "mobe-launch-boundary:ca15c33a2a7446cd9a8418e8882ef402\n"
        + json.dumps(
            {
                "ok": False,
                "code": "BOOTSTRAP_LIFECYCLE_FAILED",
                "error": "[Errno 13] Permission denied: '/home/alice/.mobe/secret.key'",
                "pid": 4242,
                "epoch": "epoch-serving",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == "BOOTSTRAP_LIFECYCLE_FAILED"
    assert (
        payload["error"]
        == "the daemon stopped during serving start and reported BOOTSTRAP_LIFECYCLE_FAILED"
    )
    assert "/home/alice" not in json.dumps(payload)
    assert "Errno 13" not in json.dumps(payload)
    assert payload["data"]["state"] == "authenticated"
    assert payload["data"]["stage"] == "stopped"
    assert payload["data"]["identityCommitted"] is True
    assert payload["data"]["nextSteps"] == ["mobe daemon start"]


@pytest.mark.parametrize(
    "log_content",
    [
        "mobe-launch-boundary:ca15c33a2a7446cd9a8418e8882ef402\n",
        json.dumps({"ok": False, "code": "FORWARDING_TARGET_INVALID", "error": "no boundary"}) + "\n",
        "mobe-launch-boundary:ca15c33a2a7446cd9a8418e8882ef402\n"
        + json.dumps(
            {
                "ok": False,
                "code": "FORWARDING_TARGET_INVALID",
                "error": "from another daemon",
                "pid": 999999,
            }
        )
        + "\n",
        "mobe-launch-boundary:ca15c33a2a7446cd9a8418e8882ef402\n"
        + json.dumps(
            {
                "ok": False,
                "code": "FORWARDING_TARGET_INVALID",
                "error": "missing pid field",
            }
        )
        + "\n",
    ],
    ids=["no-failure-line", "missing-boundary", "other-pid", "missing-pid"],
)
def test_serving_start_without_matching_launch_failure_stays_unknown(make_world, log_content):
    world = make_world(cell="ownerless", phase="bootstrap")
    world.answers["auth.operation.get"] = [
        answer(state="authenticated", stage="stopped", device=None)
    ]
    (world.state / "daemon-launch.log").write_text(log_content, encoding="utf-8")

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["identityCommitted"] is True
    assert payload["data"]["nextSteps"] == ["mobe daemon start"]


def test_serving_start_without_daemon_pid_stays_unknown(make_world):
    world = make_world(cell="ownerless", phase=None)
    world.answers["auth.operation.get"] = [
        answer(state="authenticated", stage="stopped", device=None)
    ]
    (world.state / "daemon-launch.log").write_text(
        "mobe-launch-boundary:ca15c33a2a7446cd9a8418e8882ef402\n"
        + json.dumps(
            {
                "ok": False,
                "code": "FORWARDING_TARGET_INVALID",
                "error": "stale launch failure",
                "pid": 4242,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    payload = _failure(world, world.login("--no-open"))

    assert payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["identityCommitted"] is True
    assert payload["data"]["nextSteps"] == ["mobe daemon start"]


def test_daemon_start_launch_log_summary_ignores_generic_failure_without_expected_pid(tmp_path):
    from mobe.cli.commands.common import daemon_start

    stream, capture, marker, offset = daemon_start._daemon_launch_capture(tmp_path)
    try:
        stream.write(
            (
                json.dumps(
                    {
                        "ok": False,
                        "code": "FORWARDING_TARGET_INVALID",
                        "error": "sensitive daemon detail",
                        "pid": 4242,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        summary = daemon_start._daemon_launch_log_summary(
            stream, marker=marker, offset=offset
        )
        assert summary == {
            "logAvailable": True,
            "daemonEvents": [],
            "recentLog": None,
        }
        assert "sensitive daemon detail" not in json.dumps(summary)
    finally:
        stream.close()
        capture.unlink(missing_ok=True)
