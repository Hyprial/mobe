"""Offline logic tests for E2E-034 staging org-network membership runner.

Decision record (Slice 5 staging acceptance, 2026-12-11):
- Covers startup precondition checks (binaries, accounts JSON shape, at least
  three accounts, issuer exclusion, verified-email refusal), verdict mapping
  (N1a MEMBER_CONFLICT -> FAIL(KP-365), non-KP-365 failure -> FAIL, unmet
  prerequisite -> BLOCKED, mandatory offline leg), sidecar/OrgFS observation
  helpers (never judging peer absence by zenoh.connect length), and strict
  redaction across stdout, stderr and evidence files.
- Never contacts any network service or reads real staging credentials.
"""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from typing import Any

import pytest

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
    "sentinel-bearer-token-xyz",
    "sentinel-private-key-pem",
    "tcSentinelPrivateAddress999",
)


@pytest.fixture(scope="module")
def runner() -> dict[str, Any]:
    return runpy.run_path(str(RUNNER))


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
    assert len(lines) == 3
    for seg, line in zip(("N1a", "N1b", "N2"), lines, strict=True):
        assert line.startswith(f"RESULT {seg} BLOCKED ")
        assert "MOBE_TAILCAT_BINARY" in line

    env2 = _valid_env(tmp_path)
    env2.pop("MOBE_TAILCAT_LABRELAY")
    _apply_env(monkeypatch, env2, tmp_path)
    rc2 = runner["main"]([])
    assert rc2 == 3
    lines2 = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT ")]
    assert len(lines2) == 3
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
    assert len(lines) == 3
    for seg, line in zip(("N1a", "N1b", "N2"), lines, strict=True):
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
    assert len(lines) == 3
    for seg, line in zip(("N1a", "N1b", "N2"), lines, strict=True):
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
    runner_text = RUNNER.read_text(encoding="utf-8")
    helper_text = (ROOT / "contract/e2e/_org_network_membership_auth.py").read_text(encoding="utf-8")
    assert "MOBE_STAGING_IMAP_JSON" not in runner_text
    assert "MOBE_STAGING_IMAP_JSON" not in helper_text
    env = _valid_env(tmp_path)
    env["MOBE_STAGING_IMAP_JSON"] = "{not-even-valid"
    config = runner["validate_preconditions"](env)
    assert len(config.accounts) == 3


def test_verdict_mapping_kp365_fail_and_unmet_prerequisite_blocked(runner: dict[str, Any]) -> None:
    classify_n1a = runner["classify_n1a_join_error"]
    SegmentVerdict = runner["SegmentVerdict"]
    compute_exit_code = runner["compute_exit_code"]
    format_result_line = runner["format_result_line"]

    kp365 = classify_n1a("MEMBER_CONFLICT")
    assert kp365.status == "FAIL(KP-365)"
    assert kp365.step == "join"
    assert kp365.code == "MEMBER_CONFLICT"
    kp365_line = format_result_line(kp365)
    assert kp365_line.startswith("RESULT N1a FAIL(KP-365) ")
    assert "MEMBER_CONFLICT" in kp365_line and "KP-365" in kp365_line

    other = classify_n1a("ORG_REQUESTS_CLOSED")
    assert other.status == "FAIL"
    assert other.step == "join"
    assert other.code == "ORG_REQUESTS_CLOSED"
    other_line = format_result_line(other)
    assert other_line.startswith("RESULT N1a FAIL ")
    assert "FAIL(KP-365)" not in other_line

    n1b_fail = SegmentVerdict("N1b", "FAIL", step="step3-probe", item="probe-a-to-b", code="PROBE_TIMEOUT")
    n2_blocked = runner["blocked_for_prerequisite"]("N2", "N1b")
    assert n2_blocked.status == "BLOCKED"
    assert format_result_line(n2_blocked).startswith("RESULT N2 BLOCKED ")
    assert "N1b" in format_result_line(n2_blocked)

    n1a_pass = SegmentVerdict("N1a", "PASS")
    n1b_pass = SegmentVerdict("N1b", "PASS")
    n2_pass = SegmentVerdict("N2", "PASS")
    assert compute_exit_code([n1a_pass, n1b_pass, n2_pass]) == 0
    assert compute_exit_code([kp365, n1b_pass, n2_pass]) == 0
    assert compute_exit_code([kp365, n1b_fail, n2_blocked]) == 1
    assert compute_exit_code([kp365, n1b_pass, n2_blocked]) == 3


def test_evidence_and_output_redact_all_account_and_secret_sentinels(
    runner: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    env = _valid_env(tmp_path)
    artifacts = _apply_env(monkeypatch, env, tmp_path)

    def fake_execute(config: Any) -> tuple[list[Any], dict[str, Any], set[str]]:
        SegmentVerdict = runner["SegmentVerdict"]
        runtime_protected = {
            "SENTINEL-OTP-424242",
            "sentinel-bearer-token-xyz",
            "sentinel-private-key-pem",
        }
        verdicts = [
            SegmentVerdict(
                "N1a",
                "FAIL(KP-365)",
                step="join",
                item="org.request",
                code="MEMBER_CONFLICT",
                detail=(
                    f"accounts[0] {SENTINEL_ACCOUNTS[0]['email']} "
                    f"{SENTINEL_ACCOUNTS[0]['password']} SENTINEL-OTP-424242"
                ),
            ),
            SegmentVerdict(
                "N1b",
                "PASS",
                detail="mobe://join#v3.sentinel-invite-secret sentinel-bearer-token-xyz",
            ),
            SegmentVerdict(
                "N2",
                "PASS",
                detail="sentinel-private-key-pem tcSentinelPrivateAddress999",
            ),
        ]
        raw_evidence = {
            "scenario": "E2E-034",
            "n1a": {
                "uidEqual": True,
                "deviceIdDiffers": True,
                "leakedAccount": SENTINEL_ACCOUNTS[0]["email"],
                "leakedUser": SENTINEL_ACCOUNTS[1]["username"],
                "leakedPass": SENTINEL_ACCOUNTS[2]["password"],
                "leakedCode": "SENTINEL-OTP-424242",
                "leakedInvite": "mobe://join#v3.sentinel-invite-secret",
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
    assert len(result_lines) == 3
    assert result_lines[0].startswith("RESULT N1a FAIL(KP-365) ")
    assert result_lines[1].startswith("RESULT N1b PASS ")
    assert result_lines[2].startswith("RESULT N2 PASS ")

    evidence_files = list(artifacts.glob("e2e-034-evidence-*.json"))
    assert len(evidence_files) == 1
    evidence_text = evidence_files[0].read_text(encoding="utf-8")
    evidence_obj = json.loads(evidence_text)
    assert evidence_obj["n1a"]["uidEqual"] is True
    assert evidence_obj["n1a"]["deviceIdDiffers"] is True

    for secret in SENTINEL_SECRETS:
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
        assert method == "org.leave"
        if params.get("confirmed") is True:
            return {"phase": "complete", "tailnetUnchanged": True, "operationId": "op-123"}
        return {"phase": "pending-confirmation", "tailnetUnchanged": False, "operationId": "op-123", "deviceIds": ["dev-b"]}

    with pytest.raises(ScenarioFailure) as exc_info:
        leave_fn(fake_daemon, "group-demo", step="step4-online-leave-b", request_fn=fake_request)
    assert exc_info.value.step == "step4-online-leave-b"
    assert exc_info.value.item == "tailnetUnchanged"
    assert exc_info.value.code == "TAILNET_UNCHANGED_TRUE"
