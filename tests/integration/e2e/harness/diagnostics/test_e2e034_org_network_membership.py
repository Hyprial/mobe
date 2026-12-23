"""Offline logic tests for E2E-034 staging org-network membership runner.

Decision record (E2E-034 org network membership staging acceptance, 2026-12-11):
- Covers docs/design/org-network-staging-handoff-2026-12-11.md
  ("执行位置与证据", "账号形态与已知限制", "N1", "N2"): startup precondition
  checks (binaries, accounts JSON shape, at least three accounts, issuer
  exclusion, verified-email refusal), verdict mapping (N1a MEMBER_CONFLICT ->
  FAIL(KP-365), non-KP-365 failure -> FAIL, unmet prerequisite -> BLOCKED,
  mandatory offline leg), sidecar/OrgFS observation helpers and positive
  controls, unreachability hold and consecutive-clean rules, deadline handling,
  and strict redaction across stdout, stderr and evidence files.
- Never contacts any network service or reads real staging credentials.
"""

from __future__ import annotations

import ast
import json
import re
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import _stub_default_lifecycle

ROOT = Path(__file__).resolve().parents[5]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
STAGING = "https://auth-staging.example.test"
PROD = "https://auth-prod.example.test"

SENTINEL_ACCOUNTS = [
    {
        "username": "sentinel-user-zero",
        "email": "tester-1@redaction-sentinel.invalid",
        "password": "sentinel-pass-zero-999",
    },
    {
        "username": "sentinel-user-one",
        "email": "tester-2@redaction-sentinel.invalid",
        "password": "sentinel-pass-one-888",
    },
    {
        "username": "sentinel-user-two",
        "email": "tester-3@redaction-sentinel.invalid",
        "password": "sentinel-pass-two-777",
    },
]
SENTINEL_SECRETS = (
    "sentinel-user-zero",
    "sentinel-user-one",
    "sentinel-user-two",
    "tester-1",
    "tester-2",
    "tester-3",
    "redaction-sentinel.invalid",
    "sentinel-pass-zero-999",
    "sentinel-pass-one-888",
    "sentinel-pass-two-777",
    "SENTINEL-OTP-424242",
    "mobe://join#v3.sentinel-invite-secret",
    "v4.sentinel-v4-secret",
    "sentinel-bearer-token-xyz",
    "sentinel-private-key-pem",
    "tcSentinelPrivateAddress999",
)


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    module = runpy.run_path(str(RUNNER))
    _stub_default_lifecycle(module, monkeypatch)
    return module


def _valid_env(tmp_path: Path, accounts: list[dict[str, Any]] | None = None) -> dict[str, str]:
    tailcat = tmp_path / "mobe-tailcat"
    labrelay = tmp_path / "mobe-tailcat-labrelay"
    tailcat.write_text("#!/bin/sh\n", encoding="utf-8")
    labrelay.write_text("#!/bin/sh\n", encoding="utf-8")
    tailcat.chmod(0o700)
    labrelay.chmod(0o700)
    payload = {
        "origin": STAGING,
        "accounts": SENTINEL_ACCOUNTS if accounts is None else accounts,
    }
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


def test_missing_binaries_block_all_three_segments_and_name_item(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    env.pop("MOBE_TAILCAT_BINARY")
    _apply_env(monkeypatch, env, tmp_path)
    rc = runner["main"]([])
    assert rc == 3
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 10
    for seg, line in zip(("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"), lines, strict=True):
        assert line.startswith(f"RESULT {seg} BLOCKED ")
        assert "MOBE_TAILCAT_BINARY" in line

    env2 = _valid_env(tmp_path)
    env2.pop("MOBE_TAILCAT_LABRELAY")
    _apply_env(monkeypatch, env2, tmp_path)
    rc2 = runner["main"]([])
    assert rc2 == 3
    lines2 = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT ")]
    assert len(lines2) == 10
    assert all("MOBE_TAILCAT_LABRELAY" in line for line in lines2)


def test_fewer_than_three_accounts_blocks_all_three_segments_without_leaking_content(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path, accounts=SENTINEL_ACCOUNTS[:2])
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    rc = runner["main"]([])
    assert rc == 3
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 10
    for seg, line in zip(("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"), lines, strict=True):
        assert line.startswith(f"RESULT {seg} BLOCKED ")
        assert "3" in line and "account" in line.lower()
    combined = captured.out + captured.err
    for secret in SENTINEL_SECRETS:
        assert secret not in combined
    assert not any(
        secret in path.read_text(encoding="utf-8")
        for path in artifacts.glob("*.json")
        for secret in SENTINEL_SECRETS
    )


@pytest.mark.parametrize(
    ("mutator", "expected_fragment"),
    [
        (lambda env: env.update(MOBE_STAGING_ISSUER=PROD), "issuer"),
        (lambda env: env.update(MOBE_STAGING_ISSUER="http://auth-staging.example.test"), "issuer"),
        (
            lambda env: env.update(
                MOBE_STAGING_ACCOUNTS_JSON=json.dumps({"origin": PROD, "accounts": SENTINEL_ACCOUNTS})
            ),
            "origin",
        ),
        (
            lambda env: env.update(
                MOBE_STAGING_ACCOUNTS_JSON=json.dumps({
                    "origin": STAGING,
                    "accounts": [
                        SENTINEL_ACCOUNTS[0],
                        {"email": "bad-name@redaction-sentinel.invalid", "password": "pw"},
                        SENTINEL_ACCOUNTS[2],
                    ],
                })
            ),
            "accounts[1]",
        ),
        (lambda env: env.update(MOBE_STAGING_ACCOUNTS_JSON="{broken-json"), "MOBE_STAGING_ACCOUNTS_JSON"),
    ],
)
def test_issuer_and_account_shape_mismatches_block_all_segments_redacted(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mutator: Any,
    expected_fragment: str,
) -> None:
    env = _valid_env(tmp_path)
    mutator(env)
    _apply_env(monkeypatch, env, tmp_path)
    rc = runner["main"]([])
    assert rc == 3
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(lines) == 10
    for seg, line in zip(("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"), lines, strict=True):
        assert line.startswith(f"RESULT {seg} BLOCKED ")
        assert expected_fragment in line
    for secret in (*SENTINEL_SECRETS, "bad-name"):
        assert secret not in captured.out
        assert secret not in captured.err


def test_unverified_account_email_during_approval_is_blocked_never_fail(
    runner: dict[str, Any],
) -> None:
    approve = runner["approve_device_code"]
    PrerequisiteUnavailable = runner["PrerequisiteUnavailable"]

    def fake_sign_in_unverified(url: str, *, method: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any], list[str]]:
        if url.endswith("/api/auth/sign-in/email"):
            return 403, {"code": "EMAIL_NOT_VERIFIED"}, []
        raise AssertionError(f"unexpected url {url}")

    with pytest.raises(PrerequisiteUnavailable) as exc_info:
        approve(
            STAGING,
            SENTINEL_ACCOUNTS[1],
            "SENTINEL-OTP-424242",
            account_index=1,
            http_request=fake_sign_in_unverified,
        )
    message = str(exc_info.value)
    assert "accounts[1]" in message and "email not verified" in message
    for secret in SENTINEL_SECRETS:
        assert secret not in message

    def fake_session_unverified(url: str, *, method: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any], list[str]]:
        if url.endswith("/api/auth/sign-in/email"):
            return 200, {}, ["session=sentinel-cookie; Path=/; HttpOnly"]
        if url.endswith("/api/auth/get-session"):
            return 200, {"user": {"email": SENTINEL_ACCOUNTS[2]["email"], "emailVerified": False}}, []
        raise AssertionError(f"unexpected url {url}")

    with pytest.raises(PrerequisiteUnavailable) as exc_info2:
        approve(
            STAGING,
            SENTINEL_ACCOUNTS[2],
            "SENTINEL-OTP-424242",
            account_index=2,
            http_request=fake_session_unverified,
        )
    message2 = str(exc_info2.value)
    assert "accounts[2]" in message2 and "email not verified" in message2
    for secret in SENTINEL_SECRETS:
        assert secret not in message2


def test_imap_env_var_is_never_referenced_by_runner(runner: dict[str, Any], tmp_path: Path) -> None:
    checked = [RUNNER, *sorted((ROOT / "contract/e2e").glob("_org_network_membership_*.py"))]
    for path in checked:
        assert "MOBE_STAGING_IMAP_JSON" not in path.read_text(encoding="utf-8"), path.name
    env = _valid_env(tmp_path)
    env["MOBE_STAGING_IMAP_JSON"] = "{not-even-valid"
    config = runner["validate_preconditions"](env)
    assert len(config.accounts) == 3


def test_verdict_mapping_kp365_fail_and_unmet_prerequisite_blocked(runner: dict[str, Any]) -> None:
    classify_s1 = runner["classify_s1_join_error"]
    SegmentVerdict = runner["SegmentVerdict"]
    compute_exit_code = runner["compute_exit_code"]
    format_result_line = runner["format_result_line"]

    kp365 = classify_s1("MEMBER_CONFLICT")
    assert kp365.segment == "S1"
    assert kp365.status == "FAIL"
    assert kp365.step == "join"
    assert kp365.code == "MEMBER_CONFLICT"
    kp365_line = format_result_line(kp365)
    assert kp365_line.startswith("RESULT S1 FAIL ")
    assert "MEMBER_CONFLICT" in kp365_line
    assert "FAIL(KP-365)" not in kp365_line
    assert "exit-code=unaffected" not in kp365_line
    assert "revisit=P6" not in kp365_line

    other = classify_s1("ORG_REQUESTS_CLOSED")
    assert other.status == "FAIL"
    assert other.step == "join"
    assert other.code == "ORG_REQUESTS_CLOSED"
    other_line = format_result_line(other)
    assert other_line.startswith("RESULT S1 FAIL ")
    assert "FAIL(KP-365)" not in other_line

    s6_fail = SegmentVerdict("S6", "FAIL", step="step3-probe", item="probe-a-to-b", code="PROBE_TIMEOUT")
    s2_blocked = runner["blocked_for_prerequisite"]("S2", "default-org")
    assert s2_blocked.status == "BLOCKED"
    assert format_result_line(s2_blocked).startswith("RESULT S2 BLOCKED ")
    assert "default-org" in format_result_line(s2_blocked)

    all_pass = [SegmentVerdict(seg, "PASS") for seg in runner["SEGMENT_NAMES"]]
    assert compute_exit_code(all_pass) == 0
    assert compute_exit_code([kp365, *all_pass[1:]]) == 1
    assert compute_exit_code([kp365, s6_fail, s2_blocked]) == 1
    assert compute_exit_code([all_pass[0], s2_blocked, *all_pass[2:]]) == 3


def test_evidence_and_output_redact_all_account_and_secret_sentinels(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    v2_sentinel = "mobe-org:v2:eyJ0ZXN0Ijoic2VudGluZWwifQ"

    def fake_execute(config: Any) -> tuple[list[Any], dict[str, Any], set[str]]:
        SegmentVerdict = runner["SegmentVerdict"]
        runtime_protected = {
            "SENTINEL-OTP-424242",
            "sentinel-bearer-token-xyz",
            "sentinel-private-key-pem",
            v2_sentinel,
        }
        verdicts = [
            SegmentVerdict(
                "S1",
                "PASS",
                detail=(
                    f"accounts[0] {SENTINEL_ACCOUNTS[0]['email']} "
                    f"{SENTINEL_ACCOUNTS[0]['password']} SENTINEL-OTP-424242"
                ),
            ),
            SegmentVerdict("S2", "PASS", detail="defaultCount=1"),
            SegmentVerdict("S3", "PASS", detail=v2_sentinel),
            SegmentVerdict("S4", "PASS", detail="mobe://join#v3.sentinel-invite-secret sentinel-bearer-token-xyz"),
            SegmentVerdict("S5", "PASS", detail="s5a-and-s5b=ok"),
            SegmentVerdict("S6", "PASS", detail="sentinel-private-key-pem tcSentinelPrivateAddress999"),
            SegmentVerdict("S7", "PASS", detail="accounts=3 devices=5"),
            SegmentVerdict("S8", "PASS", detail="mode=build durable=ok"),
            SegmentVerdict("S9", "PASS", detail="mode=live-source durable=ok"),
            SegmentVerdict("S10", "PASS", detail="fixture=ok"),
        ]
        raw_evidence = {
            "scenario": "E2E-034",
            "S1": {
                "uidEqual": True,
                "deviceIdDiffers": True,
                "leakedAccount": SENTINEL_ACCOUNTS[0]["email"],
                "leakedUser": SENTINEL_ACCOUNTS[1]["username"],
                "leakedPass": SENTINEL_ACCOUNTS[2]["password"],
                "leakedCode": "SENTINEL-OTP-424242",
                "leakedInvite": "mobe://join#v3.sentinel-invite-secret v4.sentinel-v4-secret",
                "leakedV2": v2_sentinel,
                "leakedToken": "sentinel-bearer-token-xyz",
                "leakedKey": "sentinel-private-key-pem",
                "leakedAddr": "tcSentinelPrivateAddress999",
            },
        }
        return verdicts, raw_evidence, runtime_protected

    main_globals = runner["main"].__globals__
    monkeypatch.setitem(main_globals, "_execute_staging", fake_execute)

    rc = runner["main"]([])
    assert rc == 0
    captured = capsys.readouterr()
    result_lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(result_lines) == 10
    for seg, line in zip(("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"), result_lines, strict=True):
        assert line.startswith(f"RESULT {seg} PASS ")
        assert "exit-code=unaffected" not in line and "revisit=P6" not in line

    evidence_files = list(artifacts.glob("e2e-034-evidence-*.json"))
    assert len(evidence_files) == 1
    evidence_text = evidence_files[0].read_text(encoding="utf-8")
    evidence_obj = json.loads(evidence_text)
    assert evidence_obj["S1"]["uidEqual"] is True
    assert evidence_obj["S1"]["deviceIdDiffers"] is True

    for secret in (*SENTINEL_SECRETS, v2_sentinel):
        assert secret not in captured.out, f"stdout leaked {secret}"
        assert secret not in captured.err, f"stderr leaked {secret}"
        assert secret not in evidence_text, f"evidence leaked {secret}"


def test_observation_seam_ignores_hold_mode_zenoh_connect_and_checks_store(
    runner: dict[str, Any], tmp_path: Path,
) -> None:
    inspect_local = runner["inspect_local_membership_state"]
    home = tmp_path / "home"
    (home / "tailnet").mkdir(parents=True)
    ps_no_peers = {
        "zenoh": {"connect": [f"unixsock-stream/{tmp_path}/slot-{i:02d}" for i in range(32)]},
        "forwarding": {
            "readiness": {"sidecar": True, "control": True, "member": False},
            "slots": {"poolSize": 32, "free": 32, "assigned": []},
            "peers": [],
        },
    }
    empty_state = inspect_local(home, ps_no_peers, space_id="sp-root", registered_peer_device_id="dev-a")
    assert empty_state == {
        "tailnetCount": 0,
        "rosterPresent": False,
        "memberReady": False,
        "assignedSlotCount": 0,
        "candidateCount": 0,
        "registeredPeerAdmitted": False,
    }

    membership_doc = {
        "schemaVersion": 1,
        "tailnets": {
            "sp-root": {
                "tailnetId": "sp-root",
                "closed": False,
                "members": {
                    "dev-a": {
                        "deviceId": "dev-a",
                        "state": "active",
                        "clientPublicByServer": {"nodekey:srv-b": "nodekey:derived-a"},
                    },
                    "dev-b": {
                        "deviceId": "dev-b",
                        "state": "tombstone",
                        "clientPublicByServer": {},
                    },
                },
            }
        },
    }
    (home / "tailnet" / "membership.json").write_text(json.dumps(membership_doc), encoding="utf-8")
    ps_ready = {
        "zenoh": {"connect": [f"unixsock-stream/{tmp_path}/slot-{i:02d}" for i in range(32)]},
        "forwarding": {
            "readiness": {"sidecar": True, "control": True, "member": True},
            "slots": {"poolSize": 32, "free": 31, "assigned": [{"slot": 0, "peer": "dev-a"}]},
            "peers": [{"peer": "dev-a", "dialed": True}],
        },
    }
    admitted = inspect_local(home, ps_ready, space_id="sp-root", registered_peer_device_id="dev-a")
    assert admitted["rosterPresent"] is True
    assert admitted["memberReady"] is True
    assert admitted["assignedSlotCount"] == 1
    assert admitted["candidateCount"] == 1
    assert admitted["registeredPeerAdmitted"] is True

    member_state = runner["read_authority_member_state"](home, "sp-root", "dev-b")
    assert member_state == "revoked"
    active_state = runner["read_authority_member_state"](home, "sp-root", "dev-a")
    assert active_state == "active"


def test_leave_receipt_tailnet_unchanged_true_fails_naming_step_and_item(
    runner: dict[str, Any], tmp_path: Path,
) -> None:
    ScenarioFailure = runner["ScenarioFailure"]
    leave_fn = runner["_leave_preview_and_confirm"]
    fake_daemon = runner["IsolatedDaemon"](Path(sys.executable), tmp_path / "b", "b")

    def fake_request(_daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        assert_valid_daemon_request_params(method, params)
        assert method == "org.leave"
        if params.get("confirmed") is True:
            return {"phase": "complete", "tailnetUnchanged": True, "operationId": "op-123"}
        return {"phase": "pending-confirmation", "tailnetUnchanged": False, "operationId": "op-123", "deviceIds": ["dev-b"]}

    with pytest.raises(ScenarioFailure) as exc_info:
        leave_fn(fake_daemon, "group-demo", step="step4-online-leave-b", request_fn=fake_request)
    assert exc_info.value.step == "step4-online-leave-b"
    assert exc_info.value.item == "tailnetUnchanged"
    assert exc_info.value.code == "TAILNET_UNCHANGED_TRUE"


def _patch_s1_failure_harness(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    daemon_cls: type[Any],
) -> None:
    login_calls = [0]

    def _fake_login(_d: Any, _p: Any, _b: str, acc: Any, **_kw: Any) -> Any:
        login_calls[0] += 1
        return SimpleNamespace(
            account_index=acc.index,
            owner=f"owner-{acc.index}",
            user_id=f"ou_{acc.index}",
            device_id=f"dev-{login_calls[0]}",
            device=None,
        )

    main_globals = runner["main"].__globals__
    s1_globals = main_globals["run_s1"].__globals__
    SegmentVerdict = runner["SegmentVerdict"]
    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(s1_globals, "IsolatedDaemon", daemon_cls)
    monkeypatch.setitem(s1_globals, "mint_mobe_access_token", lambda *_a, **_kw: "tok-s1-fail")
    monkeypatch.setitem(s1_globals, "registry_get_default", lambda *_a, **_kw: (404, None))
    monkeypatch.setitem(s1_globals, "staging_login_account", _fake_login)
    monkeypatch.setitem(s1_globals, "configure_and_start_daemon", lambda *_a, **_kw: None)
    monkeypatch.setitem(
        s1_globals,
        "capture_home_baseline",
        lambda *_a, **_kw: SimpleNamespace(tailnet_ids=frozenset(), org_space_ids=frozenset()),
    )
    monkeypatch.setitem(s1_globals, "assert_target_group_absent", lambda *_a, **_kw: {"targetRosterPresent": False})
    monkeypatch.setitem(s1_globals, "probe_neighbors_unreachable", lambda *_a, **_kw: {"reachable": False})
    for seg_fn, seg_name in (
        ("_run_s2", "S2"), ("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"),
        ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"), ("_run_s10", "S10"),
    ):
        monkeypatch.setitem(
            main_globals,
            seg_fn,
            lambda *_a, _name=seg_name, **_kw: (SegmentVerdict(_name, "PASS"), {"verdict": "PASS"}),
        )
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)


def test_uncaught_command_assertion_error_with_secrets_never_leaks_and_emits_three_results(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    secret_msg = (
        f"mobe org create exited 1; "
        f"stdout='{SENTINEL_ACCOUNTS[0]['email']} {SENTINEL_ACCOUNTS[0]['password']}' "
        f"stderr='{SENTINEL_ACCOUNTS[0]['username']}'"
    )

    class _ExplodingDaemon:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.root = tmp_path / "exploding"
            self.root.mkdir(parents=True, exist_ok=True)
            self.env: dict[str, str] = {}
            self.node_id = "dev-x"

        def command(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise AssertionError(secret_msg)

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

    _patch_s1_failure_harness(runner, monkeypatch, _ExplodingDaemon)

    rc = runner["main"]([])
    assert rc == 1
    captured = capsys.readouterr()
    result_lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(result_lines) == 10
    assert result_lines[0].startswith("RESULT S1 FAIL ")
    assert "UNEXPECTED_AssertionError" in result_lines[0]
    assert re.search(
        r"where=_org_network_membership_probes\.create_accepting_root_org:[0-9]+ "
        r"at=_org_network_membership_segments_core\.run_s1:[0-9]+$",
        result_lines[0],
    )
    assert str(tmp_path) not in result_lines[0]
    assert "Traceback" not in captured.out and "Traceback" not in captured.err

    evidence_files = list(artifacts.glob("e2e-034-evidence-*.json"))
    assert len(evidence_files) == 1
    evidence_text = evidence_files[0].read_text(encoding="utf-8")
    evidence_obj = json.loads(evidence_text)
    assert result_lines[0].endswith(evidence_obj["S1"]["detail"])
    assert "Traceback" not in evidence_text
    for secret in SENTINEL_SECRETS:
        assert secret not in captured.out
        assert secret not in captured.err
        assert secret not in evidence_text


def test_uncaught_request_port_error_in_segment_uses_public_code_and_hides_message(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    from mobe.kernel import RequestPortError

    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)
    secret_detail = f"leaked {SENTINEL_ACCOUNTS[2]['email']} {SENTINEL_ACCOUNTS[2]['password']}"

    class _PortErrDaemon:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.root = tmp_path / "port-err"
            self.root.mkdir(parents=True, exist_ok=True)
            self.env: dict[str, str] = {}
            self.node_id = "dev-x"

        def command(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RequestPortError("CUSTOM_DAEMON_CODE", secret_detail)

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

    _patch_s1_failure_harness(runner, monkeypatch, _PortErrDaemon)

    rc = runner["main"]([])
    assert rc == 1
    captured = capsys.readouterr()
    result_lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(result_lines) == 10
    assert result_lines[0].startswith("RESULT S1 FAIL ") and "CUSTOM_DAEMON_CODE" in result_lines[0]
    assert "UNEXPECTED_" not in result_lines[0]
    evidence_text = next(artifacts.glob("e2e-034-evidence-*.json")).read_text(encoding="utf-8")
    for secret in SENTINEL_SECRETS:
        assert secret not in captured.out
        assert secret not in captured.err
        assert secret not in evidence_text


def test_main_last_resort_catch_emits_three_results_without_traceback_or_secrets(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)

    def exploding_execute(_config: Any) -> Any:
        raise RuntimeError(f"boom {SENTINEL_ACCOUNTS[1]['email']} {SENTINEL_ACCOUNTS[1]['password']}")

    monkeypatch.setitem(runner["main"].__globals__, "_execute_staging", exploding_execute)
    rc = runner["main"]([])
    assert rc == 1
    captured = capsys.readouterr()
    result_lines = [line for line in captured.out.splitlines() if line.startswith("RESULT ")]
    assert len(result_lines) == 10
    assert all("UNEXPECTED_RuntimeError" in line for line in result_lines)
    assert all(
        re.search(
            r"where=run-org-network-membership\.main\.<locals>\._run_bounded:[0-9]+ "
            r"at=run-org-network-membership\.main:[0-9]+$",
            line,
        )
        for line in result_lines
    )
    assert all(str(tmp_path) not in line for line in result_lines)
    assert "Traceback" not in captured.out and "Traceback" not in captured.err
    evidence_text = next(artifacts.glob("e2e-034-evidence-*.json")).read_text(encoding="utf-8")
    evidence_obj = json.loads(evidence_text)
    assert all(line.endswith(evidence_obj["detail"]) for line in result_lines)
    assert "Traceback" not in evidence_text
    for secret in SENTINEL_SECRETS:
        assert secret not in captured.out
        assert secret not in captured.err
        assert secret not in evidence_text


def test_overall_deadline_preserves_completed_segment_and_fails_unfinished_segments(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    stopped: list[str] = []
    main_globals = runner["main"].__globals__
    ScenarioTimeout = runner["ScenarioTimeout"]
    SegmentVerdict = runner["SegmentVerdict"]

    assert not issubclass(ScenarioTimeout, runner["ScenarioFailure"])

    class _CleanDaemon:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.root = tmp_path / "clean-daemon"
            self.root.mkdir(parents=True, exist_ok=True)
            self.env: dict[str, str] = {}
            self.node_id = "dev-x"

        def stop(self) -> None:
            stopped.append("daemon")

        def wait_stopped(self) -> None:
            return None

    def fake_s2(*_a: Any, **_kw: Any) -> tuple[Any, dict[str, Any]]:
        return SegmentVerdict("S2", "PASS"), {"verdict": "PASS"}

    def timeout_inside_s1(*_a: Any, **_kw: Any) -> Any:
        raise ScenarioTimeout("deadline fired during S1", step="deadline", item="overall", code="OVERALL_TIMEOUT")

    s1_globals = main_globals["run_s1"].__globals__
    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(s1_globals, "IsolatedDaemon", _CleanDaemon)
    monkeypatch.setitem(s1_globals, "mint_mobe_access_token", timeout_inside_s1)
    monkeypatch.setitem(main_globals, "_run_s2", fake_s2)
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: stopped.append("labrelay"))

    rc = runner["main"]([])
    assert rc == 1
    assert "labrelay" in stopped and "daemon" in stopped
    result_lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT ")]
    assert len(result_lines) == 10
    by_seg = {line.split()[1]: line for line in result_lines}
    assert by_seg["S2"].startswith("RESULT S2 PASS")
    for seg in ("S1", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"):
        assert by_seg[seg].startswith(f"RESULT {seg} FAIL ") and "OVERALL_TIMEOUT" in by_seg[seg]


def test_positive_controls_block_when_inspectors_cannot_read_joined_or_active_state(
    runner: dict[str, Any], tmp_path: Path,
) -> None:
    PrerequisiteUnavailable = runner["PrerequisiteUnavailable"]
    assert_joined = runner["assert_joined_membership_control"]
    assert_active = runner["assert_authority_member_active_control"]

    home = tmp_path / "home"
    (home / "tailnet").mkdir(parents=True)
    ps_empty = {
        "forwarding": {
            "readiness": {"sidecar": True, "control": True, "member": False},
            "slots": {"poolSize": 32, "free": 32, "assigned": []},
            "peers": [],
        }
    }
    with pytest.raises(PrerequisiteUnavailable) as exc_local:
        assert_joined(home, ps_empty, space_id="sp-1", registered_peer_device_id="dev-a")
    assert getattr(exc_local.value, "item", "") == "probe-control.tailnetCount"

    with pytest.raises(PrerequisiteUnavailable) as exc_auth:
        assert_active(home, "sp-1", "dev-c")
    assert getattr(exc_auth.value, "item", "") == "probe-control.authority-member-state"

    doc = {
        "schemaVersion": 1,
        "tailnets": {
            "sp-1": {
                "tailnetId": "sp-1",
                "closed": False,
                "members": {
                    "dev-a": {"deviceId": "dev-a", "state": "active", "clientPublicByServer": {}},
                    "dev-c": {"deviceId": "dev-c", "state": "active", "clientPublicByServer": {}},
                },
            }
        },
    }
    (home / "tailnet" / "membership.json").write_text(json.dumps(doc), encoding="utf-8")
    ps_ready = {
        "forwarding": {
            "readiness": {"sidecar": True, "control": True, "member": True},
            "slots": {"poolSize": 32, "free": 31, "assigned": [{"slot": 0, "peer": "dev-a"}]},
            "peers": [{"peer": "dev-a", "dialed": True}],
        }
    }
    state = assert_joined(home, ps_ready, space_id="sp-1", registered_peer_device_id="dev-a")
    assert state["rosterPresent"] is True and state["registeredPeerAdmitted"] is True
    assert assert_active(home, "sp-1", "dev-c") == "active"


def test_leave_record_probe_treats_only_unknown_doc_as_absent_and_checks_online_member(
    runner: dict[str, Any], tmp_path: Path,
) -> None:
    from mobe.kernel import RequestPortError

    leave_present = runner["leave_record_present"]
    wait_present = runner["wait_leave_record_present"]
    ScenarioFailure = runner["ScenarioFailure"]
    fake_daemon = runner["IsolatedDaemon"](Path(sys.executable), tmp_path / "b", "b")

    def _present_request(_daemon: Any, method: str, params: dict[str, Any], **_k: Any) -> dict[str, Any]:
        assert_valid_daemon_request_params(method, params)
        return {"text": "{}"}

    assert leave_present(fake_daemon, "sp-1", "owner-c", request_fn=_present_request) is True

    def raise_unknown_doc(_daemon: Any, method: str, params: dict[str, Any], **_k: Any) -> Any:
        assert_valid_daemon_request_params(method, params)
        raise RequestPortError("unknown-doc", "missing")

    assert leave_present(fake_daemon, "sp-1", "owner-c", request_fn=raise_unknown_doc) is False

    for non_absent_code in ("unavailable", "unknown-space", "INVALID_ARGUMENT", "not-a-member"):
        def raise_other(_daemon: Any, method: str, params: dict[str, Any], _code: str = non_absent_code, **_k: Any) -> Any:
            assert_valid_daemon_request_params(method, params)
            raise RequestPortError(_code, "error")

        with pytest.raises(RequestPortError):
            leave_present(fake_daemon, "sp-1", "owner-c", request_fn=raise_other)

    with pytest.raises(ScenarioFailure) as exc_not_pub:
        wait_present(
            fake_daemon,
            "sp-1",
            "owner-c",
            timeout=0.05,
            step="step1-offline-leave-c",
            item="leave-record-on-online-member",
            request_fn=raise_unknown_doc,
        )
    assert exc_not_pub.value.step == "step1-offline-leave-c"
    assert exc_not_pub.value.item == "leave-record-on-online-member"
    assert exc_not_pub.value.code == "LEAVE_RECORD_NOT_PUBLISHED"

    auth_home = fake_daemon.root / "home"
    (auth_home / "tailnet").mkdir(parents=True, exist_ok=True)
    (auth_home / "tailnet" / "membership.json").write_text(
        json.dumps({"schemaVersion": 1, "tailnets": {"sp-1": {"members": {"dev-c": {"state": "tombstone"}}}}}),
        encoding="utf-8",
    )
    wait_sweep = runner["wait_authority_revoked_and_leave_deleted"]
    calls = [0]

    def busy_then_unknown(_daemon: Any, method: str, params: dict[str, Any], **_k: Any) -> Any:
        assert_valid_daemon_request_params(method, params)
        calls[0] += 1
        if calls[0] == 1:
            raise RequestPortError("unavailable", "busy")
        raise RequestPortError("unknown-doc", "deleted")

    sweep_res = wait_sweep(
        fake_daemon, "sp-1", "dev-c", "owner-c", step="step3-sweep-c", item="authority-revoke-c",
        request_fn=busy_then_unknown,
    )
    assert calls[0] >= 2 and sweep_res["memberState"] == "revoked" and sweep_res["leaveRecordPresent"] is False


def test_unreachability_probes_enforce_hold_period_and_three_consecutive_clean_answers(
    runner: dict[str, Any], tmp_path: Path,
) -> None:
    from mobe.kernel import RequestPortError

    probe_unreach = runner["probe_neighbors_unreachable"]
    ProbeCounter = runner["ProbeCounter"]
    ScenarioFailure = runner["ScenarioFailure"]

    sender = runner["IsolatedDaemon"](Path(sys.executable), tmp_path / "a", "dev-a")
    receiver = runner["IsolatedDaemon"](Path(sys.executable), tmp_path / "b", "dev-b")
    clean = {"receivedCount": 0, "candidates": []}
    dirty_count = {"receivedCount": 1, "candidates": []}

    def _matched(pub: str) -> dict[str, Any]:
        return {"receivedCount": 1, "candidates": [{"source": "dev-a", "publisher": pub}]}

    def _run_probe(responses: list[Any], *, settled: bool, window: float = 0.25) -> dict[str, Any]:
        idx = [0]
        last_pub = [""]

        def fake_seed(_d: Any, pub: str, _v: int) -> None:
            last_pub[0] = pub

        def fake_fetch(_d: Any, **_kw: Any) -> dict[str, Any]:
            item = responses[min(idx[0], len(responses) - 1)]
            idx[0] += 1
            if isinstance(item, Exception):
                raise item
            if item == "MATCH":
                return _matched(last_pub[0])
            return item

        return probe_unreach(
            sender,
            receiver,
            ProbeCounter(),
            window_seconds=window,
            hold_seconds=0.08,
            poll_interval=0.01,
            step="step5-cutoff",
            item="probe-a-to-b",
            require_settled_unreachable=settled,
            seed_fn=fake_seed,
            fetch_fn=fake_fetch,
        )

    res = _run_probe([RequestPortError("unavailable", "busy"), RequestPortError("unavailable", "busy"), clean, clean, clean], settled=True)
    assert res["reachable"] is False and res["consecutiveClean"] == 3

    with pytest.raises(ScenarioFailure) as exc_reset:
        _run_probe([clean, clean, "MATCH", clean, clean, "MATCH"], settled=True, window=0.06)
    assert exc_reset.value.code == "STILL_REACHABLE"

    with pytest.raises(ScenarioFailure) as exc_dirty:
        _run_probe([clean, clean, dirty_count, clean, clean, dirty_count], settled=True, window=0.06)
    assert exc_dirty.value.code == "STILL_REACHABLE"

    with pytest.raises(ScenarioFailure) as exc_err:
        _run_probe([RequestPortError("unavailable", "busy")], settled=True, window=0.05)
    assert exc_err.value.code == "PROBE_ERROR"

    with pytest.raises(ScenarioFailure) as exc_pre_err:
        _run_probe([RequestPortError("unavailable", "busy")], settled=False, window=0.05)
    assert exc_pre_err.value.code == "PROBE_ERROR"

    res_pre = _run_probe([clean, clean, clean, clean], settled=False, window=0.2)
    assert res_pre["reachable"] is False and res_pre["cleanAnswers"] >= 2

    with pytest.raises(ScenarioFailure) as exc_pre_match:
        _run_probe([clean, "MATCH"], settled=False, window=0.2)
    assert exc_pre_match.value.code == "UNEXPECTEDLY_REACHABLE"

    with pytest.raises(ScenarioFailure) as exc_pre_dirty:
        _run_probe([clean, dirty_count], settled=False, window=0.2)
    assert exc_pre_dirty.value.code == "UNEXPECTEDLY_REACHABLE"


def test_held_connection_accepts_only_closed_outcome(runner: dict[str, Any]) -> None:
    is_closed = runner["held_connection_closed_outcome"]
    assert is_closed("closed") is True
    for non_closed in ("echo", "wrong-echo", "echo-timeout", "echo-error"):
        assert is_closed(non_closed) is False


def test_no_external_doc_references_and_scenario_states_limits() -> None:
    forbidden_terms = ("add" + "endum", "slice " + "5", "s5-staging-" + "runner", "br" + "ief")
    checked_paths = (
        ROOT / ".github/workflows/staging-org-network-e2e.yml",
        ROOT / "contract/e2e/34-org-network-membership-staging.md",
        *sorted((ROOT / "contract/e2e").glob("_org_network_membership_*.py")),
        ROOT / "contract/e2e/run-org-network-membership.py",
        ROOT / "tests/tooling/ci/execution/staging/test_staging_org_network_workflow.py",
        ROOT / "tests/integration/e2e/harness/diagnostics/test_e2e034_org_network_membership.py",
    )
    for path in checked_paths:
        lower = path.read_text(encoding="utf-8").lower()
        for term in forbidden_terms:
            assert term not in lower, f"{path.name} contains {term!r}"

    doc_text = (ROOT / "contract/e2e/34-org-network-membership-staging.md").read_text(encoding="utf-8")
    assert "membership.json" in doc_text
    assert "not from a live admission attempt" in doc_text.lower() or "persisted" in doc_text.lower()
    assert "staging identity service" in doc_text.lower()


def test_no_failure_preservation_and_disposable_root_removed_on_timeout_and_error(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    tree = ast.parse(RUNNER.read_text(encoding="utf-8"), filename=str(RUNNER))
    forbidden_calls = {"scenario_tempdir", "preserve_failure_state"}
    called = {
        getattr(node.func, "id", getattr(node.func, "attr", None))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
    }
    assert not (called & forbidden_calls), f"unexpected preservation call(s): {called & forbidden_calls}"

    ScenarioTimeout = runner["ScenarioTimeout"]
    SegmentVerdict = runner["SegmentVerdict"]

    for mode in ("timeout", "unexpected_error"):
        case_dir = tmp_path / mode
        case_dir.mkdir()
        artifacts = _apply_env(monkeypatch, _valid_env(case_dir), case_dir)
        main_globals = runner["main"].__globals__
        seen_roots: list[Path] = []

        class _RootRecordingDaemon:
            def __init__(self, _exe: Any, root: Path, *_a: Any, **_kw: Any) -> None:
                self.root = root
                seen_roots.append(root.parent)
                (root / "home" / "secrets").mkdir(parents=True, exist_ok=True)
                (root / "home" / "secrets" / "login.json").write_text("secret-token", encoding="utf-8")
                (root / "state").mkdir(parents=True, exist_ok=True)
                (root / "state" / "daemon-launch.log").write_text("raw-log", encoding="utf-8")
                self.env: dict[str, str] = {}
                self.node_id = "dev-x"

            def stop(self) -> None:
                return None

            def wait_stopped(self) -> None:
                return None

        def _fake_s1(root: Path, *_a: Any, **_kw: Any) -> tuple[Any, dict[str, Any]]:
            if mode == "unexpected_error":
                _RootRecordingDaemon(None, root / "s1-a1")
                raise RuntimeError("boom-outside-segment")
            return SegmentVerdict("S1", "PASS"), {"verdict": "PASS"}

        def _timeout_mint(*_a: Any, **_kw: Any) -> Any:
            raise ScenarioTimeout("deadline", step="deadline", item="overall", code="OVERALL_TIMEOUT")

        s2_globals = main_globals["run_s2"].__globals__
        monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
        monkeypatch.setitem(s2_globals, "IsolatedDaemon", _RootRecordingDaemon)
        monkeypatch.setitem(main_globals, "_run_s1", _fake_s1)
        monkeypatch.setitem(s2_globals, "mint_mobe_access_token", _timeout_mint)
        monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
        monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)

        rc = runner["main"]([])
        assert rc == 1
        captured = capsys.readouterr()
        assert seen_roots, f"expected scenario root to be created in {mode}"
        scenario_root = seen_roots[0]
        assert not scenario_root.exists()
        combined = captured.out + captured.err
        assert str(scenario_root) not in combined
        assert "failure state" not in combined
        assert "daemon-launch.log" not in combined
        assert "login.json" not in combined
        entries = list(artifacts.iterdir())
        assert len(entries) == 1 and entries[0].is_file()
        assert entries[0].name.startswith("e2e-034-evidence-") and entries[0].suffix == ".json"
