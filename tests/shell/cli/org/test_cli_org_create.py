from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.shell.cli.org.test_cli_org import _org_ipc_env
from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import (
    get_services as _cli_get_services,
)
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


def test_org_remove_reports_the_membership_removal(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    receipt = {
        "org": "group-acme", "user": "bob", "phase": "complete",
        "operationId": "preview-id", "deviceIds": ["b1"],
    }
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *_args, **_kwargs: receipt)
    runner = CliRunner()

    result = runner.invoke(
        _cli_root_app, ["org", "remove", "group-acme", "bob", "--yes", "--json"]
    )
    help_result = runner.invoke(_cli_root_app, ["org", "remove", "--help"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, **receipt}
    assert help_result.exit_code == 0
    assert "Casdoor" not in help_result.stdout


@pytest.mark.parametrize(
    ("extra_args", "preview_extra", "expected_branch"),
    [
        ([], {}, "Cut off owner bob"),
        (
            ["--device", "b1"],
            {"membershipAction": "preserved", "remainingDeviceIds": ["b2"]},
            "retain user memberships",
        ),
    ],
)
def test_org_remove_warns_revoked_devices_cannot_rejoin(
    monkeypatch,
    tmp_path: Path,
    extra_args: list[str],
    preview_extra: dict[str, object],
    expected_branch: str,
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {
            "org": "group-acme",
            "operationId": "preview-id",
            "deviceIds": ["b1"],
            "phase": "complete" if (params or {}).get("confirmed") else "pending-confirmation",
            **preview_extra,
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "remove", "group-acme", "bob", *extra_args, "--yes", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["phase"] == "complete"
    assert expected_branch in result.stderr
    assert "Removed devices currently cannot rejoin this organization." in result.stderr


def test_org_create_publish_failure_is_reported_and_exits_nonzero(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda *_args, **_kwargs: {
            "org": "group-foo",
            "published": False,
            "devicePublished": False,
        },
    )

    result = CliRunner().invoke(_cli_root_app, ["org", "create", "foo", "--json"])

    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False,
        "org": "group-foo",
        "published": False,
        "devicePublished": False,
    }


def test_org_create_isolated_local_result_is_success(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda *_args, **_kwargs: {
            "org": "group-foo",
            "spaceId": "space-1",
            "tailnetInitialized": False,
            "published": None,
            "devicePublished": None,
        },
    )

    result = CliRunner().invoke(_cli_root_app, ["org", "create", "foo", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "ok": True,
        "org": "group-foo",
        "spaceId": "space-1",
        "tailnetInitialized": False,
        "published": None,
        "devicePublished": None,
    }


def test_org_create_sends_display_name_and_explicit_space_id(
    monkeypatch, tmp_path: Path
) -> None:
    seen: list[dict[str, object]] = []
    space_id = "12345678-1234-4234-8234-123456789abc"

    def _record(_command: str, payload: dict[str, object]) -> dict[str, object]:
        seen.append(payload)
        return {
            "name": payload["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
        }

    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", _record)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", "foo", "--space-id", space_id, "--json"],
    )

    assert result.exit_code == 0, result.stdout
    assert seen == [{"name": "foo", "spaceId": space_id}]


@pytest.mark.parametrize("reason", ["refused-acl-space", "acl-recovery-unavailable"])
def test_org_repair_prints_storage_repair_hint_only_in_text(monkeypatch, tmp_path, reason):
    _org_ipc_env(monkeypatch, tmp_path)
    space_id = "12345678-1234-4234-8234-123456789abc"
    candidates = [{"org": f"group-{space_id}", "spaceId": space_id, "reason": reason, "repairable": False}]
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *_args, **_kwargs: {
        "apply": False, "candidates": candidates, "repaired": [],
    })
    output = CliRunner().invoke(_cli_root_app, ["org", "repair"])
    assert output.exit_code == 0, output.output
    assert "repair the storage and restart" in output.stdout.lower()
    json_output = CliRunner().invoke(_cli_root_app, ["org", "repair", "--json"])
    assert json_output.exit_code == 0, json_output.output
    assert json.loads(json_output.stdout) == {"ok": True, "apply": False, "candidates": candidates, "repaired": []}


def test_org_group_invite_aliases_org_invite() -> None:
    """`org group invite` exposes the same contract as `org invite`.

    What is asserted: the option set (and the required-argument names) are the
    same on both paths, so a copied-then-drifted body is caught here.  What is
    NOT asserted: object identity of the callback.  The message: "reuse the same
    callable" is the construction requirement, but identity is not a checkable
    contract from a test -- the test process can hold two copies of this module
    (checked-out tree + installed package), and two copies of one source are not
    one object.  So the docstring states the property the assertions prove.
    """
    from typer.testing import CliRunner as _Runner

    direct = _Runner().invoke(_cli_root_app, ["org", "invite", "--help"])
    alias = _Runner().invoke(_cli_root_app, ["org", "group", "invite", "--help"])
    assert direct.exit_code == 0, direct.stdout
    assert alias.exit_code == 0, alias.stdout

    # The alias must expose the SAME option set as the command it aliases: a
    # copied body that later drifts shows up here as an option that exists on
    # one path only.  (Comparing whole help text would differ in the usage line,
    # which legitimately names the path.)
    def _options(text: str) -> set[str]:
        return set(re.findall(r"--[a-z][a-z0-9-]*", text))

    assert _options(direct.stdout) == _options(alias.stdout)
    assert "--json" in _options(alias.stdout)
    assert "--user" not in _options(alias.stdout)


def _login_next_steps(monkeypatch, tmp_path: Path, org_list_effect):
    """Drive the login hint helper directly: it is the only new decision point."""
    from mobe.cli.commands.login import commands as login_commands

    class _Runtime:
        def request(self, method, params, **_kwargs):
            assert method == "org.list"
            if isinstance(org_list_effect, Exception):
                raise org_list_effect
            return org_list_effect

    class _Services:
        runtime = _Runtime()

    return login_commands._organization_next_steps(_Services())


def test_login_next_steps_when_no_organization(monkeypatch, tmp_path: Path) -> None:
    """Empty list is the ONLY state that earns a hint, and the first item is fixed."""
    steps = _login_next_steps(monkeypatch, tmp_path, {"orgs": []})
    assert steps == [
        "mobe org list",
        "ask an organization owner to run: mobe org invite <org>",
    ]
    assert "--user" not in steps[1]


def test_login_next_steps_silent_when_organizations_exist(
    monkeypatch, tmp_path: Path
) -> None:
    """Non-empty: silence.  A member must never be told to create a second org."""
    assert _login_next_steps(monkeypatch, tmp_path, {"orgs": [{"name": "group-a"}]}) is None


def test_login_next_steps_silent_when_the_read_failed(
    monkeypatch, tmp_path: Path
) -> None:
    """UNKNOWN is not EMPTY: a failed read must not be rendered as 'you have none'."""
    assert _login_next_steps(monkeypatch, tmp_path, RuntimeError("ipc down")) is None
    # An undocumented payload shape is also unknown, not empty.
    assert _login_next_steps(monkeypatch, tmp_path, {"unexpected": 1}) is None


def _create_name(monkeypatch, tmp_path: Path, name: str) -> str:
    seen: list[str] = []
    space_id = "12345678-1234-4234-8234-123456789abc"

    def _record(_command: str, payload: dict[str, object]) -> dict[str, object]:
        seen.append(str(payload["name"]))
        return {
            "name": payload["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
        }

    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", _record)
    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", name, "--space-id", space_id, "--json"],
    )
    assert result.exit_code == 0, result.stdout
    return seen[-1]


def test_org_create_preserves_display_name_edges(monkeypatch, tmp_path: Path) -> None:
    for name in ("foo", "group-foo", "GROUP-foo", "group-", "Research / 根"):
        assert _create_name(monkeypatch, tmp_path, name) == name


def _delete_preview() -> dict:
    return {
        "org": "group-acme",
        "spaceId": "space-1",
        "operationId": "op-1",
        "phase": "pending-confirmation",
        "deviceIds": ["node-b"],
        "confirmed": False,
        "irreversible": True,
    }


def _delete_complete() -> dict:
    return {**_delete_preview(), "phase": "complete", "confirmed": True}


def _two_phase_request(calls: list[dict]):
    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        calls.append(params)
        return _delete_complete() if params.get("confirmed") else _delete_preview()

    return request


def test_org_delete_requires_yes_off_a_tty(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[dict] = []
    monkeypatch.setattr(_cli_support, "_daemon_request", _two_phase_request(calls))

    result = CliRunner().invoke(_cli_root_app, ["org", "delete", "group-acme", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == "USER_ACTION_REQUIRED"
    assert calls == [{"org": "group-acme", "confirmed": False}]


def test_org_delete_with_yes_calls_the_daemon(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[dict] = []
    monkeypatch.setattr(_cli_support, "_daemon_request", _two_phase_request(calls))

    result = CliRunner().invoke(
        _cli_root_app, ["org", "delete", "group-acme", "--yes", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["phase"] == "complete"
    assert calls == [
        {"org": "group-acme", "confirmed": False},
        {"org": "group-acme", "confirmed": True, "operationId": "op-1"},
    ]


def test_org_delete_on_a_tty_asks_and_honors_the_answer(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[dict] = []
    monkeypatch.setattr(_cli_support, "_daemon_request", _two_phase_request(calls))
    monkeypatch.setattr(_cli_get_services(), "_stdin_isatty", lambda: True)

    declined = CliRunner().invoke(_cli_root_app, ["org", "delete", "group-acme"], input="n\n")
    assert declined.exit_code == 1
    assert calls == [{"org": "group-acme", "confirmed": False}]

    confirmed = CliRunner().invoke(_cli_root_app, ["org", "delete", "group-acme"], input="y\n")
    assert confirmed.exit_code == 0, confirmed.output
    assert calls == [
        {"org": "group-acme", "confirmed": False},
        {"org": "group-acme", "confirmed": False},
        {"org": "group-acme", "confirmed": True, "operationId": "op-1"},
    ]


def test_org_create_accepts_parent_flag(monkeypatch, tmp_path: Path) -> None:
    seen: list[tuple[str, dict[str, object]]] = []
    space_id = "12345678-1234-4234-8234-123456789abc"
    parent_space_id = "87654321-4321-4231-8234-cba987654321"
    parent_org = f"group-{parent_space_id}"

    def _record(command: str, payload: dict[str, object], **_kwargs) -> dict[str, object]:
        seen.append((command, dict(payload)))
        if command == "org.resolve":
            return {
                "ok": True,
                "org": parent_org,
                "spaceId": parent_space_id,
                "notices": [],
            }
        return {
            "name": payload["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
            "parent": payload["parent"],
            "tailnetId": parent_space_id,
            "published": True,
            "devicePublished": True,
        }

    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_cli_support, "_daemon_request", _record)
    result = CliRunner().invoke(
        _cli_root_app,
        [
            "org",
            "create",
            "dept",
            "--parent",
            "root",
            "--space-id",
            space_id,
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert seen == [
        ("org.resolve", {"org": "root"}),
        (
            "org.create",
            {"name": "dept", "spaceId": space_id, "parent": parent_org},
        ),
    ]
    parsed = json.loads(result.stdout)
    assert parsed["parent"] == parent_org
    assert parsed["tailnetId"] == parent_space_id


def test_org_join_not_invited_explains_new_home_next_step_only_for_not_invited(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)

    def raise_not_invited(command: str, payload: dict[str, object], **_kwargs):
        raise _cli_support.CliError(
            "not-a-member",
            "not-a-member",
            {"spaceId": "12345678-1234-4234-8234-123456789abc", "reason": "not-invited"},
        )

    monkeypatch.setattr(_cli_support, "_daemon_request", raise_not_invited)
    res_not_inv = CliRunner().invoke(_cli_root_app, ["org", "join", "mobe://join#v3.example", "--json"])
    assert res_not_inv.exit_code == 1
    body = json.loads(res_not_inv.stdout)
    assert body["ok"] is False
    assert body["code"] == "not-a-member"
    assert "same invitation" in body["error"]
    assert "already been used" in body["error"]
    assert "ask the owner for a new one" in body["error"]
    assert "join from a new data directory" in body["error"]
    assert "sub-organization" not in body["error"]
    assert "new data directory" in body["error"]
    assert "MOBE_HOME=" in body["error"]
    assert "mobe login" in body["error"]
    assert "mobe org join -" in body["error"]

    res_req = CliRunner().invoke(_cli_root_app, ["org", "request", "mobe-org:v2:example", "--json"])
    assert res_req.exit_code == 1
    body_req = json.loads(res_req.stdout)
    assert body_req["error"] == "not-a-member"
    assert "new data directory" not in body_req["error"]

    def raise_other_reason(command: str, payload: dict[str, object], **_kwargs):
        raise _cli_support.CliError(
            "not-a-member",
            "supplier is not an online host",
            {"spaceId": "12345678-1234-4234-8234-123456789abc", "reason": "supplier-not-online"},
        )

    monkeypatch.setattr(_cli_support, "_daemon_request", raise_other_reason)
    res_other = CliRunner().invoke(_cli_root_app, ["org", "join", "mobe://join#v3.example", "--json"])
    assert res_other.exit_code == 1
    body_other = json.loads(res_other.stdout)
    assert body_other["code"] == "not-a-member"
    assert body_other["error"] == "supplier is not an online host"
    assert "new data directory" not in body_other["error"]


@pytest.mark.parametrize("json_output", [False, True])
def test_org_join_first_line_mentions_owner_wait_only_for_verified_invitation(
    monkeypatch, tmp_path: Path, json_output: bool
) -> None:
    from mobe.kernel import MEMBERSHIP_BUDGETS

    _org_ipc_env(monkeypatch, tmp_path)

    def ok_daemon(command: str, payload: dict[str, object], **_kwargs):
        if command == "onboarding.status":
            return {
                "authenticated": True,
                "owner": "alice",
                "username": "Alice",
                "phase": "serving",
                "deviceReady": True,
            }
        return {"org": "group-acme", "spaceId": "space-1", "steps": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", ok_daemon)
    expected = f"正在加入组织，最多约 {MEMBERSHIP_BUDGETS['join-cli'].seconds:g} 秒；可能要等组织所有者的设备确认。"
    flags = ["--json"] if json_output else []

    verified = CliRunner().invoke(_cli_root_app, ["org", "join", "mobe://join#v4.example", *flags])
    assert verified.exit_code == 0, verified.output
    assert expected in verified.stderr
    assert expected not in verified.stdout
    if json_output:
        assert json.loads(verified.stdout)["ok"] is True

    legacy = CliRunner().invoke(_cli_root_app, ["org", "join", "mobe://join#v3.example", *flags])
    assert legacy.exit_code == 0, legacy.output
    assert "Joining:" in legacy.stderr
    assert expected not in legacy.stderr
