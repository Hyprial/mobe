"""``mobe org create`` never loses the spaceId that finishes the same creation."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app as root_app
from mobe.kernel import ipc_errors
import mobe.cli.runtime.entry  # noqa: F401


SPACE_ID = "12345678-1234-4234-8234-123456789abc"
EXPLICIT = ("--space-id", SPACE_ID)
UNKNOWN = ipc_errors.SUBMIT_OUTCOME_UNKNOWN


@pytest.fixture
def create(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))

    def run(answer, *args):
        sent = []

        def request(method, params=None, **_kwargs):
            sent.append((method, params))
            if isinstance(answer, BaseException):
                raise answer
            return answer

        monkeypatch.setattr(support, "_daemon_request", request)
        result = CliRunner().invoke(root_app, ["org", "create", "Research", *args, "--json"])
        assert result.exit_code == 1, result.output
        (method, params), = sent
        assert method == "org.create"
        return json.loads(result.stdout), params["spaceId"]

    return run


@pytest.mark.parametrize("args", [(), EXPLICIT], ids=["generated", "explicit"])
@pytest.mark.parametrize("state", ["saved", "unknown"])
def test_a_stopped_creation_shows_its_cause_and_the_space_id(create, state, args):
    cause = "creation did not finish (AUTHORITY_UNREACHABLE: Lost reply)."
    reply, sent = create(support.CliError(UNKNOWN, cause, {"commitState": state}), *args)
    assert reply == {
        "ok": False, "code": UNKNOWN, "data": {"commitState": state, "spaceId": sent},
        "error": f"{cause} (to repeat this create, add --space-id {sent})",
    }


@pytest.mark.parametrize("args", [(), EXPLICIT], ids=["generated", "explicit"])
@pytest.mark.parametrize("error", [
    ipc_errors.IpcTimeoutError("late"), ipc_errors.DaemonDisconnectedError("gone"), ConnectionResetError("reset"),
], ids=lambda error: type(error).__name__)
def test_a_lost_answer_shows_the_space_id(create, error, args):
    reply, sent = create(error, *args)
    assert reply == {
        "ok": False, "code": UNKNOWN, "data": {"spaceId": sent},
        "error": f"org.create outcome is unknown; retry the same intent with --space-id {sent}",
    }


def test_any_error_after_the_request_shows_a_generated_space_id(create):
    reply, sent = create(support.CliError("unavailable", "storage is closing", {"reason": "closing"}))
    assert reply == {
        "ok": False, "code": "unavailable", "data": {"reason": "closing", "spaceId": sent},
        "error": f"storage is closing (to repeat this create, add --space-id {sent})",
    }


def test_an_unusable_answer_shows_a_generated_space_id(create):
    reply, sent = create(["not", "an", "object"])
    assert (reply["code"], reply["data"]) == ("INVALID_RESPONSE", {"spaceId": sent})
    assert f"--space-id {sent}" in reply["error"]


def test_an_ordinary_error_stays_unchanged_for_a_given_space_id(create):
    reply, sent = create(support.CliError("unavailable", "storage is closing", {"reason": "closing"}), *EXPLICIT)
    assert sent == SPACE_ID
    assert reply == {
        "ok": False, "code": "unavailable", "data": {"reason": "closing"}, "error": "storage is closing",
    }


@pytest.mark.parametrize("args", [(), EXPLICIT], ids=["generated", "explicit"])
@pytest.mark.parametrize("error_type", [ipc_errors.IpcTimeoutError, ipc_errors.DaemonUnavailableError])
def test_a_request_that_was_never_sent_has_nothing_to_repeat(create, error_type, args):
    error = error_type("no connection", before_send=True)
    reply, sent = create(error, *args)
    assert reply["code"] == error.code
    assert "outcome is unknown" not in reply["error"]
    assert "--space-id" not in reply["error"] and sent not in json.dumps(reply)


@pytest.mark.parametrize("args", [(), EXPLICIT], ids=["generated", "explicit"])
def test_an_operating_system_error_after_the_request_shows_the_space_id(create, args):
    reply, sent = create(OSError(995, "named pipe read failed"), *args)
    assert reply == {
        "ok": False, "code": UNKNOWN, "data": {"spaceId": sent},
        "error": f"org.create outcome is unknown; retry the same intent with --space-id {sent}",
    }


@pytest.mark.parametrize("args", [(), EXPLICIT], ids=["generated", "explicit"])
@pytest.mark.parametrize("error", [
    FileNotFoundError(2, "No such file or directory", "/nonexistent/daemon/python"),
    PermissionError(13, "Permission denied", "/nonexistent/daemon/python"),
], ids=lambda error: type(error).__name__)
def test_a_daemon_that_could_not_start_has_nothing_to_repeat(monkeypatch, tmp_path, error, args):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))

    def refuse(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(support, "ensure_listening", refuse)
    result = CliRunner().invoke(root_app, ["org", "create", "Research", *args, "--json"])
    assert result.exit_code == 1, result.output
    reply = json.loads(result.stdout)
    assert reply == {"ok": False, "error": str(error)}
    assert "outcome is unknown" not in reply["error"]
    assert "--space-id" not in reply["error"] and "spaceId" not in json.dumps(reply)
