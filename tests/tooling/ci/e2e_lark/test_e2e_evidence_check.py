# Decisions (2026-12-08):
# - The evidence check is run as the workflow runs it: a subprocess of
#   scripts/ci/check_e2e_evidence.py with literal values only in the
#   environment.  Every case also asserts that no value reaches the output.
"""scripts/ci/check_e2e_evidence.py: refuse configured values and token shapes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "ci" / "check_e2e_evidence.py"
SECRET = "stub-app-secret-9f8e7d6c5b4a"
CHAT = "oc_stubchat0123456789abcdef"
TENANT_TOKEN = "t-g1044stubTOKENabcdefghijklmnopqrstuvwxyz0123"
USER_TOKEN = "u-stubUSERtoken.abcdefghijklmnopqrstuvwxyz_01234"
RENEWAL_URL = "https://example.invalid/e2e004-renewal-scanner-fixture"
DEVICE_CODE = "e2e004-device-scanner-fixture"


def run_check(directory: Path, *, secret: str = SECRET, chat: str = CHAT) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "MOBE_E2E_LARK_APP_SECRET": secret,
        "MOBE_E2E_LARK_CHAT_ID": chat,
    }
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(SCRIPT),
            str(directory),
            "--literal-env",
            "MOBE_E2E_LARK_APP_SECRET",
            "--literal-env",
            "MOBE_E2E_LARK_CHAT_ID",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def assert_no_value_printed(result: subprocess.CompletedProcess[str]) -> None:
    output = result.stdout + result.stderr
    if any(value in output for value in (SECRET, CHAT, TENANT_TOKEN, USER_TOKEN, RENEWAL_URL, DEVICE_CODE)):
        pytest.fail("evidence check printed a protected value", pytrace=False)


def evidence(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "evidence"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    root.mkdir(exist_ok=True)
    return root


CLEAN_LOG = (
    "ASSERT PASS E2E-004.A1-preflight app=mobe-e2e route=py-test chat=chat#0a1b2c3d4e5f\n"
    "ASSERT PASS E2E-004.A17-renewal-notice-switch-off file_send=refused notice_posts=1\n"
    "RESULT PASS E2E-004 feishu-roundtrip verified=17/17\n"
)
CLEAN_NDJSON = '{"kind": "gateway.ready", "app_id": "cli_aaf9ea19d4b8dbe4", "app_name": "mobe-e2e"}\n'


def test_clean_evidence_passes(tmp_path: Path) -> None:
    root = evidence(tmp_path, {"E2E-004.log": CLEAN_LOG, "preserved/evidence.ndjson": CLEAN_NDJSON})
    result = run_check(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EVIDENCE CHECK OK: 2 file(s), 2 literal(s), 5 token shape(s)" in result.stdout
    assert_no_value_printed(result)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"leaked {SECRET} here\n", "E2E-004.log: contains the value of MOBE_E2E_LARK_APP_SECRET"),
        (f"chat {CHAT}\n", "E2E-004.log: contains the value of MOBE_E2E_LARK_CHAT_ID"),
        (f"token={TENANT_TOKEN}\n", "E2E-004.log: matches token shape feishu-access-token"),
        (f"user {USER_TOKEN} end\n", "E2E-004.log: matches token shape feishu-access-token"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwx\n", "E2E-004.log: matches token shape bearer-header"),
        ('{"tenant_access_token": "short-but-real"}\n', "E2E-004.log: matches token shape token-field"),
        ('{"verificationUrl": "https://issuer.invalid/authorization"}\n', "E2E-004.log: matches token shape device-flow-field"),
        ('{"device_code": "another-fixture-secret"}\n', "E2E-004.log: matches token shape device-flow-field"),
        (f"{RENEWAL_URL}\n", "E2E-004.log: matches token shape renewal-fixture"),
        (f"{DEVICE_CODE}\n", "E2E-004.log: matches token shape renewal-fixture"),
    ],
    ids=["app-secret", "chat", "tenant-token", "user-token", "bearer", "token-field",
         "verification-field", "device-code-field", "synthetic-url", "synthetic-code"],
)
def test_a_hit_fails_and_names_only_the_file_and_the_kind(
    tmp_path: Path, text: str, expected: str
) -> None:
    root = evidence(tmp_path, {"E2E-004.log": CLEAN_LOG + text})
    result = run_check(root)
    assert result.returncode == 1
    assert f"EVIDENCE HIT {expected}" in result.stdout
    assert "EVIDENCE CHECK FAIL" in result.stdout
    assert_no_value_printed(result)


def test_a_hit_in_a_nested_preserved_file_is_found(tmp_path: Path) -> None:
    root = evidence(
        tmp_path,
        {"E2E-004.log": CLEAN_LOG, "preserved/gateway-1.stderr": f"secret={SECRET}\n"},
    )
    result = run_check(root)
    assert result.returncode == 1
    assert "preserved/gateway-1.stderr: contains the value of MOBE_E2E_LARK_APP_SECRET" in result.stdout
    assert_no_value_printed(result)


def test_ordinary_hyphenated_words_are_not_token_shapes(tmp_path: Path) -> None:
    text = (
        "mobe-feishu-e2e-004-abcdefgh outbound-t-file e2e004-outbound-file-route-roundtrip\n"
        "/private/tmp/mobe-feishu-e2e-004-x1y2z3/outbound-daemon/home/state\n"
    )
    root = evidence(tmp_path, {"E2E-004.log": text})
    result = run_check(root)
    assert result.returncode == 0, result.stdout


def test_an_empty_evidence_directory_is_a_failure(tmp_path: Path) -> None:
    root = evidence(tmp_path, {})
    result = run_check(root)
    assert result.returncode == 1
    assert "EVIDENCE CHECK FAIL: no evidence file to check" in result.stdout


def test_an_empty_literal_is_reported_and_the_rest_still_checked(tmp_path: Path) -> None:
    root = evidence(tmp_path, {"E2E-004.log": CLEAN_LOG + f"{TENANT_TOKEN}\n"})
    result = run_check(root, chat="")
    assert result.returncode == 1
    assert "note: MOBE_E2E_LARK_CHAT_ID is empty; its literal is not checked" in result.stdout
    assert "matches token shape feishu-access-token" in result.stdout


def test_usage_errors_exit_two(tmp_path: Path) -> None:
    missing = run_check(tmp_path / "absent")
    assert missing.returncode == 2
    no_literal = subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert no_literal.returncode == 2


@pytest.mark.parametrize(
    ("template", "value", "expected"),
    [
        ("secret={}\n", SECRET, "contains the value of MOBE_E2E_LARK_APP_SECRET"),
        ("chat={}\n", CHAT, "contains the value of MOBE_E2E_LARK_CHAT_ID"),
        ("tenant {}\n", "t-FAKE00000000001111111111222222", "matches token shape feishu-access-token"),
        ("user {}\n", "u-FAKEaaaaaaaaaabbbbbbbbbbcccccc", "matches token shape feishu-access-token"),
        ("{}\n", "t-FAKEa0._-aaaaaaaaaabbbbbbbbbbC", "matches token shape feishu-access-token"),
        ("Authorization: Bearer {}\n", "FAKEaaaaaaaaaaaa", "matches token shape bearer-header"),
        ("Authorization: Bearer \t  {}\n", "FAKEbbbbbbbbbbbb", "matches token shape bearer-header"),
        ("Authorization: Bearer {}\n", "FAKEa0._~+/=-aaa", "matches token shape bearer-header"),
        ('{{"tenant_access_token":"{}"}}\n', "FAKEaaaa", "matches token shape token-field"),
        ('{{"user_access_token":"{}"}}\n', "FAKEbbbb", "matches token shape token-field"),
        ('{{"app_access_token":"{}"}}\n', "FAKEcccc", "matches token shape token-field"),
        ('{{"access_token":"{}"}}\n', "FAKEdddd", "matches token shape token-field"),
        ('{{"refresh_token" \t: \t"{}"}}\n', "FAKEeeee", "matches token shape token-field"),
    ],
    ids=[
        "app-secret-literal",
        "chat-id-literal",
        "tenant-token-30",
        "user-token-30",
        "feishu-file-start-mixed-characters-30",
        "bearer-single-space-16",
        "bearer-mixed-whitespace-16",
        "bearer-mixed-characters-16",
        "tenant-access-token-field-8",
        "user-access-token-field-8",
        "app-access-token-field-8",
        "access-token-field-8",
        "refresh-token-field-spaced-colon-8",
    ],
)
def test_every_shape_refused_before_a17_is_still_refused(
    tmp_path: Path, template: str, value: str, expected: str
) -> None:
    """Keep every pre-A17 credential form covered at its minimum accepted length."""
    filename = "E2E-004.log"
    root = evidence(tmp_path, {filename: template.format(value)})
    result = run_check(root)
    assert_no_value_printed(result)
    if value in result.stdout + result.stderr:
        pytest.fail("evidence check printed a protected value", pytrace=False)
    assert result.returncode == 1
    hits = [line for line in result.stdout.splitlines() if line.startswith("EVIDENCE HIT ")]
    assert hits == [f"EVIDENCE HIT {filename}: {expected}"]
