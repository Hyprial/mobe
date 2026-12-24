from __future__ import annotations

import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

from typer.testing import CliRunner

from mobe.core.app.configuration.network_profile import NetworkProfile
from mobe.core.domain.cells.kinds.org.document import parse_document, serialize_document
from mobe.cli.commands.common import support as _cli_support
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)


ROOT = Path(__file__).resolve().parents[4]


def _environment(home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    return {
        **os.environ,
        "MOBE_HOME": str(home),
        "HARNESS_STATE_DIR": str(home / "state"),
        "NO_COLOR": "1",
        "TERM": "dumb",
    }


def _run(home: Path, *args: str, stdin: str | None = None):
    return subprocess.run(
        [sys.executable, "-m", "mobe.cli", "org", *args, "--json"],
        cwd=ROOT,
        env=_environment(home),
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )


def _run_human(home: Path, *args: str, stdin: str | None = None):
    return subprocess.run(
        [sys.executable, "-m", "mobe.cli", "org", *args],
        cwd=ROOT,
        env=_environment(home),
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )


def _document(path: Path, version: int = 1) -> None:
    unsigned = parse_document(
        f"""# mobe organization

The owner-adopted view.

```yaml
meta:
  version: {version}
  issued_at: 2026-08-16
  publisher: alicesmith
lines:
  - {{line: mobe, owner: gregpaws}}
members: []
routing: []
norms:
  autonomy: [任务域内自治]
  escalation: 超域必须升级
  etiquette: 先引荐再委派
residents: []
```
"""
    )
    path.write_text(
        serialize_document(unsigned),
        encoding="utf-8",
    )


def _payload(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    assert result.stdout, result.stderr
    value = json.loads(result.stdout)
    assert isinstance(value, dict)
    return value


def test_org_show_absent_is_loud_but_successful(tmp_path: Path) -> None:
    result = _run(tmp_path / "home", "context", "show")

    assert result.returncode == 0, result.stderr
    assert _payload(result) == {
        "ok": True,
        "status": "absent",
        "message": "org-context absent",
    }


def test_org_import_show_and_status_public_cli_seams(tmp_path: Path) -> None:
    home = tmp_path / "home"
    incoming = tmp_path / "incoming.md"
    _document(incoming)

    imported = _run(home, "context", "import", str(incoming), "--force")
    assert imported.returncode == 0, imported.stderr
    import_body = _payload(imported)
    assert import_body["ok"] is True
    assert import_body["adopted"] is True
    assert import_body["meta"]["version"] == 1
    assert import_body["meta"]["publisher"] == "alicesmith"
    assert import_body["diff"].startswith("--- accepted/org-context.md")

    shown = _payload(_run(home, "context", "show"))
    assert shown["ok"] is True
    assert shown["status"] == "accepted"
    assert shown["meta"]["version"] == 1
    assert shown["summary"]["title"] == "mobe organization"

    status = _payload(_run(home, "context", "status"))
    assert status["ok"] is True
    assert status["slot"] == "accepted"
    assert status["accepted"]["version"] == 1
    assert status["pendingCount"] == 0


def test_org_import_without_force_requires_confirmation_in_json_mode(
    tmp_path: Path,
) -> None:
    incoming = tmp_path / "incoming.md"
    _document(incoming)

    result = _run(tmp_path / "home", "context", "import", str(incoming))

    assert result.returncode == 1
    body = _payload(result)
    assert body["code"] == "CONFIRMATION_REQUIRED"
    assert body["data"]["meta"]["publisher"] == "alicesmith"
    assert "diff" in body["data"]


def test_org_import_human_flow_shows_provenance_and_diff_before_confirmation(
    tmp_path: Path,
) -> None:
    incoming = tmp_path / "incoming.md"
    _document(incoming)

    result = _run_human(
        tmp_path / "home", "context", "import", str(incoming), stdin="y\n"
    )

    assert result.returncode == 0, result.stderr
    # The preview and the question come before the result, on stderr.
    assert "alicesmith" in result.stderr
    assert "accepted/org-context.md" in result.stderr
    assert "Adopt this org-context on this node?" in result.stderr
    assert result.stderr.index("accepted/org-context.md") < result.stderr.index("Adopt this")
    assert (tmp_path / "home" / "org-context.md").is_file()


def test_org_fetch_uses_daemon_and_preserves_selected_target(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "home").mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    observed: dict[str, object] = {}

    def request(method, params=None, *, timeout=15.0, restore_wait=None):
        observed.update(method=method, params=params, timeout=timeout)
        return {
            "requestedSources": ["node-a"],
            "responseCount": 1,
            "receivedCount": 1,
            "rejectedCount": 0,
            "candidates": [{"version": 4, "source": "node-a"}],
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "context", "fetch", "--from", "agent:node-a", "--timeout", "0.5", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["receivedCount"] == 1
    assert observed == {
        "method": "org.fetch",
        "params": {"timeoutSeconds": 0.5, "from": "agent:node-a"},
        "timeout": 1.5,
    }


def test_org_fetch_without_source_asks_daemon_to_enumerate_targets(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "home").mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    observed: dict[str, object] = {}

    def request(method, params=None, *, timeout=15.0, restore_wait=None):
        observed.update(method=method, params=params, timeout=timeout)
        return {
            "requestedSources": ["node-a", "node-b"],
            "responseCount": 0,
            "receivedCount": 0,
            "rejectedCount": 0,
            "candidates": [],
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, ["org", "context", "fetch", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["requestedSources"] == ["node-a", "node-b"]
    assert observed == {
        "method": "org.fetch",
        "params": {"timeoutSeconds": 2.0},
        "timeout": 3.0,
    }


def test_org_import_requests_daemon_publication_after_local_adoption(
    monkeypatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    incoming = tmp_path / "incoming.md"
    _document(incoming, version=2)
    home.mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    calls: list[str] = []

    def request(method, params=None, *, timeout=15.0, restore_wait=None):
        del params, timeout
        calls.append(method)
        return {"published": True}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "context", "import", str(incoming), "--force", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["published"] is True
    assert calls == ["org.publish"]
    assert (home / "org-context.md").is_file()


def test_org_show_full_prints_the_public_document_and_its_digest(tmp_path: Path) -> None:
    """Org context is public: --full exposes the adopted document, no file read."""

    import hashlib

    home = tmp_path / "home"
    incoming = tmp_path / "incoming.md"
    unsigned = parse_document(
        """# HyprialOS organization

```yaml
meta:
  version: 9
  issued_at: 2026-09-29
  publisher: bob.smith
lines:
  - {line: orgfs, owner: bob.smith}
members:
  - {username: bob.smith@example.com, display: Allen}
  - {username: rachel@example.com, display: Rachel}
routing: []
norms:
  autonomy: [任务域内自治]
  escalation: 超域必须升级
  etiquette: 先引荐再委派
residents: []
```
"""
    )
    incoming.write_text(serialize_document(unsigned), encoding="utf-8")
    assert _run(home, "context", "import", str(incoming), "--force").returncode == 0

    summary = _payload(_run(home, "context", "show"))
    assert "document" not in summary and "documentSha256" not in summary

    shown = _payload(_run(home, "context", "show", "--full"))
    assert shown["meta"]["version"] == 9
    members = shown["document"]["members"]
    assert [member["username"] for member in members] == [
        "bob.smith@example.com",
        "rachel@example.com",
    ]
    assert shown["document"]["norms"]["escalation"] == "超域必须升级"
    assert "meta" not in shown["document"]
    accepted = (home / "org-context.md").read_bytes()
    assert shown["documentSha256"] == hashlib.sha256(accepted).hexdigest()

    human = _run_human(home, "context", "show", "--full")
    assert human.returncode == 0, human.stderr
    assert "rachel@example.com" in human.stdout


# -- org network lifecycle (tailnet cutover §4.4; IPC org.*) ------------------


def _org_ipc_env(monkeypatch, tmp_path: Path):
    home = tmp_path / "home"
    # exist_ok: some cases re-enter the same env (several names in one test), and
    # the second call must be a no-op rather than a FileExistsError.
    home.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    return home


def test_org_create_passes_display_name_and_space_id_through(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    observed: dict[str, object] = {}
    space_id = "12345678-1234-4234-8234-123456789abc"

    def request(method, params=None, **_kwargs):
        observed.update(method=method, params=params)
        return {
            "name": params["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
            "existed": False,
            "devicePublished": True,
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", "ACME", "--space-id", space_id, "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["name"] == "ACME"
    assert payload["org"] == f"group-{space_id}"
    assert payload["spaceId"] == space_id
    assert observed == {
        "method": "org.create",
        "params": {"name": "ACME", "spaceId": space_id},
    }


def test_org_repair_defaults_to_dry_run_and_apply_is_explicit(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    observed: list[tuple[str, object]] = []

    def request(method, params=None, **_kwargs):
        observed.append((method, params))
        return {"apply": bool(params["apply"]), "candidates": [], "repaired": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    preview = CliRunner().invoke(_cli_root_app, ["org", "repair", "--json"])
    applied = CliRunner().invoke(
        _cli_root_app,
        [
            "org",
            "repair",
            "group-12345678-1234-4234-8234-123456789abc",
            "--apply",
            "--json",
        ],
    )

    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.stdout)["apply"] is False
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.stdout)["apply"] is True
    assert observed == [
        ("org.repair", {"apply": False}),
        (
            "org.repair",
            {
                "apply": True,
                "org": "group-12345678-1234-4234-8234-123456789abc",
            },
        ),
    ]


def test_org_create_does_not_apply_legacy_name_grammar(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    space_id = "12345678-1234-4234-8234-123456789abc"
    observed: list[tuple[str, object]] = []

    def request(method, params=None, **_kwargs):
        observed.append((method, params))
        return {
            "name": params["name"],
            "org": f"group-{space_id}",
            "spaceId": space_id,
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "create", "ACME / 根", "--space-id", space_id, "--json"],
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["name"] == "ACME / 根"
    assert observed == [
        ("org.create", {"name": "ACME / 根", "spaceId": space_id})
    ]


def _invite_result() -> dict[str, object]:
    """The daemon's recipient-free v3 invite answer: one payload, three forms."""
    link = "mobe://join#v3.secretpayload"
    return {
        "org": "group-acme",
        "spaceId": "space-1",
        "aclSpaceId": "space-1-acl",
        "link": link,
        "deepLink": link,
        "command": f"mobe org join '{link}'",
        "invite": "mobe-invite:v3:secretpayload",
        "expiresAt": "2026-10-04T00:00:00+00:00",
    }


def test_org_invite_json_passes_the_three_link_forms_through(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    observed: dict[str, object] = {}

    def request(method, params=None, **_kwargs):
        observed.update(method=method, params=params)
        return _invite_result()

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "invite", "group-acme", "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    for field in ("org", "spaceId", "aclSpaceId", "link", "deepLink", "command", "invite", "expiresAt"):
        assert payload[field] == _invite_result()[field]
    assert payload["link"].startswith("mobe://join#v3.")
    assert payload["invite"].startswith("mobe-invite:v3:")
    assert "user" not in payload
    assert "member" not in payload
    assert "aclMember" not in payload
    assert observed == {
        "method": "org.invite",
        "params": {"org": "group-acme", "verifyAccount": True},
    }


def test_org_invite_verify_account_uses_recipient_free_parameters(monkeypatch, tmp_path):
    _org_ipc_env(monkeypatch, tmp_path)
    calls = []

    def request(method, params=None, **kwargs):
        calls.append((method, params))
        return {**_invite_result(), "link": "mobe://join#v4.example"}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(_cli_root_app, ["org", "invite", "group-acme", "--verify-account", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["link"] == "mobe://join#v4.example"
    assert calls == [
        ("org.resolve", {"org": "group-acme"}),
        ("org.invite", {"org": "group-acme", "verifyAccount": True}),
    ]


def test_org_invite_and_group_alias_reject_user_and_send_userless_org(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[tuple[str, object]] = []

    def request(method, params=None, **_kwargs):
        calls.append((method, params))
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return _invite_result()

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    for argv in (
        ["org", "invite", "group-acme", "--user", "bob"],
        ["org", "invite", "group-acme", "bob"],
        ["org", "group", "invite", "group-acme", "--user", "bob"],
        ["org", "group", "invite", "group-acme", "bob"],
    ):
        rejected = CliRunner().invoke(_cli_root_app, argv)
        assert rejected.exit_code == 2, (argv, rejected.output)
    assert calls == []

    alias = CliRunner().invoke(
        _cli_root_app, ["org", "group", "invite", "acme", "--json"]
    )
    assert alias.exit_code == 0, alias.output
    payload = json.loads(alias.stdout)
    assert payload["ok"] is True
    assert "user" not in payload
    assert "member" not in payload
    assert "aclMember" not in payload
    assert calls == [
        ("org.resolve", {"org": "acme"}),
        ("org.invite", {"org": "group-acme", "verifyAccount": True}),
    ]


def test_org_invite_human_prints_the_link_and_the_command(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        assert method == "org.invite"
        assert params == {"org": "group-acme", "verifyAccount": True}
        return _invite_result()

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, ["org", "invite", "group-acme"])

    assert result.exit_code == 0, result.output
    link = _invite_result()["link"]
    assert link in result.stdout
    assert f"或在终端执行：mobe org join '{link}'" in result.stdout
    assert result.stdout.count(link) == 2
    assert "secretpayload" not in (result.stderr or "")


def test_org_join_passes_every_link_form_through_untouched(
    monkeypatch, tmp_path: Path
) -> None:
    """mobe:// / 裸 token / 裸 v3.：shell 不解码，原样交给 daemon。"""
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[dict[str, object]] = []

    def request(method, params=None, **_kwargs):
        assert _kwargs["timeout"] == 120.0
        calls.append({"method": method, "params": params})
        return {"org": "group-acme", "spaceId": "space-1", "steps": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    forms = [
        "mobe://join#v3.payload",
        "mobe-invite:v3:payload",
        "v3.payload",
    ]
    for form in forms:
        result = CliRunner().invoke(_cli_root_app, ["org", "join", form, "--json"])
        assert result.exit_code == 0, result.output
        # Desktop's deep-link patch depends on the org field.
        assert json.loads(result.stdout)["org"] == "group-acme"
    assert calls == [
        {"method": "org.join", "params": {"link": form}} for form in forms
    ]


def test_org_join_reads_the_link_from_stdin_to_avoid_shell_history(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    observed: dict[str, object] = {}

    def request(method, params=None, **_kwargs):
        observed.update(method=method, params=params)
        return {"org": "group-acme", "spaceId": "space-1", "steps": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "join", "-", "--json"],
        input="mobe-invite:v3:from-stdin\n",
    )

    assert result.exit_code == 0, result.output
    assert observed == {
        "method": "org.join",
        "params": {"link": "mobe-invite:v3:from-stdin"},
    }


def test_org_join_never_starts_a_device_grant(monkeypatch, tmp_path: Path) -> None:
    home = _org_ipc_env(monkeypatch, tmp_path)
    (home / "settings.json").write_text(
        json.dumps(
            {
                "owner": "alicesmith",
                "identityMode": "oidc",
                "identityIssuer": "https://issuer.invalid",
                "userId": "user.feishu.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "username": "alicesmith",
                "identityClaims": {
                    "properties": {"oauth_Lark_unionId": "on_allen"}
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        _cli_get_services(),
        "resolve_profile",
        lambda: (
            NetworkProfile(
                org="acme",
                issuer="https://issuer.invalid",
                client_id="client-id",
            ),
            "profile.json",
        ),
    )
    issuer_requests: list[object] = []

    def refuse_issuer(*args: object, **kwargs: object) -> object:
        issuer_requests.append(args)
        raise AssertionError("org join must not reach the identity issuer")

    monkeypatch.setattr(OidcClient, "request_json", refuse_issuer)
    monkeypatch.setattr(webbrowser, "open", refuse_issuer)
    sent: list[str] = []

    def request(method, params=None, **_kwargs):
        sent.append(method)
        return {"org": "group-acme", "spaceId": "space-1", "steps": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, ["org", "join", "v3.payload", "--json"])

    assert result.exit_code == 0, result.output
    assert sent == ["org.join"]
    assert issuer_requests == []
    assert "binding" not in result.output
    settings = json.loads((home / "settings.json").read_text(encoding="utf-8"))
    assert "identityBinding" not in settings


def test_org_leave_and_remove_pass_their_arguments_through(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[dict[str, object]] = []

    def request(method, params=None, **_kwargs):
        calls.append({"method": method, "params": params})
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {"org": "group-acme", "operationId": "preview-id", "deviceIds": ["b1"],
                "phase": "complete" if params['confirmed'] else 'pending-confirmation'}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    left = CliRunner().invoke(
        _cli_root_app, ["org", "leave", "group-acme", "--yes", "--json"]
    )
    assert left.exit_code == 0, left.output
    assert json.loads(left.stdout)["phase"] == "complete"
    assert "on this machine" in left.stderr
    assert "permanently deletes this organization's files on this device and cannot be undone; copy the files you need elsewhere first" in left.stderr
    assert "administrator" in left.stderr
    assert "After leaving, this device currently cannot rejoin this organization." in left.stderr
    assert "global propagation" not in left.stderr
    removed = CliRunner().invoke(
        _cli_root_app, ["org", "remove", "group-acme", "bob", "--yes", "--json"]
    )
    assert removed.exit_code == 0, removed.output
    assert "global propagation" in removed.stderr
    assert calls == [
        {"method": "org.resolve", "params": {"org": "group-acme"}},
        {"method": "org.leave", "params": {"org": "group-acme", "confirmed": False}},
        {"method": "org.leave", "params": {"org": "group-acme", "confirmed": True, "operationId": "preview-id", "deviceIds": ["b1"]}},
        {"method": "org.resolve", "params": {"org": "group-acme"}},
        {"method": "org.remove", "params": {"org": "group-acme", "user": "bob", "confirmed": False}},
        {"method": "org.remove", "params": {"org": "group-acme", "user": "bob", "confirmed": True, "operationId": "preview-id", "deviceIds": ["b1"]}},
    ]


def test_org_leave_help_describes_local_departure() -> None:
    result = CliRunner().invoke(_cli_root_app, ["org", "leave", "--help"])

    assert result.exit_code == 0, result.output
    assert "on this machine" in result.stdout
    assert "Confirm local departure" in result.stdout


def test_org_leave_confirmation_failure_does_not_direct_members_to_authority(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {"operationId": "preview-id", "deviceIds": [],
                "phase": "tailnet-pending" if params["confirmed"] else "pending-confirmation"}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    runner = CliRunner()
    args = ["org", "leave", "group-acme", "--json"]
    unconfirmed = runner.invoke(_cli_root_app, args)
    assert unconfirmed.exit_code == 1
    assert json.loads(unconfirmed.stdout)["code"] == "CONFIRMATION_REQUIRED"
    assert "local departure" in unconfirmed.stdout
    assert "After leaving, this device currently cannot rejoin this organization." in unconfirmed.stderr

    pending = runner.invoke(_cli_root_app, [*args, "--yes"])
    assert pending.exit_code == 1
    assert json.loads(pending.stdout)["code"] == "INVALID_RESPONSE"
    assert "local departure" in pending.stdout
    assert "execute/retry on the pinned authority" not in pending.stdout


def test_org_leave_cli_uses_declared_sixty_second_deadline(
    monkeypatch, tmp_path: Path
) -> None:
    from mobe.kernel.impl.ipc import client as ipc_client

    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.delenv("MOBE_IPC_ROUNDTRIP_SECONDS", raising=False)
    monkeypatch.setattr(_cli_support, "ensure_listening", lambda *_args, **_kwargs: None)
    observed_timeouts: list[tuple[str, float | None]] = []

    def fake_once(method, params=None, *, timeout=None, **_kwargs):
        observed_timeouts.append((method, timeout))
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {
            "org": "group-acme",
            "operationId": "preview-id",
            "deviceIds": ["b1"],
            "phase": "complete" if (params or {}).get("confirmed") else "pending-confirmation",
        }

    monkeypatch.setattr(ipc_client, "daemon_request_once", fake_once)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "leave", "group-acme", "--yes", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert observed_timeouts == [
        ("org.resolve", 15.0),
        ("org.leave", 60.0),
        ("org.leave", 60.0),
    ]


def test_org_list_asks_the_daemon_for_this_nodes_orgs(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    observed: dict[str, object] = {}

    def request(method, params=None, **_kwargs):
        observed.update(method=method, params=params)
        return {"orgs": [{"org": "group-acme", "role": "owner", "devices": 2}]}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(_cli_root_app, ["org", "list", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["orgs"][0]["org"] == "group-acme"
    assert observed == {"method": "org.list", "params": None}


def test_org_pending_is_no_longer_an_org_command() -> None:
    result = CliRunner().invoke(_cli_root_app, ["org", "pending", "--help"])

    assert result.exit_code == 2, result.output
    assert "No such command" in result.stderr


def test_org_network_defaults_to_all_orgs_and_honors_an_explicit_one(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    calls: list[dict[str, object]] = []

    def request(method, params=None, **_kwargs):
        calls.append({"method": method, "params": params})
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {"orgs": ["group-acme"], "directory": {}, "sources": {}}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    default = CliRunner().invoke(_cli_root_app, ["org", "network", "--json"])
    assert default.exit_code == 0, default.output
    explicit = CliRunner().invoke(_cli_root_app, ["org", "network", "group-acme", "--json"])
    assert explicit.exit_code == 0, explicit.output
    assert calls == [
        {"method": "org.network", "params": {}},
        {"method": "org.resolve", "params": {"org": "group-acme"}},
        {"method": "org.network", "params": {"org": "group-acme"}},
    ]


def test_org_subcommands_keep_the_daemon_error_code(
    monkeypatch, tmp_path: Path
) -> None:
    """错误码沿用 daemon 返回的 code: the IPC failure surface passes through."""
    _org_ipc_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        raise _cli_get_services().CliError("unknown-space", "no space named group-ghost")

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "network", "group-ghost", "--json"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == "unknown-space"


def test_org_acl_grant_sends_the_operator_claim_and_until(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.delenv("MOBE_WORKER_ACTOR", raising=False)
    observed: dict[str, object] = {}

    def request(method, params=None, **_kwargs):
        observed.update(method=method, params=params)
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {
            "org": "group-acme",
            "agent": "agent:alice:node-a:worker",
            "grantedAtMs": 1,
            "untilMs": 2,
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        [
            "org", "acl", "grant", "group-acme", "worker",
            "--until", "2099-01-01T00:00:00+00:00", "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["ok"] is True
    assert observed["method"] == "org.acl.grant"
    params = observed["params"]
    assert params["org"] == "group-acme"
    assert params["agent"] == "worker"
    assert params["untilMs"] == 4070908800000
    # The terminal claims the local operator identity, never an agent name.
    assert str(params["from"]).startswith("user:")
    assert "sessionRef" not in params


def test_org_acl_grant_rejects_a_malformed_until(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.delenv("MOBE_WORKER_ACTOR", raising=False)

    def request(method, params=None, **_kwargs):  # pragma: no cover - must not run
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        raise AssertionError("the daemon must not be asked")

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app,
        ["org", "acl", "grant", "group-acme", "worker", "--until", "tomorrow", "--json"],
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == "INVALID_ARGUMENT"


def test_org_acl_worker_claim_carries_its_session_fence(
    monkeypatch, tmp_path: Path
) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MOBE_WORKER_ACTOR", "agent:alice:node-a:proxy")
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF", "session-proxy")
    observed: dict[str, object] = {}

    def request(method, params=None, **_kwargs):
        observed.update(method=method, params=params)
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {"org": "group-acme", "agent": "agent:alice:node-a:worker", "revoked": True}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "acl", "revoke", "group-acme", "worker", "--json"]
    )

    assert result.exit_code == 0, result.output
    params = observed["params"]
    assert params["from"] == "agent:alice:node-a:proxy"
    assert params["sessionRef"] == "session-proxy"


def test_org_acl_ls_renders_the_grant_table(monkeypatch, tmp_path: Path) -> None:
    _org_ipc_env(monkeypatch, tmp_path)
    monkeypatch.delenv("MOBE_WORKER_ACTOR", raising=False)

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        assert method == "org.acl.ls"
        return {
            "org": "group-acme",
            "grants": [
                {
                    "agent": "agent:alice:node-a:worker",
                    "grantedAtMs": 1764576000000,
                    "untilMs": None,
                }
            ],
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    machine = CliRunner().invoke(_cli_root_app, ["org", "acl", "ls", "group-acme", "--json"])
    assert machine.exit_code == 0, machine.output
    payload = json.loads(machine.stdout)
    assert payload["ok"] is True
    assert payload["grants"][0]["agent"] == "agent:alice:node-a:worker"

    human = CliRunner().invoke(_cli_root_app, ["org", "acl", "ls", "group-acme"])
    assert human.exit_code == 0, human.output
    assert "agent:alice:node-a:worker" in human.stdout
    assert "AGENT" in human.stdout


def test_org_invite_keeps_the_membership_timeout_code(monkeypatch, tmp_path: Path) -> None:
    """A bounded sidecar wait reaches the operator as its own code (0.5.5.1 hotfix).

    Not "Tailnet membership command failed" with a generic code: `--json`
    carries MEMBERSHIP_SIDECAR_TIMEOUT so a wrapper can retry or escalate on
    it, and the exit status is the failure exit.
    """
    _org_ipc_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        assert method == "org.invite"
        assert params == {"org": "group-acme", "verifyAccount": True}
        raise _cli_support.CliError(
            "MEMBERSHIP_SIDECAR_TIMEOUT",
            "Tailnet membership command invite-create timed out after 10s.",
            {"operation": "invite-create", "leg": "invite-create", "budgetSeconds": 10},
        )

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "invite", "group-acme", "--json"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert "timed out" in payload["error"]
    assert payload["data"] == {"operation": "invite-create", "leg": "invite-create", "budgetSeconds": 10}
