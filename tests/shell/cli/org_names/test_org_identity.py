from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
from mobe.error import codes
import mobe.cli.runtime.entry  # noqa: F401


SPACE_ID = "12345678-1234-4234-8234-123456789abc"
PARENT_SPACE_ID = "87654321-4321-4231-8234-cba987654321"
ORG = f"group-{SPACE_ID}"
PARENT_ORG = f"group-{PARENT_SPACE_ID}"


def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))


def _resolved(selector: str) -> dict[str, Any]:
    return {"ok": True, "org": ORG, "spaceId": SPACE_ID, "notices": []}


def test_create_sends_display_name_and_explicit_retry_space_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        return {"name": params["name"], "org": ORG, "spaceId": SPACE_ID}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", "Research / 根", "--space-id", SPACE_ID, "--json"],
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("org.create", {"name": "Research / 根", "spaceId": SPACE_ID})
    ]
    assert json.loads(result.stdout) == {
        "ok": True,
        "name": "Research / 根",
        "org": ORG,
        "spaceId": SPACE_ID,
    }


def test_create_generates_one_uuid_when_space_id_is_omitted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []
    generated: list[str] = []

    def uuid4() -> str:
        generated.append(SPACE_ID)
        return SPACE_ID

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        return {"name": params["name"], "org": ORG, "spaceId": params["spaceId"]}

    monkeypatch.setattr(_cli_get_services(), "uuid4", uuid4)
    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, ["org", "create", "ACME", "--json"])

    assert result.exit_code == 0, result.output
    assert generated == [SPACE_ID]
    assert calls == [("org.create", {"name": "ACME", "spaceId": SPACE_ID})]


def test_create_resolves_parent_exactly_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        if method == "org.resolve":
            assert params == {"org": "name:Root Team"}
            return {
                "ok": True,
                "org": PARENT_ORG,
                "spaceId": PARENT_SPACE_ID,
                "notices": [],
            }
        return {"name": "Child", "org": ORG, "spaceId": SPACE_ID}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        [
            "org",
            "create",
            "Child",
            "--parent",
            "name:Root Team",
            "--space-id",
            SPACE_ID,
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("org.resolve", {"org": "name:Root Team"}),
        (
            "org.create",
            {"name": "Child", "spaceId": SPACE_ID, "parent": PARENT_ORG},
        ),
    ]


def test_create_retains_the_generated_uuid_on_registry_failure(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    attempted = {}

    def request(method, params=None, **_kwargs):
        assert method == "org.create"
        attempted.update(params)
        raise _cli_get_services().CliError("unavailable", "claim outcome unknown", {"leg": "org-registry-claim"})

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(_cli_root_app, ["org", "create", "Research", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == "unavailable"
    assert payload["data"] == {"leg": "org-registry-claim", "spaceId": attempted["spaceId"]}
    assert f"--space-id {attempted['spaceId']}" in payload["error"]


def test_create_while_the_login_service_is_busy_can_be_continued(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    attempted = {}

    def request(_method, params=None, **_kwargs):
        attempted.update(params)
        raise _cli_get_services().CliError("unavailable", "登录服务繁忙，请稍后再试", {"leg": "login-busy"})

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(_cli_root_app, ["org", "create", "Research", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == "unavailable"
    assert payload["error"].startswith("登录服务繁忙，请稍后再试")
    assert f"--space-id {attempted['spaceId']}" in payload["error"]
    assert payload["data"] == {"leg": "login-busy", "spaceId": attempted["spaceId"]}


def test_create_unknown_outcome_contains_the_retry_space_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        assert method == "org.create"
        assert params == {"name": "Research", "spaceId": SPACE_ID}
        raise _cli_get_services().CliError(codes.IPC_TIMEOUT, "reply lost")

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", "Research", "--space-id", SPACE_ID, "--json"],
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == codes.SUBMIT_OUTCOME_UNKNOWN
    assert payload["data"]["spaceId"] == SPACE_ID
    assert f"--space-id {SPACE_ID}" in payload["error"]


def test_resolve_forwards_selector_and_returns_canonical_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        return _resolved(params["org"])

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "resolve", f"id:{SPACE_ID[:8]}", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert calls == [("org.resolve", {"org": f"id:{SPACE_ID[:8]}"})]
    assert json.loads(result.stdout) == _resolved(f"id:{SPACE_ID[:8]}")


def test_use_leaves_selector_resolution_to_org_use(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        return {"ok": True, "current": ORG, "notices": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "use", "name:Research", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert calls == [("org.use", {"org": "name:Research"})]
    assert json.loads(result.stdout)["current"] == ORG


def test_rename_resolves_once_and_sends_space_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        if method == "org.resolve":
            return _resolved(params["org"])
        return {"spaceId": SPACE_ID, "name": params["name"]}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "rename", "Research", "研发 / Root", "--json"],
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("org.resolve", {"org": "Research"}),
        ("org.rename", {"spaceId": SPACE_ID, "name": "研发 / Root"}),
    ]
    assert json.loads(result.stdout) == {
        "ok": True,
        "spaceId": SPACE_ID,
        "name": "研发 / Root",
    }


def test_rename_preserves_ambiguous_selector_error_without_a_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []
    candidates = [ORG, PARENT_ORG]

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        raise _cli_get_services().CliError(
            codes.INVALID_ARGUMENT,
            "organization selector is ambiguous",
            {"candidates": candidates},
        )

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "rename", "Research", "New name", "--json"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == codes.INVALID_ARGUMENT
    assert payload["data"]["candidates"] == candidates
    assert calls == [("org.resolve", {"org": "Research"})]


def test_list_preserves_nullable_display_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    rows = [
        {
            "name": None,
            "org": ORG,
            "spaceId": SPACE_ID,
            "role": "owner",
            "devices": 1,
            "state": "active",
            "kind": "work",
            "current": True,
            "authorityDevice": True,
        }
    ]
    monkeypatch.setattr(
        _cli_support,
        "_daemon_request",
        lambda *_args, **_kwargs: {
            "ok": True,
            "orgs": rows,
            "leftOrgs": [],
            "notices": [],
        },
    )

    result = CliRunner().invoke(_cli_root_app, ["org", "list", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["orgs"] == rows


def test_repair_accepts_only_a_canonical_org_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        return {"apply": True, "candidates": [], "repaired": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    accepted = CliRunner().invoke(
        _cli_root_app, ["org", "repair", ORG, "--apply", "--json"]
    )
    rejected = CliRunner().invoke(
        _cli_root_app, ["org", "repair", "Research", "--apply", "--json"]
    )

    assert accepted.exit_code == 0, accepted.output
    assert rejected.exit_code == 1
    assert json.loads(rejected.stdout)["code"] == codes.INVALID_ARGUMENT
    assert calls == [("org.repair", {"apply": True, "org": ORG})]


def _confirmation_receipt(method: str, params: Any) -> dict[str, Any]:
    return {
        "org": params["org"],
        "operationId": "operation-1",
        "deviceIds": ["device-1"],
        "phase": "complete" if params.get("confirmed") else "pending-confirmation",
    }


@pytest.mark.parametrize(
    ("argv", "method", "extra"),
    [
        (["org", "delete", "Research", "--yes", "--json"], "org.delete", {}),
        (
            ["org", "remove", "Research", "member", "--yes", "--json"],
            "org.remove",
            {"user": "member"},
        ),
    ],
)
def test_confirmation_reuses_one_resolved_org_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    argv: list[str],
    method: str,
    extra: dict[str, Any],
) -> None:
    _env(monkeypatch, tmp_path)
    calls: list[tuple[str, Any]] = []

    def request(method_: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method_, params))
        if method_ == "org.resolve":
            return _resolved(params["org"])
        return _confirmation_receipt(method_, params)

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, argv)

    assert result.exit_code == 0, result.output
    assert calls == [
        ("org.resolve", {"org": "Research"}),
        (method, {"org": ORG, **extra, "confirmed": False}),
        (
            method,
            {
                "org": ORG,
                **extra,
                "operationId": "operation-1",
                **({"deviceIds": ["device-1"]} if method != "org.delete" else {}),
                "confirmed": True,
            },
        ),
    ]


@pytest.mark.parametrize("pending", [False, True])
def test_org_delete_displays_pending_mailbox_close(monkeypatch, tmp_path, pending):
    _env(monkeypatch, tmp_path)

    def request(method, params=None, **kwargs):
        if method == "org.resolve":
            return _resolved(params["org"])
        assert method == "org.delete"
        result = _confirmation_receipt(method, params)
        if params.get("confirmed") and pending:
            result["mailboxClosePending"] = True
        return result

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    args = ["org", "delete", "Research", "--yes"]
    text = CliRunner().invoke(_cli_root_app, args)
    structured = CliRunner().invoke(_cli_root_app, [*args, "--json"])

    assert text.exit_code == structured.exit_code == 0
    assert ("Mailboxes will be closed in the background." in text.stdout) is pending
    assert ("mailboxClosePending: true" in text.stdout) is False
    result = json.loads(structured.stdout)
    assert result["ok"] is True
    if pending:
        assert result["mailboxClosePending"] is True
    else:
        assert "mailboxClosePending" not in result


@pytest.mark.parametrize(
    ("argv", "method", "expected"),
    [
        (["org", "invite", "Research", "--json"], "org.invite", {"org": ORG, "verifyAccount": True}),
        (["org", "address", "Research", "--json"], "org.address", {"org": ORG}),
        (["org", "network", "Research", "--json"], "org.network", {"org": ORG}),
        (
            ["org", "request-policy", "set", "Research", "--accept", "--json"],
            "org.request_policy.set",
            {"org": ORG, "accept": True},
        ),
        (
            ["org", "acl", "ls", "Research", "--json"],
            "org.acl.ls",
            {"org": ORG},
        ),
    ],
)
def test_org_targets_resolve_selector_before_the_operation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    argv: list[str],
    method: str,
    expected: dict[str, Any],
) -> None:
    _env(monkeypatch, tmp_path)
    monkeypatch.delenv("MOBE_WORKER_ACTOR", raising=False)
    calls: list[tuple[str, Any]] = []

    def request(method_: str, params: Any = None, **_kwargs: Any) -> dict[str, Any]:
        calls.append((method_, params))
        if method_ == "org.resolve":
            return _resolved(params["org"])
        if method == "org.invite":
            return {"link": "mobe://join#v3.test"}
        if method == "org.address":
            return {"address": "mobe-org:v2:test"}
        if method == "org.acl.ls":
            return {"grants": []}
        return {"org": ORG}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, argv)

    assert result.exit_code == 0, result.output
    assert calls[0] == ("org.resolve", {"org": "Research"})
    assert len(calls) == 2
    final_method, final_params = calls[1]
    assert final_method == method
    assert {key: value for key, value in final_params.items() if key != "from"} == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["org", "delete", "--help"],
        ["org", "use", "--help"],
        ["org", "network", "--help"],
        ["org", "invite", "--help"],
        ["org", "address", "--help"],
        ["org", "request-policy", "set", "--help"],
        ["org", "leave", "--help"],
        ["org", "remove", "--help"],
        ["org", "acl", "grant", "--help"],
        ["org", "acl", "revoke", "--help"],
        ["org", "acl", "ls", "--help"],
    ],
)
def test_org_target_help_describes_selectors(argv: list[str]) -> None:
    result = CliRunner().invoke(_cli_root_app, argv)

    assert result.exit_code == 0, result.output
    assert "Organization name" not in result.stdout
    assert "group-NAME" not in result.stdout
    assert "selector" in result.stdout.lower()


def test_resolve_help_describes_disambiguation_and_literal_names() -> None:
    result = CliRunner().invoke(_cli_root_app, ["org", "resolve", "--help"])
    assert result.exit_code == 0, result.output
    for token in ("id:", "8", "name:", "UUID"):
        assert token in result.stdout


def test_authority_transfer_is_one_request_after_resolution(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    calls = []

    def request(method, params=None, **kwargs):
        calls.append((method, params))
        if method == "org.resolve":
            return _resolved(params["org"])
        return {"org": ORG, "policy": "owner-grant", "authorities": ["new"]}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(
        _cli_root_app, ["org", "authority", "Research", "--add", "new", "--remove", "old", "--json"],
    )
    assert result.exit_code == 0, result.output
    assert calls == [
        ("org.resolve", {"org": "Research"}),
        ("org.authority.configure", {"org": ORG, "add": "new", "remove": "old"}),
    ]
    assert json.loads(result.stdout)["authorities"] == ["new"]
