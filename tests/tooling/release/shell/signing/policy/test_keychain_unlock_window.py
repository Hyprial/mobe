"""Policy test for the S4b macOS signing keychain unlock window.

Decision record (t1rd / owner 2026-12-10, S4b):
- In `.github/workflows/package-clients.yml::desktop-macos-signed`, the signing
  keychain must stay locked during dependency installation and building
  (npm, cargo, rustup, tauri build, uv pip/sync and other dependency tools)
  AND during post-sign verification (`verify_signed`, `--verify-only`,
  bootstrap validation), launch smokes, and app execution (`smoke_bundle.py`,
  `smoke_sigterm`, `smoke_kill9`, `mobe-desktop`, `open -a`).
- The keychain may be unlocked only after the unsigned thin app bundle and
  bootstrap metadata are staged by a dedicated pre-unlock `--build-only` step, and must be locked
  (with original search list restored) by an `if: always()` step immediately
  after the `--developer-id --from-staged` signing step (which runs ONLY
  `sign_preflight`, `sign`, and unverified handoff recording) — before
  post-lock `--smoke-signed` (`verify_signed` + both launch smokes + fail-closed
  `collect_signed`), Team ID verification, manifest emission, and artifact
  upload.
- Every step inside the unlock..lock window is checked for forbidden build,
  dependency-install, verification, smoke, and app-launch commands and must
  invoke `package-macos-shell.sh` strictly in `--developer-id --from-staged`
  mode; the script's `SIGN_ONLY_STAGES` itself must exclude `verify_signed`,
  `smoke_sigterm`, and `smoke_kill9`.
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


LOCK_KEYCHAIN_RE = re.compile(r"(?<![a-z-])lock-keychain\b")
UNLOCK_KEYCHAIN_RE = re.compile(r"(?<![a-z-])unlock-keychain\b")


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

    build_idxs: list[int] = []
    record_idxs: list[int] = []
    unlock_idxs: list[int] = []
    lock_idxs: list[int] = []
    smoke_idxs: list[int] = []
    team_idxs: list[int] = []
    manifest_idxs: list[int] = []
    upload_idxs: list[int] = []

    for idx, step in enumerate(steps):
        run_text = _collapse_continuations(str(step.get("run") or ""))
        uses_text = str(step.get("uses") or "")
        if "package-macos-shell.sh" in run_text and "--build-only" in run_text:
            build_idxs.append(idx)
            if "--developer-id" in run_text or "--from-staged" in run_text or "--smoke-signed" in run_text:
                offenders.append(f"step[{idx}] pre-unlock build step must not pass --developer-id, --from-staged, or --smoke-signed")
        if "package-macos-shell.sh" in run_text and "--smoke-signed" in run_text:
            smoke_idxs.append(idx)
            if "--developer-id" in run_text or "--build-only" in run_text or "--from-staged" in run_text:
                offenders.append(f"step[{idx}] post-lock smoke step must not pass --developer-id, --build-only, or --from-staged")
        if "list-keychains -d user" in run_text and "list-keychains -d user -s" not in run_text:
            record_idxs.append(idx)
        if UNLOCK_KEYCHAIN_RE.search(run_text):
            unlock_idxs.append(idx)
        if LOCK_KEYCHAIN_RE.search(run_text):
            lock_idxs.append(idx)
            if str(step.get("if") or "").strip() != "always()":
                offenders.append(f"step[{idx}] lock-keychain step must set `if: always()`")
            if "list-keychains -d user -s" not in run_text:
                offenders.append(f"step[{idx}] lock-keychain step must restore original user keychain search list")
        if "TeamIdentifier=" in run_text and "EXPECTED_TEAM_ID" in run_text:
            team_idxs.append(idx)
        if "client_packaging_manifest.py" in run_text and "emit-macos" in run_text:
            manifest_idxs.append(idx)
        if uses_text.startswith("actions/upload-artifact@"):
            upload_idxs.append(idx)

    if len(build_idxs) != 1:
        offenders.append(f"expected exactly 1 pre-unlock --build-only step, found {build_idxs}")
    if len(record_idxs) != 1:
        offenders.append(f"expected exactly 1 keychain search-list record step, found {record_idxs}")
    if len(unlock_idxs) != 1:
        offenders.append(f"expected exactly 1 unlock-keychain step, found {unlock_idxs}")
    if len(lock_idxs) != 1:
        offenders.append(f"expected exactly 1 lock-keychain step, found {lock_idxs}")
    if len(smoke_idxs) != 1:
        offenders.append(f"expected exactly 1 post-lock --smoke-signed step, found {smoke_idxs}")
    if not team_idxs:
        offenders.append("missing post-lock Team ID verification step")
    if not manifest_idxs:
        offenders.append("missing post-lock manifest emission step")
    if not upload_idxs:
        offenders.append("missing post-lock artifact upload step(s)")
    if len(unlock_idxs) != 1 or len(lock_idxs) != 1:
        return offenders

    unlock_idx = unlock_idxs[0]
    lock_idx = lock_idxs[0]

    if len(build_idxs) == 1 and len(record_idxs) == 1:
        build_idx = build_idxs[0]
        record_idx = record_idxs[0]
        if not (build_idx < record_idx < unlock_idx < lock_idx):
            offenders.append(
                f"step order must be build < record < unlock < lock, got build={build_idx}, record={record_idx}, unlock={unlock_idx}, lock={lock_idx}"
            )
    elif unlock_idx >= lock_idx:
        offenders.append(f"unlock step[{unlock_idx}] must precede lock step[{lock_idx}]")
    for idx in smoke_idxs:
        if idx <= lock_idx:
            offenders.append(f"smoke step[{idx}] must run after lock-keychain step[{lock_idx}]")
        for team_idx in team_idxs:
            if idx >= team_idx:
                offenders.append(f"smoke step[{idx}] must run before Team ID verification step[{team_idx}]")
    for idx in team_idxs:
        if idx <= lock_idx:
            offenders.append(f"Team ID verification step[{idx}] must run after lock-keychain step[{lock_idx}]")
    for idx in manifest_idxs:
        if idx <= lock_idx:
            offenders.append(f"manifest step[{idx}] must run after lock-keychain step[{lock_idx}]")
    for idx in upload_idxs:
        if idx <= lock_idx:
            offenders.append(f"upload step[{idx}] must run after lock-keychain step[{lock_idx}]")

    window = list(range(unlock_idx + 1, lock_idx))
    if not window:
        offenders.append("no signing step found between unlock-keychain and lock-keychain")
    for idx in window:
        step = steps[idx]
        if step.get("uses"):
            offenders.append(f"step[{idx}] inside unlock window must not execute external action {step.get('uses')!r}")
        run_text = _collapse_continuations(str(step.get("run") or ""))
        for label, pattern in FORBIDDEN_IN_UNLOCK_WINDOW:
            if pattern.search(run_text):
                offenders.append(f"step[{idx}] inside unlock window runs forbidden build/install/smoke/launch command {label!r}")
        if "package-macos-shell.sh" in run_text:
            if "--build-only" in run_text:
                offenders.append(f"step[{idx}] inside unlock window must not run --build-only")
            if "--developer-id" not in run_text or "--from-staged" not in run_text or "--skip-prenotarize-launch" not in run_text:
                offenders.append(
                    f"step[{idx}] inside unlock window must pass --developer-id, --from-staged, and --skip-prenotarize-launch"
                )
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
        unlock_idx = next(i for i, s in enumerate(steps) if UNLOCK_KEYCHAIN_RE.search(str(s.get("run") or "")))
        lock_idx = next(i for i, s in enumerate(steps) if LOCK_KEYCHAIN_RE.search(str(s.get("run") or "")))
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
