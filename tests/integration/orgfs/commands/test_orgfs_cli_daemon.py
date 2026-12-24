# Decision (OrgFS package D4b, 2026-11-25): the CLI is the built app of
# ``mobe.cli.runtime.entry``; ``commands.common.root.app`` holds
# no command until ``build_app`` has run, so a run of this file alone (or an
# xdist worker that collected nothing else) failed with "Could not get a
# command for this Typer instance".
# Decision (phase D, package T3, 2026-11-25): the daemon surface test builds
# the daemon's OrgFS runtime as ``OrgFsRuntime`` (the bridge's runtime
# class is replaced for the test, independent of ``MOBE_ORGFS_IMPL``) and
# checks the refused read-only write through the request surface instead of
# the journal's commit table.
from __future__ import annotations
from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from tests.support.runtime._owned_applications import owned_applications as owned_applications

import json

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common.support import CliError
from mobe.cli.runtime.entry import app
from mobe.kernel import ipc_errors
from mobe.kernel.impl.contracts.daemon.ipc_errors import DaemonRequestError
from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging import orgfs_bridge
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies


def test_daemon_orgfs_surface_and_local_ro_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(orgfs_bridge, "OrgFsRuntime", OrgFsRuntime)
    application = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-a",
        mobe_home=tmp_path / "home",
        owner="owner@example.com",
    **_deep_module_daemon_dependencies())
    try:
        created = application.dispatch_orgfs("orgfs.create", {"name": "team"})
        space_id = created["space_id"]
        application.dispatch_orgfs(
            "orgfs.write", {"spaceId": space_id, "path": "readme.md", "text": "hello"}
        )
        read = application.dispatch_orgfs(
            "orgfs.read", {"spaceId": space_id, "path": "readme.md"}
        )
        assert read["text"] == "hello"
        events = application.dispatch_orgfs(
            "orgfs.watch", {"spaceId": space_id, "glob": "*.md"}
        )
        assert [event["kind"] for event in events["events"]] == ["created"]
        application.dispatch_orgfs(
            "orgfs.invite", {"spaceId": space_id, "user": "user:reader", "mode": "ro"}
        )
        application._orgfs_runtime.facade.author = "user:reader"
        with pytest.raises(DaemonRequestError) as rejected:
            application.dispatch_orgfs(
                "orgfs.write", {"spaceId": space_id, "path": "blocked.md", "text": "no"}
            )
        assert rejected.value.code == "not-a-member"
        assert isinstance(application._orgfs_runtime, OrgFsRuntime)
        listed = application.dispatch_orgfs("orgfs.ls", {"spaceId": space_id, "path": ""})
        assert [entry["path"] for entry in listed["nodes"]] == ["readme.md"]
    finally:
        application._orgfs_runtime.close()
        application._orgfs_runtime = None
        application._agent_session_domains.close(shutdown_hosts=False)


def test_fs_cli_exposes_frozen_commands_and_version_flags(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MOBE_HOME", str(home))
    calls = []

    def request(method, params=None, **_kwargs):
        calls.append((method, params or {}))
        if method == "orgfs.invite":
            return {"added_by": "user:owner"}
        if method == "orgfs.spaces":
            return {"spaces": [{"space_id": "space-1", "name": "team"}]}
        return {"ok": True}

    monkeypatch.setattr('mobe.cli.commands.common.support._daemon_request', request)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "org", "fs",
            "write",
            "space-1",
            "id:node-1",
            "hello",
            "--base-version",
            "v1",
            "--expect-version",
            "v2",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "orgfs.write",
            {
                "spaceId": "space-1",
                "path": "id:node-1",
                "text": "hello",
                "baseVersion": "v1",
                "expectVersion": "v2",
            },
        )
    ]
    help_result = runner.invoke(app, ["org", "fs", "--help"])
    assert help_result.exit_code == 0
    for command in (
        "space", "member", "trash", "purge", "ls", "read", "write", "mkdir", "mv", "rm",
        "watch", "import", "export", "resolve",
    ):
        assert command in help_result.output

    calls.clear()
    invite = runner.invoke(
        app, ["org", "fs", "member", "invite", "space-1", "user:reader", "--json"]
    )
    assert invite.exit_code == 0, invite.output
    assert [method for method, _params in calls] == [
        "orgfs.invite",
        "orgfs.spaces",
        "message.send",
    ]
    invitation = json.loads(calls[-1][1]["message"])
    assert invitation == {
        "schemaVersion": 1,
        "type": "orgfs-invite",
        "spaceId": "space-1",
        "name": "team",
        "owner": "user:owner",
        "mode": "rw",
    }


@pytest.mark.parametrize(
    "args, method, state, check",
    [
        (["write", "space-1", "a", "text"], "orgfs.write", "unknown", "read <space> <node>"),
        (["rm", "space-1", "a"], "orgfs.remove", "unknown", "trash list <space>"),
        (["rm", "space-1", "a", "--permanent"], "orgfs.remove", "saved", "ls <space> <directory>"),
        (["member", "invite", "space-1", "user:reader"], "orgfs.invite", "unknown", "member list <space>"),
    ],
)
@pytest.mark.parametrize("json_output", [False, True])
def test_fs_cli_explains_outcome_without_resubmitting(monkeypatch, tmp_path, args, method, state, check, json_output):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    calls = []

    def request(method, params=None, **_kwargs):
        calls.append(method)
        raise CliError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "injected failure", {"commitState": state})

    monkeypatch.setattr('mobe.cli.commands.common.support._daemon_request', request)
    result = CliRunner().invoke(app, ["org", "fs", *args, *(["--json"] if json_output else [])])
    assert result.exit_code == 1, result.output
    assert calls == [method]
    command = f"mobe org fs {check}"
    if json_output:
        data = json.loads(result.stdout)
        assert data["ok"] is False
        assert data["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert data["data"] == {"commitState": state, "nextSteps": [command]}
        message = data["error"]
    else:
        assert result.stdout == ""
        message = result.stderr
    assert command in message
    assert state in message
    assert ("no longer listed" in message) == ("--permanent" in args)


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize(
    "failed_method, code, state, outcome",
    [
        ("message.send", "INVALID_ARGUMENT", None, "notification did not complete"),
        ("message.send", ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "unknown", "notification outcome is unknown"),
        ("message.send", ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "saved", "notification was saved"),
        ("orgfs.spaces", "INVALID_ARGUMENT", None, "notification did not complete"),
    ],
)
def test_fs_cli_invite_reports_saved_when_notification_fails(
    monkeypatch, tmp_path, json_output, failed_method, code, state, outcome,
):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    calls = []
    private_path = tmp_path / "private.sock"
    cause_message = "injected notification failure at <path> token=<redacted>"
    check = "mobe org fs member list <space>"

    def request(method, params=None, **_kwargs):
        calls.append(method)
        if method == failed_method:
            raise CliError(code, f"injected notification failure at {private_path} token=example-value", {"commitState": state})
        if method == "orgfs.invite":
            return {"added_by": "user:owner"}
        assert method == "orgfs.spaces"
        return {"spaces": []}

    monkeypatch.setattr('mobe.cli.commands.common.support._daemon_request', request)
    args = ["org", "fs", "member", "invite", "space-1", "user:reader"]
    result = CliRunner().invoke(app, [*args, *("--json",) * json_output])
    assert result.exit_code == 1, result.output
    expected_calls = ["orgfs.invite", "orgfs.spaces"]
    if failed_method == "message.send":
        expected_calls.append("message.send")
    assert calls == expected_calls
    assert str(private_path) not in result.output
    assert "example-value" not in result.output
    if json_output:
        data = json.loads(result.stdout)
        assert data["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        assert data["data"] == {
            "commitState": "saved",
            "cause": {"code": code, "message": cause_message},
            "nextSteps": [check],
        }
        message = data["error"]
    else:
        assert result.stdout == ""
        message = result.stderr
    assert "membership was saved" in message
    assert outcome in message
    assert check in message
    assert code in message
    assert cause_message in message


def test_runtime_restart_rehydrates_current_space_state(tmp_path):
    state = tmp_path / "state"
    first = OrgFsRuntime(state, node_id="node-a", author="user:owner", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    space = first.facade.create_space("team")
    node = first.facade.write_text(space.space_id, "readme.md", "durable")
    first.close()

    second = OrgFsRuntime(state, node_id="node-a", author="user:owner", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        assert [item.space_id for item in second.facade.spaces()] == [space.space_id]
        assert second.facade.read_text(space.space_id, f"id:{node.node_id}")[0] == "durable"
    finally:
        second.close()
