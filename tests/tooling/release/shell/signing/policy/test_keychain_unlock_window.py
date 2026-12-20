"""Policy test for the S4b macOS signing credential window.

Owner option B (2026-12-15) keeps the credential isolation from S4b: install
and build before provisioning the keychain, then run exactly one staged
signing step. An unconditional cleanup deletes the temporary keychain before
verification, launches, manifest emission or upload. No build or app launch
may execute with the signing identity available.

Automatic tracks (P1, owner 2026-12-20): exactly one step,
verify_signing_certificate, runs between provisioning and signing. It holds no
secret and only reads the imported certificate's public SHA-256 to compare it
with packaging/clients/signing-certificates.json, so a wrong identity stops
the job before anything is signed.
"""

from __future__ import annotations

import copy
import re
from typing import Any

import yaml

from tests.tooling.release.shell.support import ROOT

WORKFLOW_PATH = ROOT / ".github" / "workflows" / "package-clients.yml"
PACKAGE_SCRIPT_PATH = ROOT / "scripts" / "build" / "package-macos-shell.sh"
SIGNING_JOB = "desktop-macos-signed"
VERIFY_ID = "verify_signing_certificate"

FORBIDDEN_IN_UNLOCK_WINDOW: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("npm", re.compile(r"\bnpm\b")),
    ("npx", re.compile(r"\bnpx\b")),
    ("cargo", re.compile(r"\bcargo\b")),
    ("rustup", re.compile(r"\brustup\b")),
    ("uv sync", re.compile(r"\buv\s+sync\b")),
    ("uv pip", re.compile(r"\buv\s+pip\b")),
    ("uv build", re.compile(r"\buv\s+build\b")),
    ("uv python install", re.compile(r"\buv\s+python\s+install\b")),
    ("pip", re.compile(r"\bpip3?\b")),
    ("tauri build", re.compile(r"\btauri\s+build\b")),
    ("build-wheel.sh", re.compile(r"\bbuild-wheel\.sh\b")),
    ("stage_runtime.py", re.compile(r"\bstage_runtime\.py\b")),
    ("brew install", re.compile(r"\bbrew\s+install\b")),
    ("verify_signed", re.compile(r"\bverify_signed\b")),
    ("--verify-only", re.compile(r"--verify-only\b")),
    ("verify_runtime", re.compile(r"\bverify_runtime(?:\.py)?\b")),
    ("smoke_bundle.py", re.compile(r"\bsmoke_bundle\.py\b")),
    ("--smoke-signed", re.compile(r"--smoke-signed\b")),
    ("smoke_sigterm", re.compile(r"\bsmoke_sigterm\b")),
    ("smoke_kill9", re.compile(r"\bsmoke_kill9\b")),
    ("mobe-desktop", re.compile(r"\bmobe-desktop\b")),
    ("open -a", re.compile(r"\bopen\s+-a\b")),
)


PREPARE_ID = "prepare_signing_credentials"
CLEANUP_ID = "cleanup_signing_credentials"


def _load_workflow() -> dict[str, Any]:
    document = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(document, dict), WORKFLOW_PATH
    return document


def _collapse_continuations(text: str) -> str:
    return re.sub(r"\\\r?\n\s*", " ", text)


def keychain_window_offenders(document: dict[str, Any]) -> list[str]:
    offenders: list[str] = []
    jobs = document.get("jobs") if isinstance(document.get("jobs"), dict) else {}
    job = jobs.get(SIGNING_JOB)
    if not isinstance(job, dict):
        return [f"missing job {SIGNING_JOB!r}"]
    steps = [step for step in (job.get("steps") or []) if isinstance(step, dict)]

    runs = [_collapse_continuations(str(step.get("run") or "")) for step in steps]
    package_modes = ("--build-only", "--developer-id", "--smoke-signed")
    stage_indices = {mode: [] for mode in package_modes}
    for idx, run in enumerate(runs):
        if "package-macos-shell.sh" not in run:
            continue
        modes = [mode for mode in package_modes if mode in run]
        if len(modes) != 1 or "--source-sha" not in run:
            offenders.append(f"step[{idx}] must select exactly one packaging mode and pass --source-sha")
            continue
        mode, = modes
        stage_indices[mode].append(idx)
        if mode == "--developer-id":
            for flag in ("--from-staged", "--skip-prenotarize-launch", "--discover-identity", "--notary-profile"):
                if flag not in run:
                    offenders.append(f"step[{idx}] signed build must pass {flag}")
        elif "--from-staged" in run:
            offenders.append(f"step[{idx}] {mode} must not pass --from-staged")

    positions = {
        **stage_indices,
        PREPARE_ID: [idx for idx, step in enumerate(steps) if step.get("id") == PREPARE_ID],
        CLEANUP_ID: [idx for idx, step in enumerate(steps) if step.get("id") == CLEANUP_ID],
        VERIFY_ID: [idx for idx, step in enumerate(steps) if step.get("id") == VERIFY_ID],
        "Team ID verification": [idx for idx, run in enumerate(runs) if "TeamIdentifier=" in run and "EXPECTED_TEAM_ID" in run],
        "manifest": [idx for idx, run in enumerate(runs) if "client_packaging_manifest.py" in run and "emit-macos" in run],
    }
    for stage, indices in positions.items():
        if len(indices) != 1:
            offenders.append(f"expected one {stage} step, found {indices}")
    if any(len(indices) != 1 for indices in positions.values()):
        return offenders

    build, prepare, verify, sign, cleanup, smoke, team, manifest = (
        positions[stage][0]
        for stage in ("--build-only", PREPARE_ID, VERIFY_ID, "--developer-id", CLEANUP_ID, "--smoke-signed", "Team ID verification", "manifest")
    )
    if not (build < prepare == verify - 1 == sign - 2 and cleanup == sign + 1 < smoke < team < manifest):
        offenders.append("expected build, then consecutive provision/verify/sign/cleanup steps, then smoke, Team ID check and manifest")
    if "secrets." in str(steps[verify]) or "check_signing_cert_expiry.py fingerprint" not in str(steps[verify].get("run") or ""):
        offenders.append("the certificate check holds no secret and only runs the registry fingerprint check")
    uploads = [idx for idx, step in enumerate(steps) if str(step.get("uses") or "").startswith("actions/upload-artifact@")]
    if not uploads or min(uploads) <= cleanup:
        offenders.append("artifact uploads must run after cleanup")
    if steps[cleanup].get("if") != "always()":
        offenders.append("cleanup must set if: always()")
    if (steps[sign].get("env") or {}).get("MOBE_NOTARY_KEYCHAIN") != "${{ runner.temp }}/mobe-signing/signing.keychain-db":
        offenders.append("signing must use the new notary profile's temporary keychain")
    for idx in (prepare, sign, cleanup):
        if steps[idx].get("uses") or steps[idx].get("continue-on-error"):
            offenders.append(f"step[{idx}] may not invoke an action or ignore errors")
        for label, pattern in FORBIDDEN_IN_UNLOCK_WINDOW:
            if pattern.search(runs[idx]):
                offenders.append(f"step[{idx}] in credential window runs forbidden command {label!r}")
    return offenders


def sign_only_stage_offenders(script_text: str) -> list[str]:
    offenders: list[str] = []
    match = re.search(r'^SIGN_ONLY_STAGES="([^"]+)"', script_text, re.M)
    if not match:
        return ["missing SIGN_ONLY_STAGES definition in package-macos-shell.sh"]
    stages = match.group(1).split()
    for forbidden in ("verify_signed", "smoke_sigterm", "smoke_kill9"):
        if forbidden in stages:
            offenders.append(f"SIGN_ONLY_STAGES must not include {forbidden!r} while keychain is unlocked: {stages}")
    for required in ("sign_preflight", "sign", "collect"):
        if required not in stages:
            offenders.append(f"SIGN_ONLY_STAGES missing required stage {required!r}: {stages}")
    if "--skip-prenotarize-launch" not in script_text:
        offenders.append("package-macos-shell.sh must wire --skip-prenotarize-launch into stage_sign")
    smoke_match = re.search(r'^SMOKE_SIGNED_STAGES="([^"]+)"', script_text, re.M)
    if not smoke_match:
        offenders.append("missing SMOKE_SIGNED_STAGES definition in package-macos-shell.sh")
    else:
        smoke_stages = smoke_match.group(1).split()
        for required in ("verify_signed", "smoke_sigterm", "smoke_kill9", "collect"):
            if required not in smoke_stages:
                offenders.append(f"SMOKE_SIGNED_STAGES missing {required!r}: {smoke_stages}")
        if all(item in smoke_stages for item in ("verify_signed", "smoke_sigterm", "smoke_kill9", "collect")):
            idxs = [smoke_stages.index(item) for item in ("verify_signed", "smoke_sigterm", "smoke_kill9", "collect")]
            if not (idxs[0] < idxs[1] < idxs[2] < idxs[3]):
                offenders.append(f"SMOKE_SIGNED_STAGES must run verify_signed before smokes and collect: {smoke_stages}")
        for forbidden in ("sign_preflight", "sign", "build_app"):
            if forbidden in smoke_stages:
                offenders.append(f"SMOKE_SIGNED_STAGES must not include {forbidden!r}: {smoke_stages}")
    return offenders


def test_desktop_macos_signed_keychain_unlock_window_excludes_build_smoke_and_post_steps() -> None:
    offenders = keychain_window_offenders(_load_workflow())
    assert offenders == [], offenders


def test_sign_only_stages_exclude_verify_and_smokes_and_smoke_signed_runs_verify_first() -> None:
    script_offenders = sign_only_stage_offenders(PACKAGE_SCRIPT_PATH.read_text(encoding="utf-8"))
    assert script_offenders == [], script_offenders
    assert sign_only_stage_offenders(
        'SIGN_ONLY_STAGES="source host sign_preflight sign verify_signed collect"\n'
        'SMOKE_SIGNED_STAGES="source host verify_signed smoke_sigterm smoke_kill9 collect"\n'
        '--skip-prenotarize-launch\n'
    ) != []
    assert sign_only_stage_offenders(
        'SIGN_ONLY_STAGES="source host sign_preflight sign smoke_sigterm smoke_kill9 collect"\n'
        'SMOKE_SIGNED_STAGES="source host verify_signed smoke_sigterm smoke_kill9 collect"\n'
        '--skip-prenotarize-launch\n'
    ) != []
    assert sign_only_stage_offenders(
        'SIGN_ONLY_STAGES="source host sign_preflight sign collect"\n'
        'SMOKE_SIGNED_STAGES="source host smoke_sigterm smoke_kill9 verify_signed collect"\n'
        '--skip-prenotarize-launch\n'
    ) != []
    assert sign_only_stage_offenders(
        'SIGN_ONLY_STAGES="source host sign_preflight sign collect"\n'
        'SMOKE_SIGNED_STAGES="source host verify_signed smoke_sigterm smoke_kill9 collect"\n'
    ) != []


def test_keychain_window_policy_rejects_build_smoke_launch_and_missing_always_lock() -> None:
    baseline = _load_workflow()
    assert keychain_window_offenders(baseline) == []

    def _indices(doc: dict[str, Any]) -> tuple[int, int]:
        steps = doc["jobs"][SIGNING_JOB]["steps"]
        unlock_idx = next(i for i, s in enumerate(steps) if s.get("id") == PREPARE_ID)
        lock_idx = next(i for i, s in enumerate(steps) if s.get("id") == CLEANUP_ID)
        return unlock_idx, lock_idx

    for bad_cmd in (
        "npm ci",
        "npx vite build",
        "cargo tauri build",
        "rustup default 1.93.1",
        "uv sync --locked",
        "uv pip install mobe",
        "pip install foo",
        "uv run python packaging/clients/verify_runtime.py --runtime /tmp/r",
        "uv run python packaging/clients/sign_bundle.py --verify-only --out /tmp/s --evidence /tmp/v.json",
        "echo verify_signed",
        "uv run python packaging/clients/smoke_bundle.py --app /tmp/mobe.app",
        "bash scripts/build/package-macos-shell.sh --smoke-signed /tmp/s --source-sha x --out /tmp/o",
        "open -a /tmp/mobe.app",
        "/tmp/mobe.app/Contents/MacOS/mobe-desktop",
        "bash scripts/build/package-macos-shell.sh --developer-id --discover-identity --notary-profile mobe-notary --source-sha x",
    ):
        mutated = copy.deepcopy(baseline)
        unlock_idx, _ = _indices(mutated)
        mutated["jobs"][SIGNING_JOB]["steps"].insert(unlock_idx + 1, {"name": "Bad", "run": bad_cmd})
        assert keychain_window_offenders(mutated) != [], bad_cmd

    no_always = copy.deepcopy(baseline)
    _, lock_idx = _indices(no_always)
    no_always["jobs"][SIGNING_JOB]["steps"][lock_idx].pop("if", None)
    assert keychain_window_offenders(no_always) != []

    no_pre_build = copy.deepcopy(baseline)
    no_pre_build["jobs"][SIGNING_JOB]["steps"] = [
        s for s in no_pre_build["jobs"][SIGNING_JOB]["steps"] if "--build-only" not in str(s.get("run") or "")
    ]
    assert keychain_window_offenders(no_pre_build) != []

    smoke_before_lock = copy.deepcopy(baseline)
    steps = smoke_before_lock["jobs"][SIGNING_JOB]["steps"]
    smoke_idx = next(i for i, s in enumerate(steps) if "--smoke-signed" in str(s.get("run") or ""))
    smoke_step = steps.pop(smoke_idx)
    unlock_idx, _ = _indices(smoke_before_lock)
    steps.insert(unlock_idx + 1, smoke_step)
    assert keychain_window_offenders(smoke_before_lock) != []

    no_skip_launch = copy.deepcopy(baseline)
    unlock_idx, lock_idx = _indices(no_skip_launch)
    for idx in range(unlock_idx + 1, lock_idx):
        run = str(no_skip_launch["jobs"][SIGNING_JOB]["steps"][idx].get("run") or "")
        no_skip_launch["jobs"][SIGNING_JOB]["steps"][idx]["run"] = run.replace("--skip-prenotarize-launch", "")
    assert keychain_window_offenders(no_skip_launch) != []

    team_before_lock = copy.deepcopy(baseline)
    _, lock_idx = _indices(team_before_lock)
    steps = team_before_lock["jobs"][SIGNING_JOB]["steps"]
    lock_step = steps.pop(lock_idx)
    steps.append(lock_step)
    assert keychain_window_offenders(team_before_lock) != []
