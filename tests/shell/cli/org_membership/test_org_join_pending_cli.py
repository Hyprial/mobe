"""Fake-clock and real-requester tests for CLI verified-invitation REQUEST_PENDING wait."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.org.member import commands as _member_commands
from mobe.cli.commands.org.member.render import (
    EARLIER_REQUEST_WAIT,
    INVITATION_NOT_SUBMITTED,
)
from mobe.core.domain.cells.kinds.org.network.request import requester as _requester_module
from mobe.core.domain.cells.kinds.org.network.request.address import decode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.invitations import MAX_AGE_MS, AccountInvitation
from mobe.core.domain.cells.kinds.org.org_directory.invite import InviteLink, encode_invite
from mobe.identity import bootstrap_yaml, default_bootstrap
from mobe.kernel import DaemonRequestError, MEMBERSHIP_BUDGETS, ipc_errors
from tests.daemon.org.network.request_mailbox.test_requester import ADDRESS, KEY, ORG_ID, PIN, Mailbox, rig


INVITATION_PENDING_IN_FLIGHT = "之前提交的加入申请仍在处理。"
WAITING_FOR_OWNER = "正在等组织所有者确认"
FIRST_ATTEMPT_UNCERTAIN = (
    "加入可能仍在后台进行；请先用 mobe org list 查看，若尚未加入，用同一条邀请再运行一次。"
)
THIS_INVITATION_NOT_SUBMITTED = "这条邀请的加入申请尚未提交；稍后用同一条邀请再运行一次。"
PENDING_LIMIT_STOPPED = (
    "组织所有者暂未确认，已停止等待。加入请求仍存在；请先用 mobe org list 查看，"
    "若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。"
)
PENDING_LIMIT_NOT_SUBMITTED = "组织所有者暂未确认，已停止等待。" + THIS_INVITATION_NOT_SUBMITTED
PENDING_INTERRUPTED = (
    "已停止等待。加入请求仍存在；请先用 mobe org list 查看，"
    "若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。"
)
PENDING_INTERRUPTED_UNCERTAIN = "已停止等待。" + FIRST_ATTEMPT_UNCERTAIN
PENDING_INTERRUPTED_NOT_SUBMITTED = "已停止等待。" + THIS_INVITATION_NOT_SUBMITTED
PENDING_TRANSPORT_TIMEOUT = (
    "等待回复超时，已停止等待。加入请求仍存在或已生效；请先用 mobe org list 查看，"
    "若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。"
)
PENDING_TRANSPORT_TIMEOUT_UNCERTAIN = "等待回复超时，已停止等待。" + FIRST_ATTEMPT_UNCERTAIN
PENDING_TRANSPORT_TIMEOUT_NOT_SUBMITTED = "等待回复超时，已停止等待。" + THIS_INVITATION_NOT_SUBMITTED
PENDING_DISCONNECTED = (
    "与本地服务连接断开，已停止等待。加入请求仍存在或已生效；请先用 mobe org list 查看，"
    "若尚未加入，稍后用同一条邀请再运行一次即可继续，不会重复提交。"
)
PENDING_DISCONNECTED_UNCERTAIN = "与本地服务连接断开，已停止等待。" + FIRST_ATTEMPT_UNCERTAIN
PENDING_DISCONNECTED_NOT_SUBMITTED = "与本地服务连接断开，已停止等待。" + THIS_INVITATION_NOT_SUBMITTED


LINK_V4 = "mobe-invite:v4:private-invitation"
LINK_V3 = "mobe-invite:v3:legacy-device-invite"
JOINED = {"org": "group-acme", "spaceId": "space-1", "steps": []}
PENDING = {"requestId": "req-1", "retryAfterMs": 5_000}
EARLIER = {"requestId": "earlier-1", "retryAfterMs": 65_000, "earlierRequest": True}


def _isolated_env(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    return home


def _fake_clock_join(
    monkeypatch,
    tmp_path: Path,
    answers: list[object],
    *,
    call_duration: float = 0.0,
    during_wait=None,
    status_fn=None,
):
    _isolated_env(monkeypatch, tmp_path)
    now = [1000.0]
    joins: list[object] = []
    sleeps: list[float] = []
    timeouts: list[float] = []
    restore_waits: list[float | None] = []
    status_kwargs: list[dict[str, object]] = []

    def monotonic() -> float:
        return now[0]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds
        if during_wait is not None:
            during_wait(len(sleeps), seconds)

    def request(method: str, params=None, **kwargs):
        if method == "onboarding.status":
            status_kwargs.append(dict(kwargs))
            if status_fn is not None:
                return status_fn(len(sleeps))
            return {
                "phase": "serving",
                "authenticated": True,
                "owner": "account-a",
                "username": "Alice",
                "deviceReady": True,
            }
        assert method == "org.join", method
        joins.append(params)
        timeouts.append(kwargs["timeout"])
        restore_waits.append(kwargs.get("restore_wait"))
        now[0] += call_duration
        if len(joins) > len(answers):
            pytest.fail(f"org.join called {len(joins)} times, expected at most {len(answers)}")
        answer = answers[len(joins) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return dict(answer)

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    monkeypatch.setattr(_member_commands, "sleep", sleep)
    monkeypatch.setattr(_member_commands, "monotonic", monotonic, raising=False)
    return SimpleNamespace(
        joins=joins,
        sleeps=sleeps,
        timeouts=timeouts,
        restore_waits=restore_waits,
        status_kwargs=status_kwargs,
        now=now,
    )


def test_verified_join_pending_then_success_shows_progress_every_20s(monkeypatch, tmp_path):
    budget = MEMBERSHIP_BUDGETS["join-cli"].seconds
    pending = _cli_support.CliError("REQUEST_PENDING", "pending", PENDING)
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [pending, pending, pending, pending, pending, JOINED],
        call_duration=1.0,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4])
    assert result.exit_code == 0, result.output
    assert seen.joins == [{"link": LINK_V4}] * 6
    assert seen.sleeps == [5.0] * 5
    assert seen.timeouts == [budget, budget - 6.0, budget - 12.0, budget - 18.0, budget - 24.0, budget - 30.0]
    assert result.stderr.count(WAITING_FOR_OWNER) == 2
    assert LINK_V4 not in result.output


def test_verified_join_pending_until_limit_never_sleeps_past_deadline(monkeypatch, tmp_path):
    budget = MEMBERSHIP_BUDGETS["join-cli"].seconds
    pending = _cli_support.CliError("REQUEST_PENDING", "pending", {"requestId": "req-1", "retryAfterMs": 35_000})
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [pending] * 10,
        call_duration=5.0,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload == {
        "ok": False,
        "code": "REQUEST_PENDING",
        "error": PENDING_LIMIT_STOPPED,
        "data": {"requestId": "req-1", "retryAfterMs": 35_000},
    }
    assert seen.now[0] - 1000.0 <= budget
    assert seen.sleeps == [35.0, 35.0]
    assert seen.timeouts == [120.0, 80.0, 40.0]
    assert all(t > 0 for t in seen.timeouts)


def test_verified_join_pending_then_refused_stops_immediately(monkeypatch, tmp_path):
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [
            _cli_support.CliError("REQUEST_PENDING", "pending", PENDING),
            _cli_support.CliError("INVITE_WITHDRAWN", "withdrawn"),
        ],
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == "INVITE_WITHDRAWN"
    assert len(seen.joins) == 2 and seen.sleeps == [5.0]


@pytest.mark.parametrize(
    ("changed", "expected_code"),
    [
        pytest.param({"owner": "account-b", "username": "Bob"}, "IDENTITY_CONFLICT", id="account-changed"),
        pytest.param({"authenticated": False, "owner": None}, "IDENTITY_CONFLICT", id="signed-out"),
        pytest.param({"authenticated": False}, "ACCOUNT_REQUIRED", id="session-ended"),
        pytest.param({"deviceReady": False}, "DEVICE_ENSURE_FAILED", id="device-not-ready"),
    ],
)
def test_verified_join_stops_if_account_or_device_changes_while_waiting(monkeypatch, tmp_path, changed, expected_code):
    def status(sleep_count: int):
        base = {"phase": "serving", "authenticated": True, "owner": "account-a", "username": "Alice", "deviceReady": True}
        return base if sleep_count == 0 else {**base, **changed}

    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED],
        status_fn=status,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == expected_code
    assert payload["error"].endswith(INVITATION_PENDING_IN_FLIGHT)
    assert INVITATION_NOT_SUBMITTED not in payload["error"]
    assert len(seen.joins) == 1 and seen.sleeps == [5.0]


def test_verified_join_stops_immediately_if_request_id_changes_unexpectedly(monkeypatch, tmp_path):
    changed = {"requestId": "req-other", "retryAfterMs": 5_000}
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [
            _cli_support.CliError("REQUEST_PENDING", "pending", PENDING),
            _cli_support.CliError("REQUEST_PENDING", "changed", changed),
            JOINED,
        ],
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False,
        "code": "REQUEST_PENDING",
        "error": "changed",
        "data": changed,
    }
    assert len(seen.joins) == 2 and seen.sleeps == [5.0]


def test_verified_join_earlier_request_then_pending_then_success(monkeypatch, tmp_path):
    own_pending = {"requestId": "own-2", "retryAfterMs": 5_000}
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [
            _cli_support.CliError("REQUEST_PENDING", "earlier", EARLIER),
            _cli_support.CliError("REQUEST_PENDING", "own", own_pending),
            _cli_support.CliError("REQUEST_PENDING", "own", own_pending),
            JOINED,
        ],
        call_duration=2.0,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, **JOINED}
    assert seen.sleeps == [65.0, 5.0, 5.0]
    assert seen.timeouts == [120.0, 118.0, 111.0, 104.0]
    assert EARLIER_REQUEST_WAIT in result.stderr
    assert WAITING_FOR_OWNER in result.stderr


def test_old_v3_invitation_does_not_loop_on_request_pending(monkeypatch, tmp_path):
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED],
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V3, "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False,
        "code": "REQUEST_PENDING",
        "error": "pending",
        "data": PENDING,
    }
    assert seen.joins == [{"link": LINK_V3}] and seen.sleeps == []


def test_verified_join_json_emits_single_stdout_object_and_stderr_progress(monkeypatch, tmp_path):
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED],
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 0, result.output
    stdout_lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(stdout_lines) == 1
    assert json.loads(stdout_lines[0]) == {"ok": True, **JOINED}
    stderr_events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    assert any(ev.get("detail") == WAITING_FOR_OWNER for ev in stderr_events)
    assert len(seen.joins) == 2


@pytest.mark.parametrize("where", ["first-request", "during-wait", "second-request"])
@pytest.mark.parametrize("json_output", [False, True])
def test_verified_join_ctrl_c_explains_state_truthfully(monkeypatch, tmp_path, where, json_output):
    def _interrupt(_n: int, _s: float) -> None:
        raise KeyboardInterrupt

    if where == "first-request":
        answers = [KeyboardInterrupt()]
        during_wait = None
        expected_text = PENDING_INTERRUPTED_UNCERTAIN
        expected_joins = 1
    elif where == "during-wait":
        answers = [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED]
        during_wait = _interrupt
        expected_text = PENDING_INTERRUPTED
        expected_joins = 1
    else:
        answers = [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), KeyboardInterrupt()]
        during_wait = None
        expected_text = PENDING_INTERRUPTED
        expected_joins = 2
    seen = _fake_clock_join(monkeypatch, tmp_path, answers, during_wait=during_wait)
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4] + (["--json"] if json_output else []))
    assert result.exit_code == 1
    assert expected_text in result.stderr
    assert "mobe org list" in expected_text
    if where == "first-request":
        assert "加入请求仍存在" not in result.stderr
    if json_output:
        assert json.loads(result.stdout) == {"ok": False, "code": "INTERRUPTED", "error": "operation interrupted"}
    else:
        assert result.stdout == ""
    assert len(seen.joins) == expected_joins


@pytest.mark.parametrize("when", ["first-request", "after-pending"])
@pytest.mark.parametrize("json_output", [False, True])
def test_verified_join_transport_timeout_reports_truthful_resumable_state(monkeypatch, tmp_path, when, json_output):
    timeout_exc = ipc_errors.IpcTimeoutError("timed out")
    answers = (
        [timeout_exc]
        if when == "first-request"
        else [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), timeout_exc]
    )
    _fake_clock_join(monkeypatch, tmp_path, answers)
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4] + (["--json"] if json_output else []))
    assert result.exit_code == 1
    expected = PENDING_TRANSPORT_TIMEOUT_UNCERTAIN if when == "first-request" else PENDING_TRANSPORT_TIMEOUT
    if json_output:
        payload = json.loads(result.stdout)
        assert payload["ok"] is False
        assert payload["code"] == ipc_errors.IPC_TIMEOUT
        assert payload["error"] == expected
    else:
        assert expected in result.stderr
    if when == "first-request":
        assert "加入请求仍存在" not in result.output
    assert "not joined" not in result.output.lower()


@pytest.mark.parametrize("stop_reason", ["interrupt", "limit"])
def test_real_requester_resumes_same_request_without_second_post(monkeypatch, tmp_path, stop_reason):
    """Real requester: after Ctrl+C or hitting the limit, the second run resumes the same requestId with one POST."""
    _isolated_env(monkeypatch, tmp_path)
    pasted = AccountInvitation.create(decode_address_v2(ADDRESS), int(datetime.now(UTC).timestamp() * 1000) + MAX_AGE_MS)
    box, joined_links = Mailbox(), []
    box.view["retry_after_ms"] = 5_000 if stop_reason == "limit" else 101
    port = rig(
        tmp_path,
        box,
        open_reply=lambda **kwargs: {},
        join=lambda value: joined_links.append(value) or {"org": "group-acme", "spaceId": ORG_ID, "steps": []},
    )
    expiry = int(datetime.now(UTC).timestamp() * 1000) + MAX_AGE_MS // 2
    workflow = bootstrap_yaml(default_bootstrap())
    granted_link = encode_invite(InviteLink(
        org="group-acme",
        space_id=ORG_ID,
        acl_space_id=f"{ORG_ID}-acl",
        inviter="alice",
        inviter_device="node-b",
        inviter_address="tcp://192.0.2.1:7447#psk",
        token="t" * 32,
        workflow_yaml=workflow,
        workflow_sha256=hashlib.sha256(workflow.encode()).hexdigest(),
        expires_at=datetime.fromtimestamp(expiry / 1000, UTC).isoformat(),
        tailnet={
            "version": 3,
            "tailnetId": ORG_ID,
            "inviteId": "fixture-invite",
            "token": "t" * 43,
            "expiresAtMs": expiry,
            "authority": {
                "owner": "alice",
                "deviceId": "node-b",
                "masterPublic": "nodekey:" + "a" * 64,
                "serverPublic": PIN,
                "address": "tcp://192.0.2.1:7447#psk",
                "controlPort": 7448,
            },
        },
    ))
    own_mark = f"mobe-account-grant:v4:{pasted.nonce('test-sub', 'alice', KEY)}:"
    now = [datetime.now(UTC).timestamp()]
    first_run = [True]
    sleeps: list[float] = []

    def daemon_request(method: str, params=None, **_kwargs):
        if method == "onboarding.status":
            return {"phase": "serving", "authenticated": True, "owner": "account-a", "username": "Alice", "deviceReady": True}
        assert method == "org.join"
        if stop_reason == "limit" and first_run[0]:
            now[0] += 55.0
        try:
            return port.accept_invitation(params["link"])
        except DaemonRequestError as err:
            raise _cli_support.CliError(err.code, str(err), err.data) from err

    monkeypatch.setattr(_cli_support, "_daemon_request", daemon_request)
    monkeypatch.setattr(_member_commands, "monotonic", lambda: now[0], raising=False)
    monkeypatch.setattr(_requester_module.time, "time", lambda: now[0])
    if stop_reason == "interrupt":
        monkeypatch.setattr(_member_commands, "sleep", lambda _s: (_ for _ in ()).throw(KeyboardInterrupt()))
    else:
        monkeypatch.setattr(_member_commands, "sleep", lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)))

    first = CliRunner().invoke(_cli_root_app, ["org", "join", pasted.link, "--json"])
    assert first.exit_code == 1
    first_payload = json.loads(first.stdout)
    if stop_reason == "interrupt":
        assert first_payload["code"] == "INTERRUPTED"
        assert PENDING_INTERRUPTED in first.stderr
    else:
        assert first_payload["code"] == "REQUEST_PENDING"
        assert first_payload["error"] == PENDING_LIMIT_STOPPED
        assert len(box.reads) >= 2
        assert len(sleeps) >= 1
    assert len(box.posts) == 1
    stored_files = list((tmp_path / "state" / "org" / "request-mailbox" / "outgoing").glob("*.json"))
    assert len(stored_files) == 1
    first_request_id = json.loads(stored_files[0].read_text())["requestId"]

    first_run[0] = False
    box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
    port.open_reply = lambda **kwargs: {"payload": own_mark + granted_link, "expiresAtMs": expiry}
    now[0] += 60.0
    monkeypatch.setattr(_member_commands, "sleep", lambda _s: None)

    second = CliRunner().invoke(_cli_root_app, ["org", "join", pasted.link, "--json"])
    assert second.exit_code == 0, (second.stdout, second.stderr)
    assert json.loads(second.stdout)["spaceId"] == ORG_ID
    assert len(box.posts) == 1
    assert joined_links == [granted_link]
    assert box.reads[-1] == first_request_id


@pytest.mark.parametrize("json_output", [False, True])
def test_verified_join_ctrl_c_in_earlier_wait_says_not_submitted(monkeypatch, tmp_path, json_output):
    def _interrupt(_n: int, _s: float) -> None:
        raise KeyboardInterrupt

    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "earlier", EARLIER), JOINED],
        during_wait=_interrupt,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4] + (["--json"] if json_output else []))
    assert result.exit_code == 1
    assert PENDING_INTERRUPTED_NOT_SUBMITTED in result.stderr
    assert "加入请求仍存在" not in result.stderr
    assert seen.joins == [{"link": LINK_V4}]


@pytest.mark.parametrize("after_kind", ["earlier", "pending"])
def test_verified_join_ctrl_c_in_account_check_is_covered_by_loop_handler(monkeypatch, tmp_path, after_kind):
    first_err = EARLIER if after_kind == "earlier" else PENDING

    def status_fn(sleep_count: int):
        if sleep_count >= 1:
            raise KeyboardInterrupt
        return {"phase": "serving", "authenticated": True, "owner": "account-a", "username": "Alice", "deviceReady": True}

    _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "pending", first_err), JOINED],
        status_fn=status_fn,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 1
    expected = PENDING_INTERRUPTED_NOT_SUBMITTED if after_kind == "earlier" else PENDING_INTERRUPTED
    assert expected in result.stderr


@pytest.mark.parametrize("case", ["timeout-after-earlier", "limit-after-earlier"])
def test_verified_join_after_earlier_wait_uses_uncertain_or_not_submitted(monkeypatch, tmp_path, case):
    if case == "timeout-after-earlier":
        _fake_clock_join(
            monkeypatch,
            tmp_path,
            [
                _cli_support.CliError("REQUEST_PENDING", "earlier", EARLIER),
                ipc_errors.IpcTimeoutError("timed out"),
            ],
        )
        result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["code"] == ipc_errors.IPC_TIMEOUT
        assert payload["error"] == PENDING_TRANSPORT_TIMEOUT_UNCERTAIN
        assert "加入请求仍存在" not in payload["error"]
    else:
        seen = _fake_clock_join(
            monkeypatch,
            tmp_path,
            [_cli_support.CliError("REQUEST_PENDING", "earlier", EARLIER), JOINED],
            during_wait=lambda _n, _s: seen.now.__setitem__(0, seen.now[0] + 500.0),
        )
        result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["code"] == "REQUEST_PENDING"
        assert payload["error"] == PENDING_LIMIT_NOT_SUBMITTED
        assert "加入请求仍存在" not in payload["error"]
        assert seen.joins == [{"link": LINK_V4}]


@pytest.mark.parametrize("when", ["first-request", "after-earlier", "after-pending"])
@pytest.mark.parametrize("json_output", [False, True])
def test_verified_join_disconnect_reports_truthful_resumable_state(monkeypatch, tmp_path, when, json_output):
    disc = ipc_errors.DaemonDisconnectedError("daemon closed")
    if when == "first-request":
        answers = [disc]
        expected = PENDING_DISCONNECTED_UNCERTAIN
    elif when == "after-earlier":
        answers = [_cli_support.CliError("REQUEST_PENDING", "earlier", EARLIER), disc]
        expected = PENDING_DISCONNECTED_UNCERTAIN
    else:
        answers = [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), disc]
        expected = PENDING_DISCONNECTED
    _fake_clock_join(monkeypatch, tmp_path, answers)
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4] + (["--json"] if json_output else []))
    assert result.exit_code == 1
    assert "mobe org list" in expected
    if json_output:
        payload = json.loads(result.stdout)
        assert payload["ok"] is False
        assert payload["code"] == ipc_errors.DAEMON_DISCONNECTED
        assert payload["error"] == expected
    else:
        assert expected in result.stderr
    if when != "after-pending":
        assert "加入请求仍存在" not in result.output


def test_verified_join_late_earlier_request_keeps_30s_floor(monkeypatch, tmp_path):
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "earlier", EARLIER), JOINED],
        call_duration=110.0,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 0, result.output
    assert seen.sleeps == [65.0]
    assert seen.timeouts == [120.0, 30.0]


def test_verified_join_caps_restore_wait_and_timeout_within_remaining_budget(monkeypatch, tmp_path):
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED],
        call_duration=108.0,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 0, result.output
    assert seen.timeouts == [120.0, 7.0]
    assert seen.restore_waits == [0.0, 0.0]
    in_loop_status = seen.status_kwargs[-1]
    assert in_loop_status["timeout"] == 7.0
    assert in_loop_status["restore_wait"] == 0.0
    assert in_loop_status["timeout"] + in_loop_status["restore_wait"] <= 7.0


def test_verified_join_retries_daemon_restoring_in_account_check_without_signin_notice(monkeypatch, tmp_path):
    restoring_left = [2]

    def status_fn(sleep_count: int):
        if sleep_count >= 1 and restoring_left[0] > 0:
            restoring_left[0] -= 1
            raise ipc_errors.DaemonRestoringError("daemon is restoring")
        return {"phase": "serving", "authenticated": True, "owner": "account-a", "username": "Alice", "deviceReady": True}

    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED],
        status_fn=status_fn,
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, **JOINED}
    assert seen.sleeps == [5.0, 0.25, 0.25]
    assert "请检查登录状态" not in result.stderr


def test_verified_join_retries_daemon_restoring_on_join_and_refused_join_counts_as_not_sent(monkeypatch, tmp_path):
    restoring = ipc_errors.DaemonRestoringError("daemon is restoring")
    seen = _fake_clock_join(
        monkeypatch,
        tmp_path,
        [restoring, restoring, JOINED],
    )
    result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, **JOINED}
    assert seen.sleeps == [0.25, 0.25]
    assert len(seen.joins) == 3
    expected_first = f"正在加入组织，最多约 {MEMBERSHIP_BUDGETS['join-cli'].seconds:g} 秒；可能要等组织所有者的设备确认。"
    assert result.stderr.count(expected_first) == 1
    assert expected_first not in result.stdout

    def _interrupt(_n: int, _s: float) -> None:
        raise KeyboardInterrupt

    _fake_clock_join(
        monkeypatch,
        tmp_path,
        [restoring, JOINED],
        during_wait=_interrupt,
    )
    interrupted = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
    assert interrupted.exit_code == 1
    assert PENDING_INTERRUPTED_NOT_SUBMITTED in interrupted.stderr
    assert "加入请求仍存在" not in interrupted.stderr


@pytest.mark.parametrize("where", ["first-join", "account-check-after-pending"])
def test_verified_join_daemon_restoring_until_deadline_stops_with_limit_text(monkeypatch, tmp_path, where):
    restoring = ipc_errors.DaemonRestoringError("daemon is restoring")
    if where == "first-join":
        seen = _fake_clock_join(
            monkeypatch,
            tmp_path,
            [restoring] * 10,
            call_duration=50.0,
        )
        result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["code"] == "REQUEST_PENDING"
        assert payload["error"] == PENDING_LIMIT_NOT_SUBMITTED
        assert "请检查登录状态" not in result.stderr
        assert len(seen.joins) == 3
    else:
        def status_fn(sleep_count: int):
            if sleep_count >= 1:
                seen.now[0] += 5.0
                raise restoring
            return {"phase": "serving", "authenticated": True, "owner": "account-a", "username": "Alice", "deviceReady": True}

        seen = _fake_clock_join(
            monkeypatch,
            tmp_path,
            [_cli_support.CliError("REQUEST_PENDING", "pending", PENDING), JOINED],
            call_duration=108.0,
            status_fn=status_fn,
        )
        result = CliRunner().invoke(_cli_root_app, ["org", "join", LINK_V4, "--json"])
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["code"] == "REQUEST_PENDING"
        assert payload["error"] == PENDING_LIMIT_STOPPED
        assert "请检查登录状态" not in result.stderr
        assert len(seen.joins) == 1
