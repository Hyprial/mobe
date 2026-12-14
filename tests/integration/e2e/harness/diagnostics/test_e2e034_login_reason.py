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
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.daemon import NetworkProfile
from mobe.kernel import RequestPortError

ROOT = Path(__file__).resolve().parents[5]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
STAGING = "https://auth-staging.example.test"
PROD = "https://auth-prod.example.test"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")

TEST_ACCOUNTS = [
    {"username": "user-zero", "email": "tester-1@example.invalid", "password": "password-zero-111"},
    {"username": "user-one", "email": "tester-2@example.invalid", "password": "password-one-222"},
    {"username": "user-two", "email": "tester-3@example.invalid", "password": "password-two-333"},
]

ALLOWLISTED_OAUTH_ERRORS = (
    "authorization_pending", "slow_down", "access_denied", "expired_token",
    "invalid_grant", "invalid_client", "invalid_request", "invalid_scope",
    "unauthorized_client", "unsupported_grant_type", "server_error", "temporarily_unavailable",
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
        "MOBE_TAILCAT_BINARY", "MOBE_TAILCAT_LABRELAY", "MOBE_STAGING_ISSUER",
        "MOBE_PROD_ISSUER", "MOBE_STAGING_ACCOUNTS_JSON", "MOBE_STAGING_IMAP_JSON",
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


def test_login_env_enables_forwarding_and_sets_device_shaped_node_id(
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
    assert recorded["forwarding"] == "on"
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
    monkeypatch.setitem(real_login.__globals__, "start_bootstrap_daemon_for_login", lambda _d: None)
    agent_globals = main_globals["run_s7"].__globals__
    for g in (core_globals, reg_globals, agent_globals):
        monkeypatch.setitem(g, "mint_mobe_access_token", lambda *_a, **_k: "tok-login-reason")
        monkeypatch.setitem(g, "registry_get_default", lambda *_a, **_k: (404, None))
        monkeypatch.setitem(g, "staging_login_account", login_with_noop_approval)
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)

    rc = runner["main"]([])
    assert rc == 1
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 10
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
    executable = _write_fake_mobe(tmp_path, stdout_text=json.dumps(payload) + "\n", exit_code=1, emit_challenge=True)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "tok", "n1a-a", listen="tcp/127.0.0.1:49002")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        runner["staging_login_account"](
            daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_kw: None,
        )
    err = exc_info.value
    assert err.code == "LOGIN_FAILED"
    verdict = runner["SegmentVerdict"]("N1a", "FAIL", step=err.step, item=err.item, code=err.code, detail=err.detail)
    line = runner["format_result_line"](verdict)
    assert f"issuer-status=400 issuer-error={oauth_error}" in line
    assert "reason=ISSUER_UNREACHABLE state=failed stage=authenticating failure=TOKEN_EXCHANGE_FAILED" in line
    for forbidden in ("sensitive device code explanation", "raw failure secret text", "tester-1", "example.invalid", STAGING):
        assert forbidden not in line


def test_off_allowlist_values_print_redacted_and_urls_or_emails_never_reach_result_line(
    runner: dict[str, Any], tmp_path: Path,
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
    executable = _write_fake_mobe(tmp_path, stdout_text=json.dumps(payload) + "\n", exit_code=2, emit_challenge=True)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "bad", "n1a-a", listen="tcp/127.0.0.1:49003")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        runner["staging_login_account"](
            daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_kw: None,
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
        "https://", "secret-issuer", "leak1", "leak2", "leak3", "tester-1", "tester-2",
        "example.invalid", "not_upper_code", "InvalidState", "STAGE_99", "bad-failure-code", "custom_vendor_error",
    ):
        assert forbidden not in line


def test_bool_issuer_status_is_redacted(runner: dict[str, Any], tmp_path: Path) -> None:
    payload = {"ok": False, "code": "ISSUER_UNREACHABLE", "data": {"errorData": {"status": True, "error": "server_error"}}}
    executable = _write_fake_mobe(tmp_path, stdout_text=json.dumps(payload) + "\n", exit_code=1, emit_challenge=False)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "boolst", "n1a-a", listen="tcp/127.0.0.1:49004")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        runner["staging_login_account"](
            daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_kw: None,
        )
    assert "issuer-status=[redacted]" in exc_info.value.detail
    assert "issuer-error=server_error" in exc_info.value.detail


@pytest.mark.parametrize(
    ("stdout_text", "expected_output"),
    [("", "empty"), ("   \n\t ", "empty"), ("plain text crash https://secret.example.invalid", "not-json"), ("[1, 2, 3]\n", "not-json")],
)
def test_empty_and_non_json_stdout_report_output_kind_without_raising(
    runner: dict[str, Any], tmp_path: Path, stdout_text: str, expected_output: str,
) -> None:
    executable = _write_fake_mobe(tmp_path, stdout_text=stdout_text, exit_code=1, emit_challenge=False)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "out", "n1a-a", listen="tcp/127.0.0.1:49005")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        runner["staging_login_account"](
            daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_kw: None,
        )
    err = exc_info.value
    assert err.code == "LOGIN_FAILED"
    assert err.detail == f"cli-exit=1 output={expected_output} challenge=absent approval=not-run"
    assert "secret.example.invalid" not in err.detail


@pytest.mark.parametrize(
    ("emit_challenge", "expected_detail"),
    [(False, "challenge=absent approval=not-run"), (True, "challenge=seen approval=done")],
)
def test_login_timeout_reports_challenge_and_approval_tokens(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, emit_challenge: bool, expected_detail: str,
) -> None:
    executable = _write_fake_mobe(tmp_path, stdout_text="", exit_code=0, emit_challenge=emit_challenge, sleep_seconds=5.0)
    login_fn = runner["staging_login_account"]
    monkeypatch.setitem(login_fn.__globals__, "LOGIN_TIMEOUT_SECONDS", 0.3)
    daemon = runner["IsolatedDaemon"](executable, tmp_path / "tmo", "n1a-a", listen="tcp/127.0.0.1:49006")
    with pytest.raises(runner["ScenarioFailure"]) as exc_info:
        login_fn(
            daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
            checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_kw: None,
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
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    default_http = runner["approve_device_code"].__globals__["default_http_request"]
    headers_challenge = email.message.Message()
    headers_challenge["cf-mitigated"] = "challenge"
    headers_challenge["content-type"] = "text/html"

    class _ErrorOpener:
        def open(self, req: urllib.request.Request, timeout: float = 15.0) -> Any:
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", headers_challenge, io.BytesIO(b"<html>Just a moment...</html>"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a, **_kw: _ErrorOpener())
    with pytest.raises(runner["ScenarioFailure"]) as exc_err:
        default_http(f"{STAGING}/api/auth/sign-in/email", method="POST", headers={}, body=b"{}")
    assert (exc_err.value.step, exc_err.value.item, exc_err.value.code, exc_err.value.detail) == ("login", "http", "STAGING_EDGE_CHALLENGE", "http-status=403")

    headers_plain = email.message.Message()
    headers_plain["content-type"] = "application/json"
    headers_plain["Set-Cookie"] = "session=abc; Path=/"

    class _PlainErrorOpener:
        def open(self, req: urllib.request.Request, timeout: float = 15.0) -> Any:
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", headers_plain, io.BytesIO(b'{"code":"EMAIL_NOT_VERIFIED"}'))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a, **_kw: _PlainErrorOpener())
    status, parsed, set_cookies = default_http(f"{STAGING}/api/auth/sign-in/email", method="POST", headers={}, body=b"{}")
    assert status == 403 and parsed == {"code": "EMAIL_NOT_VERIFIED"} and set_cookies == ["session=abc; Path=/"]


def test_e2_integrated_login_forwarding_s2_first_order_and_non_orphaning_authority_cleanup(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    main_globals = runner["main"].__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    labrelay_derp = {"host": "127.0.0.1", "derpPort": 3340, "stunPort": 3341, "insecureForTests": True}
    execution_log: list[str] = []
    registry_defaults: dict[int, dict[str, Any]] = {}
    live_authorities: dict[str, Any] = {}
    deleted_on_daemon: list[tuple[str, str]] = []
    login_envs: list[dict[str, Any]] = []

    def _make_stub_segment(seg_name: str, accounts_used: tuple[int, ...]) -> Any:
        def _run(root: Path, executable: Path, cfg: Any, profile: Any, derp: dict[str, Any], counter: Any, protected: set[str], **kwargs: Any) -> Any:
            _ = (executable, cfg, profile, counter)
            execution_log.append(seg_name)
            assert kwargs.get("default_tracker") is not None, "segment must receive shared RunDefaultTracker"
            if seg_name == "S2":
                assert 0 not in registry_defaults, "S2 must run before any segment creates account 0 default"
                winner_uuid = "11111111-1111-4111-8111-111111111111"
                registry_defaults[0] = {"id": winner_uuid, "type": "personal", "creator": "ou_0"}
                for d_name, role in (("s2-d2", "authority"), ("s2-d1", "member")):
                    st = root / d_name / "home" / "tailnet" / "membership.json"
                    st.parent.mkdir(parents=True, exist_ok=True)
                    st.write_text(json.dumps({"tailnets": {winner_uuid: {"role": role, "members": {}}}}), encoding="utf-8")
                live_authorities[winner_uuid] = "s2-d2"
                deleted_on_daemon.append(("s2-d2", winner_uuid))
                registry_defaults.pop(0, None)
                live_authorities.pop(winner_uuid, None)
                return runner["SegmentVerdict"]("S2", "PASS"), {"verdict": "PASS"}
            for acc_idx in accounts_used:
                existing = registry_defaults.get(acc_idx)
                if existing is not None and existing["id"] not in live_authorities:
                    raise AssertionError(f"{seg_name} hit orphaned default authority for accounts[{acc_idx}]")
                login_envs.append({"segment": seg_name, "account": acc_idx, "derp": derp})
            return runner["SegmentVerdict"](seg_name, "PASS"), {"verdict": "PASS"}
        return _run

    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    for k, s, accs in (
        ("_run_s2", "S2", (0,)), ("_run_s1", "S1", (0, 1)), ("_run_s3", "S3", (0, 1)),
        ("_run_s4", "S4", (0, 2)), ("_run_s5", "S5", (0, 1)), ("_run_s6", "S6", (0, 1, 2)),
        ("_run_s7", "S7", (0, 1, 2)), ("_run_s8", "S8", (0, 1)), ("_run_s9", "S9", (0, 1)), ("_run_s10", "S10", ()),
    ):
        monkeypatch.setitem(main_globals, k, _make_stub_segment(s, accs))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), labrelay_derp))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)

    verdicts, evidence, _protected = main_globals["_execute_staging"](config)
    exp_exec = ["S2", "S1", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"]
    assert execution_log == exp_exec and [v.segment for v in verdicts] == list(runner["SEGMENT_NAMES"])
    assert evidence.get("executionOrder") == exp_exec and all(v.status == "PASS" for v in verdicts)
    assert all(item["derp"] == labrelay_derp for item in login_envs) and deleted_on_daemon == [("s2-d2", "11111111-1111-4111-8111-111111111111")]

    tracker = main_globals["RunDefaultTracker"]()
    preexisting_u2 = "22222222-2222-4222-8222-222222222222"
    run_created_u0 = "33333333-3333-4333-8333-333333333333"
    active_by_tok: dict[str, dict[str, Any] | None] = {"tok-0": None, "tok-2": {"id": preexisting_u2, "type": "personal"}}
    deleted_calls: list[tuple[str, str]] = []
    d_auth = SimpleNamespace(root=tmp_path / "auth-d2", name="d2")
    d_mem = SimpleNamespace(root=tmp_path / "mem-d1", name="d1")
    for node, role in ((d_auth, "authority"), (d_mem, "member")):
        p = node.root / "home" / "tailnet" / "membership.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"tailnets": {run_created_u0: {"role": role, "members": {}}}}), encoding="utf-8")

    def fake_get_def(_issuer: str, tok: str, **_k: Any) -> tuple[int, dict[str, Any] | None]:
        row = active_by_tok.get(tok)
        return (200, row) if row is not None else (404, None)

    def fake_req(daemon: Any, method: str, params: dict[str, Any], **_k: Any) -> dict[str, Any]:
        if method == "org.list":
            return {"orgs": [{"org": "group-personal-u0", "spaceId": run_created_u0}]}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.delete":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": "op-del-u0"}
            deleted_calls.append((daemon.name, str(params["org"])))
            active_by_tok["tok-0"] = None
            return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]}
        raise AssertionError(method)

    prot: set[str] = set()
    assert tracker.ensure_account_before_login(
        STAGING, config.accounts[0], protected=prot, step="pre",
        mint_fn=lambda _i, a, **_k: f"tok-{a.index}", get_default_fn=fake_get_def,
    ) is None
    assert tracker.ensure_account_before_login(
        STAGING, config.accounts[2], protected=prot, step="pre",
        mint_fn=lambda _i, a, **_k: f"tok-{a.index}", get_default_fn=fake_get_def,
    ) == preexisting_u2
    active_by_tok["tok-0"] = {"id": run_created_u0, "type": "personal"}
    c0 = tracker.cleanup_run_created_default(
        STAGING, config.accounts[0], [("d1", d_mem), ("d2", d_auth)],
        protected=prot, step="teardown", mint_fn=lambda _i, a, **_k: f"tok-{a.index}",
        get_default_fn=fake_get_def, request_fn=fake_req,
    )
    assert c0 == {"cleaned": True, "authoritySlot": "d2", "preexistingPreserved": False}
    assert deleted_calls == [("d2", "group-personal-u0")]
    c2 = tracker.cleanup_run_created_default(
        STAGING, config.accounts[2], [("c1", d_mem)],
        protected=prot, step="teardown", mint_fn=lambda _i, a, **_k: f"tok-{a.index}",
        get_default_fn=fake_get_def, request_fn=fake_req,
    )
    assert c2 == {"cleaned": False, "preexistingPreserved": True}
    assert active_by_tok["tok-2"] == {"id": preexisting_u2, "type": "personal"}
    active_by_tok["tok-0"] = {"id": run_created_u0, "type": "personal"}
    with pytest.raises(runner["ScenarioFailure"]) as leftover_exc:
        tracker.ensure_account_before_login(
            STAGING, config.accounts[0], protected=prot, step="pre",
            mint_fn=lambda _i, a, **_k: f"tok-{a.index}", get_default_fn=fake_get_def,
        )
    assert leftover_exc.value.code == "DEFAULT_ORG_LEFTOVER"
    with pytest.raises(runner["ScenarioFailure"]) as unavail_exc:
        tracker.cleanup_run_created_default(
            STAGING, config.accounts[0], [("d1", d_mem)],
            protected=prot, step="teardown", mint_fn=lambda _i, a, **_k: f"tok-{a.index}",
            get_default_fn=fake_get_def, request_fn=fake_req,
        )
    assert unavail_exc.value.code == "DEFAULT_AUTHORITY_UNAVAILABLE"


def test_staging_login_requires_forwarding_on_and_pinned_labrelay_before_login(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    receipt = json.dumps({"ok": True, "identity": {"committed": True, "issuer": STAGING}})
    script = tmp_path / "fake-mobe-e2"
    script.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, os, sys",
                "from pathlib import Path",
                "if sys.argv[1:3] == ['daemon', 'run']:",
                "    Path(os.environ['HOME'], 'bootstrap-env.json').write_text(json.dumps({",
                "        'forwarding': os.environ.get('MOBE_FORWARDING'),",
                "        'listen': os.environ.get('MOBE_ZENOH_LISTEN'),",
                "        'target': os.environ.get('MOBE_FORWARDING_INBOUND_TARGET'),",
                "        'derp': os.environ.get('MOBE_TAILCAT_DERP'),",
                "        'owner': os.environ.get('MOBE_OWNER'),",
                "        'isolated': os.environ.get('MOBE_NETWORK_ISOLATED'),",
                "    }), encoding='utf-8')",
                "    raise SystemExit(0)",
                "Path(os.environ['HOME'], 'login-env.json').write_text(json.dumps({",
                "    'forwarding': os.environ.get('MOBE_FORWARDING'),",
                "    'listen': os.environ.get('MOBE_ZENOH_LISTEN'),",
                "    'target': os.environ.get('MOBE_FORWARDING_INBOUND_TARGET'),",
                "    'derp': os.environ.get('MOBE_TAILCAT_DERP'),",
                "    'node_id': os.environ.get('MOBE_NODE_ID'),",
                "    'isolated': os.environ.get('MOBE_NETWORK_ISOLATED'),",
                "}), encoding='utf-8')",
                f"sys.stderr.write({json.dumps({'event': 'device', 'verificationUri': f'{STAGING}/device', 'userCode': 'ABCD-EFGH'})!r} + '\\n')",
                "sys.stderr.flush()",
                f"sys.stdout.write({(receipt + chr(10))!r})",
                "sys.stdout.flush()",
                "raise SystemExit(0)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    derp = {"host": "127.0.0.1", "derpPort": 3340, "stunPort": 3341, "insecureForTests": True}
    daemon = runner["IsolatedDaemon"](script, tmp_path / "e2-d1", "e2-d1", listen="tcp/127.0.0.1:49010", tailcat_forwarding=True)
    login_fn = runner["staging_login_account"]
    auth_globals = login_fn.__globals__
    bootstrap_started: list[dict[str, Any]] = []

    def fake_read_identity(_home: Path) -> tuple[Any, Any, Any]:
        dev_id = json.loads((daemon.root / "login-env.json").read_text(encoding="utf-8"))["node_id"]
        return (
            SimpleNamespace(owner="owner-zero", issuer=STAGING, user_id="ou_zero"),
            SimpleNamespace(owner="owner-zero", device_id=dev_id, client_public="", server_public=""),
            SimpleNamespace(user_id="ou_zero"),
        )

    monkeypatch.setitem(auth_globals, "read_onboarding_identity", fake_read_identity)
    monkeypatch.setitem(auth_globals, "start_bootstrap_daemon_for_login", lambda d: bootstrap_started.append(dict(d.env)) or None)
    monkeypatch.setattr(daemon, "stop", lambda: None)
    monkeypatch.setattr(daemon, "wait_stopped", lambda: None)
    monkeypatch.setattr(daemon, "use_committed_tailcat_identity", lambda *_a, **_k: None)

    logged = login_fn(
        daemon, _profile(), "/opt/mobe-tailcat", _staging_account(runner, 0),
        checked_result_fn=runner["checked_result"], approve_fn=lambda *_a, **_k: None, derp=derp, keep_running=True,
    )
    assert logged.owner == "owner-zero" and len(bootstrap_started) == 1
    boot_env = bootstrap_started[0]
    assert boot_env["MOBE_FORWARDING"] == "on" and boot_env.get("MOBE_OWNER") is None and boot_env.get("MOBE_NETWORK_ISOLATED") == "0"
    assert boot_env["MOBE_ZENOH_LISTEN"].startswith("unixsock-stream/") and boot_env["MOBE_FORWARDING_INBOUND_TARGET"].startswith("unix:")
    assert json.loads(boot_env["MOBE_TAILCAT_DERP"]) == derp
    recorded = json.loads((daemon.root / "login-env.json").read_text(encoding="utf-8"))
    assert recorded["forwarding"] == "on" and json.loads(recorded["derp"]) == derp


@pytest.mark.parametrize("trigger_kind", ["http_500", "missing_table", "login_org_registry_unavailable"])
def test_stop_on_first_registry_error_halts_later_segments_with_cleanup_and_redaction(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    trigger_kind: str,
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    main_globals = runner["main"].__globals__
    reg_globals = main_globals["run_s2"].__globals__
    reg_client_globals = reg_globals["registry_get_default"].__globals__
    auth_globals = main_globals["staging_login_account"].__globals__
    labrelay_stopped = [False]
    later_segments_called: list[str] = []

    def _forbidden_later(seg_name: str) -> Any:
        def _run(*_a: Any, **_kw: Any) -> Any:
            later_segments_called.append(seg_name)
            return runner["SegmentVerdict"](seg_name, "PASS"), {"verdict": "PASS"}
        return _run

    for key, seg in (
        ("_run_s1", "S1"), ("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"),
        ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"), ("_run_s10", "S10"),
    ):
        monkeypatch.setitem(main_globals, key, _forbidden_later(seg))
    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: labrelay_stopped.__setitem__(0, True))
    monkeypatch.setitem(reg_globals, "mint_mobe_access_token", lambda *_a, **_k: "tok-stop-secret-99")

    if trigger_kind == "http_500":
        monkeypatch.setitem(
            reg_client_globals,
            "default_http_request",
            lambda *_a, **_k: (500, {"error": "SQLITE_ERROR: no such table: org_member secret-body-xyz"}, []),
        )
    elif trigger_kind == "missing_table":
        monkeypatch.setitem(
            reg_client_globals,
            "default_http_request",
            lambda *_a, **_k: (400, {"message": "no such table: org_registry secret-body-xyz"}, []),
        )
    else:
        payload = {
            "ok": False,
            "code": "ORG_REGISTRY_UNAVAILABLE",
            "error": "raw upstream sqlite no such table secret-body-xyz",
            "data": {"state": "authenticated", "stage": "stopped", "failure": {"code": "ORG_REGISTRY_UNAVAILABLE"}},
        }
        fake_bin = _write_fake_mobe(tmp_path, stdout_text=json.dumps(payload) + "\n", exit_code=1, emit_challenge=True)
        monkeypatch.setitem(main_globals, "mobe_executable", lambda: fake_bin)
        monkeypatch.setitem(reg_globals, "registry_get_default", lambda *_a, **_k: (404, None))
        real_login = main_globals["staging_login_account"]
        monkeypatch.setitem(auth_globals, "start_bootstrap_daemon_for_login", lambda _d: None)
        monkeypatch.setitem(
            reg_globals,
            "staging_login_account",
            lambda *a, **kw: real_login(*a, **{**kw, "approve_fn": lambda *_x, **_y: None}),
        )

    rc = runner["main"]([])
    assert rc == 1
    assert labrelay_stopped[0] is True
    assert later_segments_called == []
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 10
    by_seg = {line.split()[1]: line for line in lines}
    assert by_seg["S2"].startswith("RESULT S2 FAIL ")
    for rem in ("S1", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"):
        assert by_seg[rem].startswith(f"RESULT {rem} BLOCKED ")
        assert "REGISTRY_UNAVAILABLE" in by_seg[rem]
        assert "stopped-after=S2" in by_seg[rem]
    for leaked in ("no such table", "SQLITE_ERROR", "secret-body-xyz", "tok-stop-secret-99", STAGING, "tester-1"):
        assert leaked not in out


def test_fatal_teardown_after_nonfatal_primary_stops_later_segments_and_skips_reentry(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    main_globals = runner["main"].__globals__
    core_globals = main_globals["run_s1"].__globals__
    reg_client_globals = core_globals["registry_get_default"].__globals__
    later_called: list[str] = []
    stopped_daemons: list[str] = []
    labrelay_stopped = [False]
    default_reads: list[str] = []

    class _FakeDaemon:
        def __init__(self, _exe: Path, root: Path, name: str, **_kw: Any) -> None:
            self.root, self.name, self.node_id, self.env = root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
        def command(self, *args: str, **_kw: Any) -> dict[str, Any]:
            raise runner["ScenarioFailure"]("nonfatal root create error", step="step2", item="org.create", code="ORG_CREATE_FAILED")
        def stop(self) -> None:
            stopped_daemons.append(self.name)
        def wait_stopped(self) -> None:
            return None

    def _fake_http(url: str, *, method: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any], list[str]]:
        _ = (method, body)
        tok = headers.get("authorization", "")
        default_reads.append(tok)
        if len(default_reads) <= 2:
            return 404, {"error": "not_found"}, []
        return 500, {"error": "SQLITE_ERROR: no such table: org_default secret-td-xyz"}, []

    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(main_globals, "_run_s2", lambda *_a, **_k: (runner["SegmentVerdict"]("S2", "PASS"), {"verdict": "PASS"}))
    for key, seg in (("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"), ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"), ("_run_s10", "S10")):
        monkeypatch.setitem(main_globals, key, lambda *_a, _s=seg, **_k: (later_called.append(_s) or runner["SegmentVerdict"](_s, "PASS"), {"verdict": "PASS"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: labrelay_stopped.__setitem__(0, True))
    monkeypatch.setitem(core_globals, "IsolatedDaemon", _FakeDaemon)
    monkeypatch.setitem(core_globals, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-td-{acc.index}")
    monkeypatch.setitem(reg_client_globals, "default_http_request", _fake_http)
    login_seq = [0]
    monkeypatch.setitem(core_globals, "staging_login_account", lambda d, _p, _b, acc, **_k: SimpleNamespace(account_index=acc.index, owner=f"owner-{acc.index}", user_id=f"ou_{acc.index}", device_id=f"d.td{login_seq.__setitem__(0, login_seq[0]+1) or login_seq[0]:030x}", device=None))
    monkeypatch.setitem(core_globals, "configure_and_start_daemon", lambda *_a, **_k: None)
    monkeypatch.setitem(core_globals, "capture_home_baseline", lambda *_a, **_k: SimpleNamespace(tailnet_ids=frozenset(), org_space_ids=frozenset()))
    monkeypatch.setitem(core_globals, "assert_target_group_absent", lambda *_a, **_k: {"targetRosterPresent": False})
    monkeypatch.setitem(core_globals, "probe_neighbors_unreachable", lambda *_a, **_k: {"reachable": False})

    rc = runner["main"]([])
    assert rc == 1
    assert later_called == []
    assert labrelay_stopped[0] is True
    assert set(stopped_daemons) >= {"s1-a1", "s1-a2", "s1-b1", "s1-b2"}
    assert len(default_reads) == 3
    out = capsys.readouterr().out
    by_seg = {line.split()[1]: line for line in out.splitlines() if line.startswith("RESULT ")}
    assert by_seg["S1"].startswith("RESULT S1 FAIL ")
    for rem in ("S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"):
        assert by_seg[rem].startswith(f"RESULT {rem} BLOCKED ") and "REGISTRY_UNAVAILABLE" in by_seg[rem] and "stopped-after=S1" in by_seg[rem]
    ev_text = next(artifacts.glob("e2e-034-evidence-*.json")).read_text(encoding="utf-8")
    ev = json.loads(ev_text)
    assert ev["S1"].get("stopRun") is True and ev["S1"].get("cleanupIncomplete") is True
    for leaked in ("no such table", "secret-td-xyz", "tok-td-0", "tok-td-1"):
        assert leaked not in out and leaked not in ev_text


def test_s2_concurrent_login_prioritizes_fatal_registry_error_and_skips_teardown_reentry(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    main_globals = runner["main"].__globals__
    reg_globals = main_globals["run_s2"].__globals__
    RegistryFatalFailure = main_globals["staging_login_account"].__globals__["RegistryFatalFailure"]
    later_called: list[str] = []
    stopped_daemons: list[str] = []
    default_calls = [0]
    labrelay_stopped = [False]
    first_done = threading.Event()

    class _FakeS2:
        def __init__(self, _exe: Path, root: Path, name: str, **_kw: Any) -> None:
            self.root, self.name, self.node_id, self.env = root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
        def stop(self) -> None:
            stopped_daemons.append(self.name)
        def wait_stopped(self) -> None:
            return None

    def _racy_login(daemon: Any, *_a: Any, **_k: Any) -> Any:
        if daemon.name == "s2-d1":
            first_done.set()
            raise runner["ScenarioFailure"]("nonfatal d1 login error", step="login", item="accounts[0].login", code="LOGIN_FAILED", detail="reason=SUBMIT_OUTCOME_UNKNOWN")
        first_done.wait(timeout=5.0)
        raise RegistryFatalFailure("d2 registry unavailable", step="login", item="accounts[0].login", code="LOGIN_FAILED", detail="reason=ORG_REGISTRY_UNAVAILABLE")

    def _counting_get_default(*_a: Any, **_k: Any) -> tuple[int, dict[str, Any] | None]:
        default_calls[0] += 1
        return 404, None

    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    for key, seg in (("_run_s1", "S1"), ("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"), ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"), ("_run_s10", "S10")):
        monkeypatch.setitem(main_globals, key, lambda *_a, _s=seg, **_k: (later_called.append(_s) or runner["SegmentVerdict"](_s, "PASS"), {"verdict": "PASS"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: labrelay_stopped.__setitem__(0, True))
    monkeypatch.setitem(reg_globals, "IsolatedDaemon", _FakeS2)
    monkeypatch.setitem(reg_globals, "mint_mobe_access_token", lambda *_a, **_k: "tok-s2-race")
    monkeypatch.setitem(reg_globals, "registry_get_default", _counting_get_default)
    monkeypatch.setitem(reg_globals, "staging_login_account", _racy_login)

    rc = runner["main"]([])
    assert rc == 1
    assert later_called == []
    assert default_calls[0] == 1
    assert labrelay_stopped[0] is True
    assert set(stopped_daemons) >= {"s2-d1", "s2-d2"}
    out = capsys.readouterr().out
    by_seg = {line.split()[1]: line for line in out.splitlines() if line.startswith("RESULT ")}
    assert by_seg["S2"].startswith("RESULT S2 FAIL ") and "ORG_REGISTRY_UNAVAILABLE" in by_seg["S2"]
    for rem in ("S1", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"):
        assert by_seg[rem].startswith(f"RESULT {rem} BLOCKED ") and "stopped-after=S2" in by_seg[rem]


@pytest.mark.parametrize("confirm_mode", ["exception", "incomplete_ok", "incomplete_phase_only"])
def test_ambiguous_confirmed_delete_stops_with_teardown_outcome_unknown_and_good_control(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str], confirm_mode: str,
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    main_globals, core_globals = runner["main"].__globals__, runner["main"].__globals__["run_s1"].__globals__
    probes_globals = core_globals["cleanup_org_on_authority"].__globals__
    reg_globals = core_globals["finalize_segment_teardown"].__globals__
    later_called, stopped_daemons, default_reads, labrelay_stopped = [], [], [0], [False]
    uid4 = "44444444-4444-4444-8444-444444444444"

    class _FakeS1:
        def __init__(self, _exe: Path, root: Path, name: str, **_kw: Any) -> None:
            self.root, self.name, self.node_id, self.env = root, name, name, {}
            (self.root / "state").mkdir(parents=True, exist_ok=True)
            (self.root / "state" / "daemon.sock").write_text("", encoding="utf-8")
        def stop(self) -> None:
            stopped_daemons.append(self.name)
        def wait_stopped(self) -> None:
            return None

    def _ambig_rpc(_d: Any, m: str, p: dict[str, Any], **_k: Any) -> dict[str, Any]:
        if m == "org.request_policy.set":
            return {"ok": True}
        if m == "org.delete" and not p.get("confirmed"):
            return {"phase": "pending-confirmation", "operationId": "op-ambig-1"}
        if m == "org.delete" and p.get("confirmed") is True:
            if confirm_mode == "incomplete_ok":
                return {"ok": True}
            if confirm_mode == "incomplete_phase_only":
                return {"phase": "complete", "operationId": "op-ambig-1"}
            raise RequestPortError("ORGFS_ERROR", "local tombstone flush failed secret-ambig-99")
        return {"ok": True}

    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(main_globals, "_run_s2", lambda *_a, **_k: (runner["SegmentVerdict"]("S2", "PASS"), {"verdict": "PASS"}))
    for key, seg in (("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"), ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"), ("_run_s10", "S10")):
        monkeypatch.setitem(main_globals, key, lambda *_a, _s=seg, **_k: (later_called.append(_s) or runner["SegmentVerdict"](_s, "PASS"), {"verdict": "PASS"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: labrelay_stopped.__setitem__(0, True))
    monkeypatch.setitem(core_globals, "IsolatedDaemon", _FakeS1)
    monkeypatch.setitem(core_globals, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-am-{acc.index}")
    monkeypatch.setitem(core_globals, "registry_get_default", lambda *_a, **_k: (default_reads.__setitem__(0, default_reads[0] + 1) or 404, None))
    seq = [0]
    monkeypatch.setitem(core_globals, "staging_login_account", lambda d, _p, _b, acc, **_k: SimpleNamespace(account_index=acc.index, owner=f"owner-{acc.index}", user_id=f"ou_{acc.index}", device_id=f"d.am{seq.__setitem__(0, seq[0]+1) or seq[0]:030x}", device=None))
    monkeypatch.setitem(core_globals, "configure_and_start_daemon", lambda *_a, **_k: None)
    monkeypatch.setitem(core_globals, "capture_home_baseline", lambda *_a, **_k: SimpleNamespace(tailnet_ids=frozenset(), org_space_ids=frozenset()))
    monkeypatch.setitem(core_globals, "assert_target_group_absent", lambda *_a, **_k: {"targetRosterPresent": False})
    monkeypatch.setitem(core_globals, "probe_neighbors_unreachable", lambda *_a, **_k: {"reachable": False})
    monkeypatch.setitem(core_globals, "create_accepting_root_org", lambda *_a, **_k: (uid4, "mobe-org:v2:stub"))
    monkeypatch.setitem(core_globals, "assert_v2_address_matches", lambda *_a, **_k: None)
    monkeypatch.setitem(core_globals, "read_org_seat_snapshot", lambda *_a, **_k: SimpleNamespace(role="owner", added_at="t", seat_count=1, active_device_count=1))
    monkeypatch.setitem(core_globals, "join_via_org_request", lambda *_a, **_k: (False, None, "MEMBER_CONFLICT"))
    monkeypatch.setitem(probes_globals, "daemon_request", _ambig_rpc)

    assert runner["main"]([]) == 1
    assert later_called == [] and default_reads[0] == 2 and labrelay_stopped[0] is True
    assert set(stopped_daemons) >= {"s1-a1", "s1-a2", "s1-b1", "s1-b2"}
    out = capsys.readouterr().out
    by_seg = {line.split()[1]: line for line in out.splitlines() if line.startswith("RESULT ")}
    assert by_seg["S1"].startswith("RESULT S1 FAIL ")
    for rem in ("S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"):
        assert by_seg[rem].startswith(f"RESULT {rem} BLOCKED ") and "TEARDOWN_OUTCOME_UNKNOWN" in by_seg[rem] and "stopped-after=S1" in by_seg[rem] and "REGISTRY_UNAVAILABLE" not in by_seg[rem]
    ev_text = next(artifacts.glob("e2e-034-evidence-*.json")).read_text(encoding="utf-8")
    ev = json.loads(ev_text)
    assert ev.get("stopReason") == "teardown_outcome_unknown" and ev["S1"].get("cleanupIncomplete") is True
    for bad in ("secret-ambig-99", "5xx", "tok-am-0", "tok-am-1"):
        assert bad not in out.lower() and bad not in ev_text.lower()
    if confirm_mode != "exception":
        return

    fake_a = _FakeS1(Path(sys.executable), tmp_path / "ctrl", "ctrl")
    bad_shapes = (
        {"ok": True}, {"ok": False}, {"phase": "complete"}, {"confirmed": True, "operationId": "op-1"},
        {"phase": "complete", "confirmed": False, "operationId": "op-1"},
        {"phase": "complete", "confirmed": True, "ok": False, "operationId": "op-1"},
        {"phase": "complete", "confirmed": True},
        {"phase": "complete", "confirmed": True, "operationId": "op-wrong"},
        {"phase": "tailnet-pending", "confirmed": True, "operationId": "op-1"}, {},
    )
    for bad_res in bad_shapes:
        def _bad_rpc(_d: Any, m: str, p: dict[str, Any], _r: dict[str, Any] = bad_res, **_k: Any) -> dict[str, Any]:
            return {"phase": "pending-confirmation", "operationId": "op-1"} if m == "org.delete" and not p.get("confirmed") else (_r if m == "org.delete" else {"ok": True})
        for fn in (lambda r: probes_globals["cleanup_org_on_authority"](fake_a, "g-x", request_fn=r), lambda r: reg_globals["confirmed_delete_on_authority"](fake_a, "g-x", step="td", item="del", request_fn=r)):
            with pytest.raises(runner["ScenarioFailure"]) as bad_err:
                fn(_bad_rpc)
            assert bad_err.value.code == "TEARDOWN_OUTCOME_UNKNOWN" and getattr(bad_err.value, "stop_run", False) is True
    with pytest.raises(runner["ScenarioFailure"]) as prev_err:
        probes_globals["cleanup_org_on_authority"](fake_a, "g-x", request_fn=lambda _d, m, p, **_k: (_ for _ in ()).throw(RequestPortError("ORG_NOT_FOUND", "gone")) if m == "org.delete" else {"ok": True})
    assert prev_err.value.code != "TEARDOWN_OUTCOME_UNKNOWN" and getattr(prev_err.value, "stop_run", False) is False
    probes_globals["cleanup_org_on_authority"](fake_a, "g-x", best_effort=True, request_fn=lambda _d, m, p, **_k: (_ for _ in ()).throw(RequestPortError("ORG_NOT_FOUND", "gone")) if m == "org.delete" else {"ok": True})
    def _good_rpc(_d: Any, m: str, p: dict[str, Any], **_k: Any) -> dict[str, Any]:
        return {"phase": "pending-confirmation", "operationId": "op-ok"} if m == "org.delete" and not p.get("confirmed") else ({"phase": "complete", "confirmed": True, "operationId": "op-ok"} if m == "org.delete" else {"ok": True})
    probes_globals["cleanup_org_on_authority"](fake_a, "g-ok", request_fn=_good_rpc)
    reg_globals["confirmed_delete_on_authority"](fake_a, "g-ok", step="td", item="del", request_fn=_good_rpc)

    for exc_to_raise in (TypeError("post-dispatch secret-create-leak"), AssertionError("exited 2 stdout='secret-create-leak'")):
        dispatches = [0]
        class _SingleCreate:
            def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
                _ = (args, exits)
                dispatches[0] += 1
                raise exc_to_raise
        with pytest.raises(runner["ScenarioFailure"]) as cr_err:
            probes_globals["create_accepting_root_org"](_SingleCreate(), "g-once", protected=set(), step="s1")
        assert dispatches[0] == 1 and cr_err.value.code == "REGISTRY_OUTCOME_UNKNOWN" and getattr(cr_err.value, "stop_run", False) is True
        assert "secret-create-leak" not in str(cr_err.value) and "secret-create-leak" not in cr_err.value.detail
