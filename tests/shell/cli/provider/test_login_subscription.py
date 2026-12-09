"""``mobe provider login --subscription``: the daemon drives and waits.

The CLI asks ``user.provider.login`` to begin and then parks in
``user.provider.login.status`` with ``waitSeconds`` at most twice, in order: once
for the verification URL when the flow began without one, once for the end.  It
shows the URL and user code once, asks ``user.provider.login.cancel`` exactly
once on Ctrl-C, opens no browser and never polls.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mobe.cli.commands.common import support as _cli_support
from mobe.kernel import ipc_errors

from .conftest import SENTINEL, FakeDaemon, invoke

URL = "https://auth.example.test/device"
LOGIN = ["provider", "login", "codex", "--subscription"]
BEGIN = ("user.provider.login", {"provider": "codex", "kind": "subscription"})
WAIT = ("user.provider.login.status", {"operationId": "op1", "waitSeconds": 900})
CANCEL = ("user.provider.login.cancel", {"operationId": "op1"})


def flow(state: str, **extra: Any) -> dict[str, Any]:
    return {"operationId": "op1", "state": state, **extra}


WAITING = flow("waiting", verificationUrl=URL, userCode="ABCD-1234")


def answers(*queue: dict[str, Any]):  # type: ignore[no-untyped-def]
    pending = list(queue)

    def answer(_params: dict[str, Any]) -> dict[str, Any]:
        return pending.pop(0)

    return answer


def test_a_url_at_begin_is_shown_once_and_one_wait_reaches_the_end(daemon: FakeDaemon) -> None:
    daemon.answers["user.provider.login"] = WAITING
    daemon.answers["user.provider.login.status"] = answers(flow("done"))

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code == 0, result.output
    assert daemon.calls == [BEGIN, WAIT]
    assert json.loads(result.stdout) == {
        "ok": True, "provider": "codex", "operationId": "op1", "state": "done",
    }
    assert result.stderr.count(URL) == 1
    assert result.stderr.count("ABCD-1234") == 1


def test_text_mode_names_the_url_and_code(daemon: FakeDaemon) -> None:
    daemon.answers["user.provider.login"] = WAITING
    daemon.answers["user.provider.login.status"] = answers(flow("done"))

    result = invoke(LOGIN)

    assert result.exit_code == 0, result.output
    assert URL in result.stderr and "ABCD-1234" in result.stderr
    assert "codex" in result.stdout


def test_a_flow_that_begins_installing_waits_for_the_url_then_for_the_end(daemon: FakeDaemon) -> None:
    daemon.answers["user.provider.login"] = flow("installing")
    daemon.answers["user.provider.login.status"] = answers(WAITING, flow("done"))

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code == 0, result.output
    assert daemon.calls == [BEGIN, WAIT, WAIT]
    assert result.stderr.count(URL) == 1


def test_a_flow_done_at_begin_is_not_waited_on(daemon: FakeDaemon) -> None:
    daemon.answers["user.provider.login"] = flow("done")

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code == 0, result.output
    assert daemon.calls == [BEGIN]


@pytest.mark.parametrize("state", ["failed", "canceled"])
def test_a_failed_or_canceled_flow_is_ok_false(daemon: FakeDaemon, state: str) -> None:
    daemon.answers["user.provider.login"] = WAITING
    daemon.answers["user.provider.login.status"] = answers(flow(state))

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == ipc_errors.MODEL_AUTH_UNAVAILABLE
    assert payload["data"]["state"] == state
    assert CANCEL not in daemon.calls


def test_ctrl_c_cancels_the_flow_exactly_once(daemon: FakeDaemon) -> None:
    def interrupt(_params: dict[str, Any]) -> dict[str, Any]:
        raise KeyboardInterrupt

    daemon.answers["user.provider.login"] = WAITING
    daemon.answers["user.provider.login.status"] = interrupt
    daemon.answers["user.provider.login.cancel"] = {"operationId": "op1", "accepted": True}

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code != 0
    assert daemon.calls == [BEGIN, WAIT, CANCEL]


@pytest.mark.parametrize(
    "begin,waits",
    [
        (WAITING, [WAITING]),
        (flow("installing"), [flow("installing")]),
        (flow("installing"), [WAITING, WAITING]),
    ],
    ids=["end-wait-runs-out", "url-wait-runs-out", "second-wait-runs-out"],
)
def test_a_flow_still_open_after_its_waits_is_an_unknown_outcome(
    daemon: FakeDaemon, begin: dict[str, Any], waits: list[dict[str, Any]],
) -> None:
    daemon.answers["user.provider.login"] = begin
    daemon.answers["user.provider.login.status"] = answers(*waits)

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["operationId"] == "op1"
    assert daemon.calls == [BEGIN, *[WAIT] * len(waits)]


def test_the_wait_request_outlives_the_daemon_wait(
    monkeypatch: pytest.MonkeyPatch, daemon: FakeDaemon,
) -> None:
    timeouts: dict[str, Any] = {}

    def recording(method: str, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        timeouts.setdefault(method, kwargs.get("timeout"))
        return daemon(method, params)

    monkeypatch.setattr(_cli_support, "_daemon_request", recording)
    daemon.answers["user.provider.login"] = WAITING
    daemon.answers["user.provider.login.status"] = answers(flow("done"))

    result = invoke([*LOGIN, "--json"])

    assert result.exit_code == 0, result.output
    assert timeouts["user.provider.login.status"] == pytest.approx(915.0)


def test_subscription_refuses_stdin(daemon: FakeDaemon) -> None:
    result = invoke([*LOGIN, "--stdin", "--json"], stdin=SENTINEL)

    assert result.exit_code == 1
    assert daemon.calls == []
    assert json.loads(result.stdout)["code"] == ipc_errors.INVALID_ARGUMENT
