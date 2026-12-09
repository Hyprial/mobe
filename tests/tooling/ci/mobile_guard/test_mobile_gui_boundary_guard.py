"""Layer 3 mobile GUI boundary guard self-tests and negative controls.

Decision record (2026-12-09, mobile regression guard CI):
- Verifies scripts/ci/check_mobile_gui_boundary.mjs passes on the real tree and
  reads MOBILE_WHITELIST directly from admission.py as single source of truth.
- Copies the minimal real files into an isolated temporary workspace for each
  negative control and proves every intentional regression turns Layer 3 red:
  expanding MOBILE_WHITELIST with PC methods, weakening Tauri mobile configs,
  enabling firstRunWizardEnabled or direct fetch in mobile-shell.tsx, adding an
  unconditional capability in capabilities.tsx, growing the shrink-only
  baseline relative to a base commit, leaving a stale baseline entry, reading a
  GAP-03 PC capability or calling client.* in mobile-reachable components,
  calling non-whitelisted chat read methods, or introducing agent.tui.attach.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog.mobile.admission import MOBILE_WHITELIST, VERIFIED_WRITES

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "ci" / "check_mobile_gui_boundary.mjs"

FIXTURE_FILES = (
    "src/mobe/core/edge/api/request_catalog/mobile/admission.py",
    "scripts/ci/mobile-gui-boundary-baseline.json",
    "clients/native/src-tauri/tauri.android.conf.json",
    "clients/native/src-tauri/tauri.ios.conf.json",
    "gui/src/main.tsx",
    "gui/src/app/backend/mobile-shell.tsx",
    "gui/src/app/backend/connection.ts",
    "gui/src/app/capabilities.tsx",
    "gui/src/app/AppShell.tsx",
    "gui/src/pages/StartPage.tsx",
    "gui/src/pages/DevicePage.tsx",
    "gui/src/pages/SettingsPage.tsx",
    "gui/src/components/Rail.tsx",
    "gui/src/features/settings/impl/LocalManagementSection.tsx",
    "gui/src/features/settings/impl/read-adapters/index.ts",
    "gui/src/features/chat-channels/impl/MessageSessionsSection.tsx",
    "gui/src/features/account/impl/AccountLoginSection.tsx",
)


def _run_guard(root: Path, *extra_args: str) -> tuple[int, dict[str, object]]:
    proc = subprocess.run(
        ["node", str(SCRIPT), "--root", str(root), "--json", *extra_args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.stdout.strip(), proc.stderr
    return proc.returncode, json.loads(proc.stdout)


def _copy_fixture(tmp_path: Path) -> Path:
    workspace = tmp_path / "repo"
    for rel in FIXTURE_FILES:
        src = ROOT / rel
        dst = workspace / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return workspace


def test_real_repo_gui_boundary_passes_and_matches_admission_single_source_of_truth() -> None:
    """Real repository passes Layer 3 and reads MOBILE_WHITELIST directly from admission.py."""

    code, payload = _run_guard(ROOT)
    assert code == 0, payload
    assert payload["status"] == "PASS"
    assert payload["violations"] == []
    assert set(payload["whitelist"]) == set(MOBILE_WHITELIST)
    assert set(payload["verifiedWrites"]) == set(VERIFIED_WRITES)
    assert set(payload["mobileGuiMethods"]) <= set(MOBILE_WHITELIST)


@pytest.mark.parametrize(
    "case_id,rel_path,target,replacement,expected_kind",
    [
        (
            "pc-method-in-whitelist",
            "src/mobe/core/edge/api/request_catalog/mobile/admission.py",
            '"daemon.status",',
            '"daemon.status",\n    "agent.start",',
            "forbidden-pc-method-in-mobile-whitelist",
        ),
        (
            "tui-attach-in-whitelist",
            "src/mobe/core/edge/api/request_catalog/mobile/admission.py",
            '"daemon.status",',
            '"daemon.status",\n    "agent.tui.attach",',
            "forbidden-pc-method-in-mobile-whitelist",
        ),
        (
            "tauri-global-enabled",
            "clients/native/src-tauri/tauri.android.conf.json",
            '"withGlobalTauri": false',
            '"withGlobalTauri": true',
            "global-tauri-enabled",
        ),
        (
            "tauri-csp-relaxed",
            "clients/native/src-tauri/tauri.ios.conf.json",
            "connect-src 'none'",
            "connect-src *",
            "missing-csp-connect-none",
        ),
        (
            "mobile-wizard-enabled",
            "gui/src/app/backend/mobile-shell.tsx",
            "firstRunWizardEnabled: false as const,",
            "firstRunWizardEnabled: true as const,",
            "mobile-wizard-not-disabled",
        ),
        (
            "mobile-direct-fetch",
            "gui/src/app/backend/mobile-shell.tsx",
            "const snapshot = Object.freeze({",
            "void fetch('/daemon/status');\n  const snapshot = Object.freeze({",
            "mobile-shell-network-primitive",
        ),
        (
            "new-unconditional-capability",
            "gui/src/app/capabilities.tsx",
            "    firstRun,",
            "    firstRun,\n    harnessInstaller: Object.freeze({}),",
            "unconditional-capability-on-mobile",
        ),
        (
            "stale-baseline-when-fixed",
            "gui/src/app/capabilities.tsx",
            "    agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess),",
            "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
            "stale-baseline-entry",
        ),
        (
            "mobile-page-reads-gap03-account",
            "gui/src/pages/StartPage.tsx",
            "export function StartPage(",
            "function _leak(capabilities: { account?: unknown }) { return capabilities.account; }\nexport function StartPage(",
            "mobile-component-reads-pc-capability",
        ),
        (
            "mobile-page-direct-client-call",
            "gui/src/pages/DevicePage.tsx",
            "export function DevicePage(",
            "function _leak(client: { agent: { start: () => void } }) { client.agent.start(); }\nexport function DevicePage(",
            "mobile-component-direct-client-call",
        ),
        (
            "mobile-chat-disallowed-query",
            "gui/src/features/chat-channels/impl/MessageSessionsSection.tsx",
            "void api.conversations()",
            "void api.query('inbox');\n    void api.conversations()",
            "mobile-chat-disallowed-method",
        ),
        (
            "gui-tui-attach-introduced",
            "gui/src/pages/StartPage.tsx",
            "export function StartPage(",
            "const _PC_ONLY = 'agent.tui.attach';\nexport function StartPage(",
            "forbidden-tui-attach-in-gui",
        ),
    ],
)
def test_negative_control_gui_regressions_turn_layer3_red(
    tmp_path: Path,
    case_id: str,
    rel_path: str,
    target: str,
    replacement: str,
    expected_kind: str,
) -> None:
    """Every simulated Layer 3 regression causes check_mobile_gui_boundary.mjs to fail."""

    workspace = _copy_fixture(tmp_path)
    ok_code, ok_payload = _run_guard(workspace)
    assert ok_code == 0, ok_payload

    file_path = workspace / rel_path
    original = file_path.read_text(encoding="utf-8")
    assert target in original, (case_id, rel_path)
    file_path.write_text(original.replace(target, replacement, 1), encoding="utf-8")

    code, payload = _run_guard(workspace)
    assert code == 1, (case_id, payload)
    assert any(item["kind"] == expected_kind for item in payload["violations"]), (case_id, payload)


def test_negative_control_baseline_growth_fails_against_base_ref(tmp_path: Path) -> None:
    """Adding a new entry to the shrink-only baseline fails when compared against --base-ref."""

    workspace = _copy_fixture(tmp_path)
    git_env = {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=workspace, env=git_env, check=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=workspace, capture_output=True, text=True, check=True
    ).stdout.strip()

    baseline_path = workspace / "scripts/ci/mobile-gui-boundary-baseline.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    baseline["unconditionalPcCapabilities"].append(
        {
            "capability": "harnessInstaller",
            "file": "gui/src/app/capabilities.tsx",
            "gapId": "GAP-99",
            "group": "harness-installer",
            "pcMethodsOrPaths": ["agent.start"],
            "reason": "attempting to grow shrink-only baseline",
        }
    )
    baseline_path.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")

    caps_path = workspace / "gui/src/app/capabilities.tsx"
    caps_text = caps_path.read_text(encoding="utf-8")
    caps_path.write_text(
        caps_text.replace("    firstRun,", "    firstRun,\n    harnessInstaller: Object.freeze({}),", 1),
        encoding="utf-8",
    )

    code, payload = _run_guard(workspace, "--base-ref", base_sha)
    assert code == 1, payload
    assert any(item["kind"] == "baseline-growth-forbidden" for item in payload["violations"]), payload
