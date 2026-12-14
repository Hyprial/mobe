"""Offline tests for E2E-034 login-time environment and redacted failure reason tokens.

Decision record (E2E-034 login fix and redacted reason code, 2026-12-11):
- Verifies that staging_login_account disables forwarding and assigns a
  device-shaped MOBE_NODE_ID (8..200 chars, matching ^[A-Za-z0-9][A-Za-z0-9._:-]*$)
  synced with daemon.node_id before starting mobe login.
- Verifies redacted RESULT-line reason tokens for LOGIN_FAILED, LOGIN_TIMEOUT,
  BetterAuth approval failures, and Cloudflare edge challenges without ever
  emitting free-text errors, descriptions, messages, URLs, or account values.
- Never contacts any network service or reads real staging credentials.
"""

from __future__ import annotations

import email.message
import io
import json
import re
import runpy
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.daemon import NetworkProfile

ROOT = Path(__file__).resolve().parents[5]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
STAGING = "https://auth-staging.example.test"
PROD = "https://auth-prod.example.test"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")

TEST_ACCOUNTS = [
    {
        "username": "user-zero",
        "email": "tester-1@example.invalid",
        "password": "password-zero-111",
    },
    {
        "username": "user-one",
        "email": "tester-2@example.invalid",
        "password": "password-one-222",
    },
    {
        "username": "user-two",
        "email": "tester-3@example.invalid",
        "password": "password-two-333",
    },
]

ALLOWLISTED_OAUTH_ERRORS = (
    "authorization_pending",
    "slow_down",
    "access_denied",
    "expired_token",
    "invalid_grant",
    "invalid_client",
    "invalid_request",
    "invalid_scope",
    "unauthorized_client",
    "unsupported_grant_type",
    "server_error",
    "temporarily_unavailable",
)


@pytest.fixture(scope="module")
def runner() -> dict[str, Any]:
    return runpy.run_path(str(RUNNER))


def _valid_env(tmp_path: Path) -> dict[str, str]:
    tailcat = tmp_path / "mobe-tailcat"
    labrelay = tmp_path / "mobe-tailcat-labrelay"
    tailcat.write_text("#!/bin/sh\n", encoding="utf-8")
    labrelay.write_text("#!/bin/sh\n", encoding="utf-8")
    tailcat.chmod(0o700)
    labrelay.chmod(0o700)
    payload = {"origin": STAGING, "accounts": TEST_ACCOUNTS}
    return {
        "MOBE_TAILCAT_BINARY": str(tailcat),
        "MOBE_TAILCAT_LABRELAY": str(labrelay),
        "MOBE_STAGING_ISSUER": STAGING,
        "MOBE_PROD_ISSUER": PROD,
        "MOBE_STAGING_ACCOUNTS_JSON": json.dumps(payload),
    }


def _apply_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], tmp_path: Path) -> Path:
    for key in (
        "MOBE_TAILCAT_BINARY",
        "MOBE_TAILCAT_LABRELAY",
        "MOBE_STAGING_ISSUER",
        "MOBE_PROD_ISSUER",
        "MOBE_STAGING_ACCOUNTS_JSON",
        "MOBE_STAGING_IMAP_JSON",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(artifacts))
    return artifacts


def _write_fake_mobe(
    tmp_path: Path,
    *,
    stdout_text: str,
    exit_code: int = 0,
    emit_challenge: bool = True,
    record_env: bool = False,
    sleep_seconds: float = 0.0,
) -> Path:
    script = tmp_path / "fake-mobe"
    lines = [
        f"#!{sys.executable}",
        "import json, os, sys, time",
        "from pathlib import Path",
    ]
    if record_env:
        lines.append(
            "Path(os.environ['HOME'], 'login-env.json').write_text(json.dumps({"
            "'forwarding': os.environ.get('MOBE_FORWARDING'), "
            "'node_id': os.environ.get('MOBE_NODE_ID'), "
            "'argv': sys.argv[1:]"
            "}), encoding='utf-8')"
        )
    if emit_challenge:
        challenge = json.dumps({
            "event": "device",
            "verificationUri": f"{STAGING}/device",
            "userCode": "ABCD-EFGH",
        })
        lines.append(f"sys.stderr.write({challenge!r} + '\\n')")
        lines.append("sys.stderr.flush()")
    if sleep_seconds > 0:
        lines.append(f"time.sleep({sleep_seconds!r})")
    if stdout_text:
        lines.append(f"sys.stdout.write({stdout_text!r})")
        lines.append("sys.stdout.flush()")
    lines.append(f"raise SystemExit({exit_code!r})")
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script.chmod(0o700)
    return script


def _staging_account(runner: dict[str, Any], index: int = 0) -> Any:
    cls = runner["staging_login_account"].__globals__["StagingAccount"]
    row = TEST_ACCOUNTS[index]
    return cls(index=index, email=row["email"], password=row["password"], username=row["username"])


def _profile() -> NetworkProfile:
    return NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")


def test_login_env_disables_forwarding_and_sets_device_shaped_node_id(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    receipt = json.dumps({"ok": True, "identity": {"committed": True, "issuer": STAGING}})
    executable = _write_fake_mobe(tmp_path, stdout_text=receipt + "\n", exit_code=0, record_env=True)
    daemon = runner["IsolatedDaemon"](
        executable,
        tmp_path / "n1a-a",
        "n1a-a",
        listen="tcp/127.0.0.1:49001",
        tailcat_forwarding=True,
    )
    login_fn = runner["staging_login_account"]
    observed_node_ids: list[str] = []

    def fake_approve(*_a: Any, **_kw: Any) -> None:
        observed_node_ids.append(daemon.node_id)

    def fake_read_identity(_home: Path) -> tuple[Any, Any, Any]:
        recorded = json.loads((daemon.root / "login-env.json").read_text(encoding="utf-8"))
        dev_id = recorded["node_id"]
        return (
            SimpleNamespace(owner="owner-zero", issuer=STAGING, user_id="ou_zero"),
            SimpleNamespace(owner="owner-zero", device_id=dev_id, client_public="", server_public=""),
            SimpleNamespace(user_id="ou_zero"),
        )

    monkeypatch.setitem(login_fn.__globals__, "read_onboarding_identity", fake_read_identity)
    monkeypatch.setattr(daemon, "stop", lambda: None)
    monkeypatch.setattr(daemon, "wait_stopped", lambda: None)

    logged = login_fn(
        daemon,
        _profile(),
        "/opt/mobe-tailcat",
        _staging_account(runner, 0),
        checked_result_fn=runner["checked_result"],
        approve_fn=fake_approve,
    )
    recorded = json.loads((daemon.root / "login-env.json").read_text(encoding="utf-8"))
    assert recorded["forwarding"] == "off"
    node_id = recorded["node_id"]
    assert isinstance(node_id, str)
    assert 8 <= len(node_id) <= 200
    assert DEVICE_ID_RE.fullmatch(node_id) is not None
    assert observed_node_ids == [node_id]
    assert daemon.node_id == node_id
    assert logged.device_id == node_id


def test_fault_a_cli_answer_surfaces_redacted_reason_tokens_on_result_line(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fault_a_payload = {
        "ok": False,
        "code": "SUBMIT_OUTCOME_UNKNOWN",
        "error": f"the daemon stopped before serving for {STAGING} ({TEST_ACCOUNTS[0]['email']})",
        "data": {
            "state": "authenticated",
            "stage": "stopped",
            "identityCommitted": True,
            "nextSteps": ["mobe daemon start"],
        },
    }
    executable = _write_fake_mobe(
        tmp_path,
        stdout_text=json.dumps(fault_a_payload) + "\n",
        exit_code=1,
        emit_challenge=True,
    )
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    main_globals = runner["main"].__globals__
    core_globals = main_globals["run_s1"].__globals__
    reg_globals = main_globals["run_s2"].__globals__
    real_login = main_globals["staging_login_account"]

    def login_with_noop_approval(*args: Any, **kwargs: Any) -> Any:
        kwargs["approve_fn"] = lambda *_a, **_k: None
        return real_login(*args, **kwargs)

    monkeypatch.setitem(main_globals, "mobe_executable", lambda: executable)
    monkeypatch.setitem(core_globals, "staging_login_account", login_with_noop_approval)
    monkeypatch.setitem(reg_globals, "staging_login_account", login_with_noop_approval)
    monkeypatch.setitem(reg_globals, "mint_mobe_access_token", lambda *_a, **_k: "tok-login-reason")
    monkeypatch.setitem(reg_globals, "registry_get_default", lambda *_a, **_k: (404, None))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)

    rc = runner["main"]([])
    assert rc == 1
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 6
    s1_line = lines[0]
    assert s1_line.startswith("RESULT S1 FAIL step=login item=accounts[0].login code=LOGIN_FAILED ")
    expected_tail = (
        "reason=SUBMIT_OUTCOME_UNKNOWN state=authenticated stage=stopped "
        "identity-committed=true cli-exit=1 output=json challenge=seen approval=done"
    )
    assert s1_line.endswith(expected_tail)
    for forbidden in (
        "the daemon stopped",
        "mobe daemon start",
        STAGING,
        "tester-1",
        "example.invalid",
    ):
        assert forbidden not in s1_line
    assert lines[5].startswith("RESULT S6 FAIL step=login item=accounts[0].login code=LOGIN_FAILED ")
    assert lines[5].endswith(expected_tail)


@pytest.mark.parametrize("oauth_error", ALLOWLISTED_OAUTH_ERRORS)
def test_token_endpoint_failure_prints_issuer_status_and_allowlisted_error_without_description(
    runner: dict[str, Any],
    tmp_path: Path,
    oauth_error: str,
) -> None:
    payload = {
        "ok": False,
        "code": "ISSUER_UNREACHABLE",
        "error": f"token endpoint failed at {STAGING}/api/auth/oauth2/token",
        "data": {
            "state": "failed",
            "stage": "authenticating",
            "failure": {"code": "TOKEN_EXCHANGE_FAILED", "message": "raw failure secret text"},
            "errorData": {
                "status": 400,
                "error": oauth_error,
                "description": "sensitive device code explanation for tester-1@example.invalid",
            },
        },
    }
    executable = _write_fake_mobe(
        tmp_path,
        stdout_text=json.dumps(payload) + "\n",
        exit_code=1,
        emit_challenge=True,
    )
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "tok", "n1a-a", listen="tcp/127.0.0.1:49002")
    ScenarioFailure = runner["ScenarioFailure"]
    with pytest.raises(ScenarioFailure) as exc_info:
        runner["staging_login_account"](
            daemon,
            _profile(),
            "/opt/mobe-tailcat",
            _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"],
            approve_fn=lambda *_a, **_kw: None,
        )
    err = exc_info.value
    assert err.code == "LOGIN_FAILED"
    verdict = runner["SegmentVerdict"]("N1a", "FAIL", step=err.step, item=err.item, code=err.code, detail=err.detail)
    line = runner["format_result_line"](verdict)
    assert f"issuer-status=400 issuer-error={oauth_error}" in line
    assert "reason=ISSUER_UNREACHABLE state=failed stage=authenticating failure=TOKEN_EXCHANGE_FAILED" in line
    for forbidden in (
        "sensitive device code explanation",
        "raw failure secret text",
        "tester-1",
        "example.invalid",
        STAGING,
    ):
        assert forbidden not in line


def test_off_allowlist_values_print_redacted_and_urls_or_emails_never_reach_result_line(
    runner: dict[str, Any],
    tmp_path: Path,
) -> None:
    payload = {
        "ok": False,
        "code": "not_upper_code",
        "error": "failed at https://secret-issuer.example.invalid/token for tester-1@example.invalid",
        "data": {
            "state": "InvalidState",
            "stage": "STAGE_99",
            "identityCommitted": "maybe",
            "failure": {"code": "bad-failure-code", "message": "https://leak1.example.invalid"},
            "errorData": {
                "status": 999,
                "error": "custom_vendor_error",
                "description": "https://leak2.example.invalid tester-2@example.invalid",
            },
            "nextSteps": ["open https://leak3.example.invalid"],
        },
    }
    executable = _write_fake_mobe(
        tmp_path,
        stdout_text=json.dumps(payload) + "\n",
        exit_code=2,
        emit_challenge=True,
    )
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "bad", "n1a-a", listen="tcp/127.0.0.1:49003")
    ScenarioFailure = runner["ScenarioFailure"]
    with pytest.raises(ScenarioFailure) as exc_info:
        runner["staging_login_account"](
            daemon,
            _profile(),
            "/opt/mobe-tailcat",
            _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"],
            approve_fn=lambda *_a, **_kw: None,
        )
    err = exc_info.value
    expected = (
        "reason=[redacted] state=[redacted] stage=[redacted] "
        "identity-committed=[redacted] failure=[redacted] "
        "issuer-status=[redacted] issuer-error=[redacted] "
        "cli-exit=2 output=json challenge=seen approval=done"
    )
    assert err.detail == expected
    verdict = runner["SegmentVerdict"]("N1a", "FAIL", step=err.step, item=err.item, code=err.code, detail=err.detail)
    line = runner["format_result_line"](verdict)
    for forbidden in (
        "https://",
        "secret-issuer",
        "leak1",
        "leak2",
        "leak3",
        "tester-1",
        "tester-2",
        "example.invalid",
        "not_upper_code",
        "InvalidState",
        "STAGE_99",
        "bad-failure-code",
        "custom_vendor_error",
    ):
        assert forbidden not in line


def test_bool_issuer_status_is_redacted(runner: dict[str, Any], tmp_path: Path) -> None:
    payload = {
        "ok": False,
        "code": "ISSUER_UNREACHABLE",
        "data": {"errorData": {"status": True, "error": "server_error"}},
    }
    executable = _write_fake_mobe(
        tmp_path,
        stdout_text=json.dumps(payload) + "\n",
        exit_code=1,
        emit_challenge=False,
    )
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "boolst", "n1a-a", listen="tcp/127.0.0.1:49004")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        runner["staging_login_account"](
            daemon,
            _profile(),
            "/opt/mobe-tailcat",
            _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"],
            approve_fn=lambda *_a, **_kw: None,
        )
    assert "issuer-status=[redacted]" in exc_info.value.detail
    assert "issuer-error=server_error" in exc_info.value.detail


@pytest.mark.parametrize(
    ("stdout_text", "expected_output"),
    [
        ("", "empty"),
        ("   \n\t ", "empty"),
        ("plain text crash https://secret.example.invalid", "not-json"),
        ("[1, 2, 3]\n", "not-json"),
    ],
)
def test_empty_and_non_json_stdout_report_output_kind_without_raising(
    runner: dict[str, Any],
    tmp_path: Path,
    stdout_text: str,
    expected_output: str,
) -> None:
    executable = _write_fake_mobe(
        tmp_path,
        stdout_text=stdout_text,
        exit_code=1,
        emit_challenge=False,
    )
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "out", "n1a-a", listen="tcp/127.0.0.1:49005")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        runner["staging_login_account"](
            daemon,
            _profile(),
            "/opt/mobe-tailcat",
            _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"],
            approve_fn=lambda *_a, **_kw: None,
        )
    err = exc_info.value
    assert err.code == "LOGIN_FAILED"
    assert err.detail == f"cli-exit=1 output={expected_output} challenge=absent approval=not-run"
    assert "secret.example.invalid" not in err.detail


@pytest.mark.parametrize(
    ("emit_challenge", "expected_detail"),
    [
        (False, "challenge=absent approval=not-run"),
        (True, "challenge=seen approval=done"),
    ],
)
def test_login_timeout_reports_challenge_and_approval_tokens(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    emit_challenge: bool,
    expected_detail: str,
) -> None:
    executable = _write_fake_mobe(
        tmp_path,
        stdout_text="",
        exit_code=0,
        emit_challenge=emit_challenge,
        sleep_seconds=5.0,
    )
    login_fn = runner["staging_login_account"]
    monkeypatch.setitem(login_fn.__globals__, "LOGIN_TIMEOUT_SECONDS", 0.3)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "tmo", "n1a-a", listen="tcp/127.0.0.1:49006")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        login_fn(
            daemon,
            _profile(),
            "/opt/mobe-tailcat",
            _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"],
            approve_fn=lambda *_a, **_kw: None,
        )
    assert exc_info.value.code == "LOGIN_TIMEOUT"
    assert exc_info.value.detail == expected_detail


def test_approval_failures_carry_http_status_and_issuer_code_without_message(
    runner: dict[str, Any],
) -> None:
    approve = runner["approve_device_code"]
    ScenarioFailure = runner["ScenarioFailure"]
    email_addr = TEST_ACCOUNTS[0]["email"]

    def fail_sign_in(url: str, **_kw: Any) -> tuple[int, dict[str, Any], list[str]]:
        assert url.endswith("/api/auth/sign-in/email")
        return 401, {"code": "INVALID_EMAIL_OR_PASSWORD", "message": f"bad creds for {email_addr}"}, []

    with pytest.raises(ScenarioFailure) as exc1:
        approve(STAGING, TEST_ACCOUNTS[0], "ABCD-EFGH", account_index=0, http_request=fail_sign_in)
    assert exc1.value.code == "STAGING_SIGN_IN_FAILED"
    assert exc1.value.detail == "http-status=401 issuer-code=INVALID_EMAIL_OR_PASSWORD"
    assert "bad creds" not in exc1.value.detail and email_addr not in exc1.value.detail

    def fail_session(url: str, **_kw: Any) -> tuple[int, dict[str, Any], list[str]]:
        if url.endswith("/api/auth/sign-in/email"):
            return 200, {}, ["session=tok; Path=/"]
        if url.endswith("/api/auth/get-session"):
            return 200, {"user": {"email": "wrong@example.invalid"}, "message": "secret session note"}, []
        raise AssertionError(url)

    with pytest.raises(ScenarioFailure) as exc2:
        approve(STAGING, TEST_ACCOUNTS[0], "ABCD-EFGH", account_index=0, http_request=fail_session)
    assert exc2.value.code == "STAGING_SESSION_MISMATCH"
    assert exc2.value.detail == "http-status=200 issuer-code=absent"
    assert "secret session note" not in exc2.value.detail

    def fail_lookup(url: str, **_kw: Any) -> tuple[int, dict[str, Any], list[str]]:
        if url.endswith("/api/auth/sign-in/email"):
            return 200, {}, ["session=tok; Path=/"]
        if url.endswith("/api/auth/get-session"):
            return 200, {"user": {"email": email_addr, "emailVerified": True}}, []
        if "/api/auth/device?" in url:
            return 404, {"code": "DEVICE_CODE_NOT_FOUND", "message": "secret lookup note"}, []
        raise AssertionError(url)

    with pytest.raises(ScenarioFailure) as exc3:
        approve(STAGING, TEST_ACCOUNTS[0], "ABCD-EFGH", account_index=0, http_request=fail_lookup)
    assert exc3.value.code == "STAGING_DEVICE_NOT_FOUND"
    assert exc3.value.detail == "http-status=404 issuer-code=DEVICE_CODE_NOT_FOUND"
    assert "secret lookup note" not in exc3.value.detail

    def fail_approve(url: str, **_kw: Any) -> tuple[int, dict[str, Any], list[str]]:
        if url.endswith("/api/auth/sign-in/email"):
            return 200, {}, ["session=tok; Path=/"]
        if url.endswith("/api/auth/get-session"):
            return 200, {"user": {"email": email_addr, "emailVerified": True}}, []
        if "/api/auth/device?" in url:
            return 200, {"userCode": "ABCD-EFGH"}, []
        if url.endswith("/api/auth/device/approve"):
            return 400, {"code": "not-valid-code", "message": "secret approve note"}, []
        raise AssertionError(url)

    with pytest.raises(ScenarioFailure) as exc4:
        approve(STAGING, TEST_ACCOUNTS[0], "ABCD-EFGH", account_index=0, http_request=fail_approve)
    assert exc4.value.code == "STAGING_DEVICE_APPROVE_FAILED"
    assert exc4.value.detail == "http-status=400 issuer-code=[redacted]"
    assert "secret approve note" not in exc4.value.detail
    assert "not-valid-code" not in exc4.value.detail


def test_edge_challenge_header_raises_staging_edge_challenge(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_globals = runner["approve_device_code"].__globals__
    default_http = auth_globals["default_http_request"]
    ScenarioFailure = runner["ScenarioFailure"]

    headers_challenge = email.message.Message()
    headers_challenge["cf-mitigated"] = "challenge"
    headers_challenge["content-type"] = "text/html"

    class _ErrorOpener:
        def open(self, req: urllib.request.Request, timeout: float = 15.0) -> Any:
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "Forbidden",
                headers_challenge,
                io.BytesIO(b"<html>Just a moment...</html>"),
            )

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a, **_kw: _ErrorOpener())
    with pytest.raises(ScenarioFailure) as exc_err:
        default_http(f"{STAGING}/api/auth/sign-in/email", method="POST", headers={}, body=b"{}")
    assert exc_err.value.step == "login"
    assert exc_err.value.item == "http"
    assert exc_err.value.code == "STAGING_EDGE_CHALLENGE"
    assert exc_err.value.detail == "http-status=403"

    headers_plain = email.message.Message()
    headers_plain["content-type"] = "application/json"
    headers_plain["Set-Cookie"] = "session=abc; Path=/"

    class _PlainErrorOpener:
        def open(self, req: urllib.request.Request, timeout: float = 15.0) -> Any:
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "Forbidden",
                headers_plain,
                io.BytesIO(b'{"code":"EMAIL_NOT_VERIFIED"}'),
            )

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a, **_kw: _PlainErrorOpener())
    status, parsed, set_cookies = default_http(
        f"{STAGING}/api/auth/sign-in/email",
        method="POST",
        headers={},
        body=b"{}",
    )
    assert status == 403
    assert parsed == {"code": "EMAIL_NOT_VERIFIED"}
    assert set_cookies == ["session=abc; Path=/"]
