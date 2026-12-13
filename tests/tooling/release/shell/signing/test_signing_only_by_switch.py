"""Developer ID signing happens only through one explicit switch and one approval-gated job (KP-100).

History: owner direction on PR #2899 (2026-11-17) kept signing out of CI and
this file was ``test_no_signing_in_ci.py``. Owner decision 2026-11-19
(milestone 2) reversed that for one manual workflow, ``shell-macos-signed.yml``.
Owner decision 2026-11-20 reversed it again: packaging left CI entirely and
both packaging workflows (``shell-macos-candidate.yml``, ad hoc, and
``shell-macos-signed.yml``) were deleted. Owner decision 2026-12-09 (five-platform
packaging workflow, docs/design/five-platform-packaging-workflow-2026-12-09.md)
brought five-platform packaging into CI under one workflow,
``.github/workflows/package-clients.yml``, while keeping the former two
workflows deleted:
- S1/S2: candidate ad-hoc packaging only in ``desktop-macos`` (no ``--developer-id``).
- S4a (owner 2026-12-09 ruling; communicator runner constraints): macOS formal
  Developer ID signing + notarization returned to CI strictly inside one job,
  ``package-clients.yml::desktop-macos-signed``, bound by every constraint below:
  * Dedicated runner ``runs-on: [macos-signing]`` (single label, never ``self-hosted``).
  * Approval-gated ``environment: release-signing`` (protected branches only).
  * Dedicated keychain ``/Users/mobe-release-ci/signing.keychain-db``, unlocked via
    secret ``MACOS_SIGNING_KEYCHAIN_PASSWORD`` scoped strictly to the unlock step's
    ``env``, added to the user search list, and always (``if: always()``) locked
    with the original user search list restored on job exit.
  * Notary profile ``mobe-notary`` and Team ID ``X477ZWLC8H``.
  * Invokes ``scripts/build/package-macos-shell.sh --developer-id --discover-identity
    --notary-profile mobe-notary --source-sha <sha>`` (never ``sign_bundle.py`` directly).
  * Workflow triggers on ``workflow_dispatch`` only (no ``pull_request`` or
    ``pull_request_target``); signed job requires ``workflow_dispatch``,
    ``refs/heads/dev``, and ``signing == 'formal'``.

Signing still has exactly one tool door: ``package-macos-shell.sh --developer-id``
with an explicit identity and notary profile, which calls
``packaging/clients/sign_bundle.py``; it and its ``signing/modes.py`` and
``signing/notary.py`` are the only product files that run ``codesign
--sign``, ``notarytool``, ``stapler`` or ``spctl`` (the owner-run identity
setup scripts are the others, ``policy/test_repository_scan.py``).

Two halves:

- The script switch: ``DEVELOPER_ID`` is set only by ``--developer-id``, the
  three signed stages run only through ``signed_stage``, there is no ad-hoc
  fallback, the package script runs no Apple tool and reads no secret, and
  the repository's Tauri configuration stays ad hoc without hardened runtime.
  Behaviour of the switch (no signing without it, fail closed with it) is
  pinned with fake tools in ``candidate/test_package_script_signed.py`` and
  ``signing/bundle/``.
- Workflow and repository boundaries: no workflow file (``*.yml`` or ``*.yaml``)
  invokes ``sign_bundle.py``, runs ``notarytool``, ``stapler``, ``altool``, a
  keychain import or a non-ad-hoc ``codesign --sign``, or sets the test-only
  tool path. Only ``package-clients.yml`` may invoke ``package-macos-shell.sh``
  (``desktop-macos`` ad hoc, ``desktop-macos-signed`` formal), and ONLY
  ``package-clients.yml::desktop-macos-signed`` may pass ``--developer-id``,
  reference ``secrets.MACOS_SIGNING_KEYCHAIN_PASSWORD`` (strictly in its unlock
  step's ``env``), or run ``unlock-keychain`` / ``lock-keychain`` /
  ``list-keychains -d user -s``; all other keychain mutations stay banned
  everywhere. Every other workflow, job, and repository file stays strictly
  free of Apple secrets and key material.

Who names the entry points (PR #2980 re-review, item 2): a wrapper script
that calls ``package-macos-shell.sh --developer-id`` and is itself called
from a workflow passes every workflow check above. So every repository file
(Markdown excepted, ``#`` comment lines skipped but never a ``#!`` line, a
file with bytes that are not UTF-8 read with replacement characters, review
38872) whose code names ``package-macos-shell``, ``sign_bundle.py`` or
``--developer-id`` must be in ENTRY_POINT_NAMERS with its reason; every
listed file must still name one (no dead entries). New entries only through
review of this file: a new wrapper anywhere fails until it is listed here.
The repository-wide scan for ``codesign --sign`` with a real identity and
for ``notarytool``, ``stapler``, ``spctl`` and keychain commands is
``policy/test_repository_scan.py`` (every tracked file, its own list); the
workflow checks below repeat the workflow part.

Workflow directories (item 3): ``.github/workflows``. Not covered: code
that a Mac job runs through a remote action (``uses: owner/action@ref``) or a
remote reusable workflow lives outside this repository and no scan here sees
it. A ``pull_request`` job runs the workflow files of the pull request's own
head, so a pull request can change the workflow and these tests together.
The job-token check covers ``release-macos-arm64`` only: extending it to
``macos-host`` fails today, because two end-to-end jobs there
(``e2e-macos-credentialed.yml``, ``e2e-provider-calibration.yml``) read
test-service credentials; that is reported on PR #2980, not changed here.

These tests are a regression check for this repository's files, NOT a
security boundary. They guard against packaging or signing being switched
on in CI by ACCIDENT. They cannot stop deliberate misuse: whoever can push a
branch or dispatch an unprotected ref could edit workflows and tests together.
The real control points are outside the repository: the dedicated runner
account (``mobe-release-ci`` on label ``macos-signing``), the owner-approved
``release-signing`` GitHub environment, and branch protection on ``dev``.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from tests.support.ci_download import gate_scope_policy
from tests.tooling.release.shell.support import PACKAGING, ROOT

WORKFLOW_DIRS = (ROOT / ".github" / "workflows", ROOT / ".github" / "workflows")
PACKAGE_SCRIPT = ROOT / "scripts" / "build" / "package-macos-shell.sh"
SIGNED_COLLECT = ROOT / "scripts" / "build" / "macos-package" / "signed-collect.sh"
SIGN_BUNDLE = PACKAGING / "sign_bundle.py"
SIGN_MODES = PACKAGING / "signing" / "modes.py"
TAURI_CONF = ROOT / "clients" / "native" / "src-tauri" / "tauri.conf.json"
SWITCH = "--developer-id"
SIGNING_ENTRY_POINTS = ("sign_bundle", SWITCH)
PACKAGING_ENTRY_POINTS = ("package-macos-shell", *SIGNING_ENTRY_POINTS)
PACKAGE_SCRIPT_WORKFLOWS = frozenset({"package-clients.yml"})
SIGNING_WORKFLOW = "package-clients.yml"
SIGNING_JOB = "desktop-macos-signed"
CANDIDATE_MACOS_JOB = "desktop-macos"
SIGNING_RUNNER_LABEL = "macos-signing"
SIGNING_ENVIRONMENT = "release-signing"
SIGNING_SECRET_NAME = "MACOS_SIGNING_KEYCHAIN_PASSWORD"
SIGNING_SECRET_REF = "${{ secrets.MACOS_SIGNING_KEYCHAIN_PASSWORD }}"
SIGNING_KEYCHAIN_PATH = "/Users/mobe-release-ci/signing.keychain-db"
SIGNING_NOTARY_PROFILE = "mobe-notary"
SIGNING_TEAM_ID = "X477ZWLC8H"
ALLOWED_SIGNING_JOB_KEYCHAIN_COMMANDS = frozenset({
    "unlock-keychain",
    "lock-keychain",
    "list-keychains -d user -s",
})
DELETED_WORKFLOWS = ("shell-macos-candidate", "shell-macos-signed")
SECRET_REFERENCE = re.compile(r"secrets\.([A-Za-z0-9_]+)")
APPLE_SECRET = re.compile(r"secrets\.[A-Za-z0-9_]*(APPLE|P12|PFX|PASSWORD|CERTIFICATE|NOTAR|KEYCHAIN|SIGNING|IDENTITY|DEVELOPER)", re.I)
SCAN_ROOTS = (".github", ".github", ".agents", ".claude", "scripts", "packaging", "clients")
CODE_SUFFIXES = {".sh", ".py", ".yml", ".yaml", ".mjs", ".js", ".ps1", ".json", ".toml"}
KEY_MATERIAL = re.compile(r"\.(p12|pfx|cer|der|p8|key|mobileprovision|provisionprofile|keychain|keychain-db)$", re.I)
FORBIDDEN_IN_WORKFLOWS = (
    "APPLE_",
    "notarytool",
    "stapler",
    "altool",
    "keychain-profile",
    "sign_release",
    "sign_keychain",
    "import-certificate",
    "security import",
    "create-keychain",
)
CODESIGN_SIGN = re.compile(r"codesign\b[^\n]*?(?:--sign|\s-s)(?:=|\s+)(\"[^\"]*\"|'[^']*'|\S+)")
SCRUBBING_LINES = (
    "for name in $(compgen -v APPLE_) $(compgen -v TAURI_SIGNING_PRIVATE_KEY); do",
    "The script pins Python 3.12 itself (UV_PYTHON) and unsets every APPLE_* and",
)
FORBIDDEN_KEYCHAIN_COMMANDS = (
    "default-keychain -s",
    "default-keychain -d user -s",
    "list-keychains -s",
    "list-keychains -d user -s",
    "unlock-keychain",
    "lock-keychain",
    "set-key-partition-list",
    "add-generic-password",
    "add-internet-password",
    "store-credentials",
    "delete-keychain",
    "delete-identity",
    "delete-certificate",
)
ENTRY_POINT = re.compile(r"package-macos-shell|sign_bundle\.py|--developer-id")
_SHELL_TESTS = "tests/tooling/release/shell/"
ENTRY_POINT_NAMERS = {
    ".github/workflows/package-clients.yml": "owner 2026-12-09 S1/S4a ruling: desktop-macos (ad hoc) and desktop-macos-signed (--developer-id behind release-signing + [macos-signing]); never calls sign_bundle.py directly",
    "scripts/build/package-macos-shell.sh": "the package script itself (its usage text and the sign stages)",
    "scripts/build/macos-package/signed-collect.sh": "the package script's signed collection, sourced by it (BUILD-INFO.txt names the switch)",
    "scripts/ci/wheel_source_remote.py": "docstring: the signed run uses it for BUILD-INFO.txt; it calls nothing",
    "packaging/clients/stage_runtime.py": "docstring: sign_bundle.py reuses its manifest function",
    "packaging/clients/signing/archives.py": "failure message naming sign_bundle.py",
    "scripts/verify/mobe_rename_allowlist.json": "data: the rename's whitelist lists the package script as a file that keeps an old name; it calls nothing",
    "tests/tooling/ci/tailcat_wheel/test_wheel_builds_record_public_remote.py": "test: the script counts as a wheel build step",
    _SHELL_TESTS + "candidate/script_support.py": "test harness: runs the script with fake tools",
    _SHELL_TESTS + "candidate/signed/__init__.py": "test package docstring",
    _SHELL_TESTS + "candidate/signed/test_signed_collect.py": "test of the script's signed collection",
    _SHELL_TESTS + "candidate/signed/test_split_build_sign.py": "test of the script's S4b --build-only and --from-staged split",
    _SHELL_TESTS + "candidate/test_candidate_steps.py": "test of single script stages",
    _SHELL_TESTS + "candidate/test_package_script.py": "test of the script",
    _SHELL_TESTS + "candidate/test_package_script_signed.py": "test of the script's --developer-id mode",
    "tests/shell/packaging/desktop_bootstrap/support.py": "t1rd 2026-12-11: thin-bootstrap test fixture naming the packaging entry point",
    "tests/shell/packaging/desktop_bootstrap/test_packaging_script.py": "t1rd 2026-12-11: thin-bootstrap packaging entry-point test",
    "tests/shell/packaging/desktop_bootstrap/test_release_workflow.py": "t1rd 2026-12-11: thin-bootstrap release workflow entry-point test",
    _SHELL_TESTS + "signing/bundle/bundle_fakes.py": "test fakes for sign_bundle.py",
    _SHELL_TESTS + "signing/bundle/test_sign_bundle_audit.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/bundle/test_sign_bundle_flow.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/bundle/test_sign_bundle_modes.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/bundle/test_sign_bundle_refusals.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/bundle/test_sign_bundle_scan.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/hardening/__init__.py": "test package docstring",
    _SHELL_TESTS + "signing/hardening/test_defence_in_depth.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/hardening/test_notary_evidence.py": "test of sign_bundle.py",
    _SHELL_TESTS + "signing/hardening/test_unfinished_marker.py": "test of sign_bundle.py --mark-unfinished",
    _SHELL_TESTS + "signing/policy/test_keychain_unlock_window.py": "policy test of the S4b macOS keychain unlock window",
    _SHELL_TESTS + "signing/policy/test_repository_scan.py": "policy test",
    _SHELL_TESTS + "signing/test_signing_only_by_switch.py": "this test",
    _SHELL_TESTS + "test_shell_bundle_config.py": "test of the bundle configuration the script passes",
}
SIGNED_STAGE_FUNCTIONS = ("stage_sign_preflight", "stage_sign", "stage_verify_signed")


def _workflows() -> list[Path]:
    found = sorted(path for directory in WORKFLOW_DIRS for pattern in ("*.yml", "*.yaml") for path in directory.glob(pattern))
    assert any(path.is_relative_to(WORKFLOW_DIRS[0]) for path in found), WORKFLOW_DIRS[0]
    return found


def _scanned() -> list[Path]:
    return [*_workflows(), PACKAGE_SCRIPT, SIGNED_COLLECT]


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#") and not line.startswith("#!")


def _code_lines(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if not _is_comment(line)]


def _repository_files() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", *SCAN_ROOTS], cwd=ROOT, capture_output=True, text=True, check=True)
    return [ROOT / name for name in listed.stdout.splitlines() if (ROOT / name).is_file()]


def _script() -> str:
    return PACKAGE_SCRIPT.read_text(encoding="utf-8") + SIGNED_COLLECT.read_text(encoding="utf-8")


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}\n", _script(), re.S | re.M)
    assert match is not None, name
    return match.group(1)


def _packaging_lines_of_text(text: str, entries: tuple[str, ...] = PACKAGING_ENTRY_POINTS) -> list[str]:
    return [line.strip() for line in text.splitlines() if any(entry in line for entry in entries)]


def _packaging_lines(path: Path, entries: tuple[str, ...] = PACKAGING_ENTRY_POINTS) -> list[str]:
    return _packaging_lines_of_text("\n".join(_code_lines(path)), entries)


def _workflow_triggers(document: dict[str, Any]) -> set[str]:
    raw = document.get("on")
    if raw is None and True in document:
        raw = document[True]
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, list):
        return {str(item) for item in raw}
    if isinstance(raw, dict):
        return {str(key) for key in raw}
    return set()


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _environment_name(job: dict[str, Any]) -> str | None:
    declared = job.get("environment")
    if isinstance(declared, dict):
        declared = declared.get("name")
    return declared if isinstance(declared, str) else None


def _strings_of(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                found.append(key)
            found.extend(_strings_of(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_strings_of(item))
    elif isinstance(value, str):
        found.append(value)
    return found


def _signing_job_shape_offenders(document: dict[str, Any], workflow_name: str, job_name: str, job: dict[str, Any]) -> list[str]:
    offenders: list[str] = []
    if _workflow_triggers(document) != {"workflow_dispatch"}:
        offenders.append(f"{workflow_name}: triggers must be strictly ['workflow_dispatch'], got {sorted(_workflow_triggers(document))}")
    if job.get("runs-on") != [SIGNING_RUNNER_LABEL]:
        offenders.append(f"{workflow_name}::{job_name}: runs-on must be [{SIGNING_RUNNER_LABEL!r}], got {job.get('runs-on')!r}")
    if _environment_name(job) != SIGNING_ENVIRONMENT:
        offenders.append(f"{workflow_name}::{job_name}: environment must be {SIGNING_ENVIRONMENT!r}, got {_environment_name(job)!r}")
    cond = str(job.get("if") or "")
    for required in ("github.event_name == 'workflow_dispatch'", "github.ref == 'refs/heads/dev'", "'formal'"):
        if required not in cond:
            offenders.append(f"{workflow_name}::{job_name}: if must include {required!r}")
    job_env = job.get("env") if isinstance(job.get("env"), dict) else {}
    if job_env.get("SIGNING_KEYCHAIN") != SIGNING_KEYCHAIN_PATH:
        offenders.append(f"{workflow_name}::{job_name}: env.SIGNING_KEYCHAIN must be {SIGNING_KEYCHAIN_PATH!r}")
    if job_env.get("NOTARY_PROFILE") != SIGNING_NOTARY_PROFILE:
        offenders.append(f"{workflow_name}::{job_name}: env.NOTARY_PROFILE must be {SIGNING_NOTARY_PROFILE!r}")
    if job_env.get("EXPECTED_TEAM_ID") != SIGNING_TEAM_ID:
        offenders.append(f"{workflow_name}::{job_name}: env.EXPECTED_TEAM_ID must be {SIGNING_TEAM_ID!r}")
    steps = [step for step in (job.get("steps") or []) if isinstance(step, dict)]
    checkout_steps = [step for step in steps if str(step.get("uses") or "").startswith("actions/checkout@")]
    if not checkout_steps or any((step.get("with") or {}).get("persist-credentials") is not False for step in checkout_steps):
        offenders.append(f"{workflow_name}::{job_name}: checkout must set persist-credentials: false")
    for step in steps:
        uses = str(step.get("uses") or "")
        with_block = step.get("with") if isinstance(step.get("with"), dict) else {}
        if uses.startswith("actions/cache@"):
            offenders.append(f"{workflow_name}::{job_name}: actions/cache is forbidden in signing job")
        if uses.startswith("astral-sh/setup-uv@") and with_block.get("enable-cache") is not False:
            offenders.append(f"{workflow_name}::{job_name}: setup-uv must set enable-cache: false")
        if uses.startswith("actions/setup-go@") and with_block.get("cache") is not False:
            offenders.append(f"{workflow_name}::{job_name}: setup-go must set cache: false")
        if uses.startswith("actions/setup-node@") and with_block.get("package-manager-cache") is not False:
            offenders.append(f"{workflow_name}::{job_name}: setup-node must set package-manager-cache: false")
    non_step_job = {key: value for key, value in job.items() if key != "steps"}
    if any(APPLE_SECRET.search(text) for text in _strings_of(non_step_job)):
        offenders.append(f"{workflow_name}::{job_name}: Apple/keychain secret must appear only in the unlock step's env")
    secret_steps: list[dict[str, Any]] = []
    build_step_idx: int | None = None
    unlock_step_idx: int | None = None
    record_step_idx: int | None = None
    package_step_idx: int | None = None
    lock_step_idx: int | None = None
    smoke_step_idx: int | None = None
    team_step_idx: int | None = None
    cleanup_steps: list[dict[str, Any]] = []
    for idx, step in enumerate(steps):
        run_text = str(step.get("run") or "")
        step_without_env = {key: value for key, value in step.items() if key != "env"}
        if any(APPLE_SECRET.search(text) for text in _strings_of(step_without_env)):
            offenders.append(f"{workflow_name}::{job_name}: step[{idx}] references signing secret outside step.env")
        step_env = step.get("env") if isinstance(step.get("env"), dict) else {}
        env_secret_hits = [
            (key, value)
            for key, value in step_env.items()
            if APPLE_SECRET.search(str(value))
        ]
        if env_secret_hits:
            secret_steps.append(step)
            if env_secret_hits != [(SIGNING_SECRET_NAME, SIGNING_SECRET_REF)]:
                offenders.append(f"{workflow_name}::{job_name}: step[{idx}] unexpected signing secret env {env_secret_hits!r}")
            if "unlock-keychain" not in run_text or "list-keychains -d user -s" not in run_text:
                offenders.append(f"{workflow_name}::{job_name}: step[{idx}] holds {SIGNING_SECRET_NAME} but is not the unlock step")
            unlock_step_idx = idx
        if "security list-keychains -d user" in run_text and "list-keychains -d user -s" not in run_text:
            record_step_idx = idx
        if "package-macos-shell.sh" in run_text:
            if "--build-only" in run_text:
                build_step_idx = idx
                if "--developer-id" in run_text or "--from-staged" in run_text or "--smoke-signed" in run_text:
                    offenders.append(f"{workflow_name}::{job_name}: build-only step must not pass --developer-id, --from-staged, or --smoke-signed")
                if "--source-sha" not in run_text:
                    offenders.append(f"{workflow_name}::{job_name}: build-only step missing '--source-sha'")
            elif "--smoke-signed" in run_text:
                smoke_step_idx = idx
                if "--developer-id" in run_text or "--from-staged" in run_text or "--build-only" in run_text:
                    offenders.append(f"{workflow_name}::{job_name}: smoke-signed step must not pass --developer-id, --from-staged, or --build-only")
                if "--source-sha" not in run_text:
                    offenders.append(f"{workflow_name}::{job_name}: smoke-signed step missing '--source-sha'")
            else:
                package_step_idx = idx
                for required_flag in ("--developer-id", "--from-staged", "--skip-prenotarize-launch", "--discover-identity", "--notary-profile", "--source-sha"):
                    if required_flag not in run_text:
                        offenders.append(f"{workflow_name}::{job_name}: package step missing {required_flag!r}")
        if "TeamIdentifier=" in run_text and "EXPECTED_TEAM_ID" in run_text:
            team_step_idx = idx
        if str(step.get("if") or "").strip() == "always()" and "lock-keychain" in run_text and "list-keychains -d user -s" in run_text:
            cleanup_steps.append(step)
            lock_step_idx = idx
    if len(secret_steps) != 1:
        offenders.append(f"{workflow_name}::{job_name}: expected exactly 1 step holding {SIGNING_SECRET_NAME}, found {len(secret_steps)}")
    if None in (build_step_idx, record_step_idx, unlock_step_idx, package_step_idx, lock_step_idx, smoke_step_idx, team_step_idx):
        offenders.append(
            f"{workflow_name}::{job_name}: missing required step(s) (build={build_step_idx}, record={record_step_idx}, unlock={unlock_step_idx}, package={package_step_idx}, lock={lock_step_idx}, smoke={smoke_step_idx}, team={team_step_idx})"
        )
    elif not (build_step_idx < record_step_idx < unlock_step_idx < package_step_idx < lock_step_idx < smoke_step_idx < team_step_idx):
        offenders.append(
            f"{workflow_name}::{job_name}: steps out of order (build={build_step_idx}, record={record_step_idx}, unlock={unlock_step_idx}, package={package_step_idx}, lock={lock_step_idx}, smoke={smoke_step_idx}, team={team_step_idx})"
        )
    if len(cleanup_steps) != 1:
        offenders.append(f"{workflow_name}::{job_name}: expected exactly 1 if: always() lock+restore keychain cleanup step, found {len(cleanup_steps)}")
    return offenders


def signing_workflow_offenders(document: dict[str, Any], workflow_name: str) -> list[str]:
    offenders: list[str] = []
    triggers = _workflow_triggers(document)
    jobs = document.get("jobs") if isinstance(document.get("jobs"), dict) else {}
    top_level = {key: value for key, value in document.items() if key != "jobs"}
    for text in _strings_of(top_level):
        if "sign_bundle" in text or SWITCH in text:
            offenders.append(f"{workflow_name}: top-level names signing entry point in {text!r}")
        if APPLE_SECRET.search(text):
            offenders.append(f"{workflow_name}: top-level references Apple/keychain secret in {text!r}")
        for cmd in FORBIDDEN_KEYCHAIN_COMMANDS:
            if cmd in text:
                offenders.append(f"{workflow_name}: top-level uses keychain command {cmd!r}")
    if workflow_name == SIGNING_WORKFLOW:
        if triggers != {"workflow_dispatch"}:
            offenders.append(f"{workflow_name}: triggers must be strictly ['workflow_dispatch'], got {sorted(triggers)}")
        if SIGNING_JOB not in jobs:
            offenders.append(f"{workflow_name}: missing required signing job {SIGNING_JOB!r}")
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        is_signing_job = (workflow_name, job_name) == (SIGNING_WORKFLOW, SIGNING_JOB)
        labels = [str(item) for item in _as_list(job.get("runs-on"))]
        env_name = _environment_name(job)
        if workflow_name == SIGNING_WORKFLOW and "self-hosted" in labels:
            offenders.append(f"{workflow_name}::{job_name}: forbidden 'self-hosted' runner label")
        if not is_signing_job and (SIGNING_RUNNER_LABEL in labels or env_name == SIGNING_ENVIRONMENT):
            offenders.append(f"{workflow_name}::{job_name}: only {SIGNING_WORKFLOW}::{SIGNING_JOB} may use {SIGNING_RUNNER_LABEL}/{SIGNING_ENVIRONMENT}")
        job_strings = _strings_of(job)
        for text in job_strings:
            if "sign_bundle" in text:
                offenders.append(f"{workflow_name}::{job_name}: direct sign_bundle reference is forbidden")
            if SWITCH in text and not is_signing_job:
                offenders.append(f"{workflow_name}::{job_name}: {SWITCH} is allowed only in {SIGNING_WORKFLOW}::{SIGNING_JOB}")
            if "package-macos-shell" in text and (
                workflow_name != SIGNING_WORKFLOW or job_name not in {CANDIDATE_MACOS_JOB, SIGNING_JOB}
            ):
                offenders.append(f"{workflow_name}::{job_name}: package-macos-shell is allowed only in {SIGNING_WORKFLOW} macOS jobs")
            if not is_signing_job and APPLE_SECRET.search(text):
                offenders.append(f"{workflow_name}::{job_name}: Apple/keychain secret is allowed only in {SIGNING_WORKFLOW}::{SIGNING_JOB}")
            for cmd in FORBIDDEN_KEYCHAIN_COMMANDS:
                if cmd not in text:
                    continue
                if not is_signing_job or cmd not in ALLOWED_SIGNING_JOB_KEYCHAIN_COMMANDS:
                    offenders.append(f"{workflow_name}::{job_name}: forbidden keychain command {cmd!r}")
        if is_signing_job:
            offenders.extend(_signing_job_shape_offenders(document, workflow_name, job_name, job))
    return offenders


def _load_workflow(name: str) -> dict[str, Any]:
    path = WORKFLOW_DIRS[0] / name
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), path
    return document


def test_no_workflow_invokes_the_package_script_or_the_sign_tool() -> None:
    assert _packaging_lines_of_text("bash scripts/build/package-macos-shell.sh --source-sha x") == ["bash scripts/build/package-macos-shell.sh --source-sha x"]
    assert _packaging_lines_of_text("uv run python packaging/clients/sign_bundle.py --check-only") != []
    assert _packaging_lines_of_text("run: ./build.sh --developer-id") != []
    assert _packaging_lines_of_text("uv run python packaging/clients/sign_bundle.py --check-only", SIGNING_ENTRY_POINTS) != []
    assert _packaging_lines_of_text("run: ./build.sh --developer-id", SIGNING_ENTRY_POINTS) != []
    direct_sign_tool_offenders = {
        path.name: _packaging_lines(path, ("sign_bundle",))
        for path in _workflows()
        if _packaging_lines(path, ("sign_bundle",))
    }
    assert direct_sign_tool_offenders == {}, direct_sign_tool_offenders
    other_offenders = {
        path.name: _packaging_lines(path, PACKAGING_ENTRY_POINTS)
        for path in _workflows()
        if path.name not in PACKAGE_SCRIPT_WORKFLOWS and _packaging_lines(path, PACKAGING_ENTRY_POINTS)
    }
    assert other_offenders == {}, other_offenders
    active_packagers = {
        path.name
        for path in _workflows()
        if path.name in PACKAGE_SCRIPT_WORKFLOWS and _packaging_lines(path, ("package-macos-shell",))
    }
    assert active_packagers == set(PACKAGE_SCRIPT_WORKFLOWS)
    policy_offenders: list[str] = []
    for path in _workflows():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(document, dict), path
        policy_offenders.extend(signing_workflow_offenders(document, path.name))
    assert policy_offenders == [], policy_offenders


def test_the_packaging_workflows_stay_deleted() -> None:
    present = sorted(path.name for path in _workflows() if path.stem in DELETED_WORKFLOWS)
    assert present == []


def test_only_the_package_script_calls_the_sign_tool() -> None:
    callers = {path.relative_to(ROOT).as_posix() for path in _repository_files() if not path.is_relative_to(PACKAGING) and path.suffix in CODE_SUFFIXES and any("sign_bundle.py" in line for line in _code_lines(path))}
    assert callers == {"scripts/build/package-macos-shell.sh"}


def _names_an_entry_point(path: Path) -> bool:
    if path.suffix == ".md" or path.is_symlink() or not path.is_file():
        return False
    return any(ENTRY_POINT.search(line) for line in _code_lines(path))


def test_a_shebang_line_and_a_file_with_a_stray_byte_still_name_an_entry_point(tmp_path: Path) -> None:
    shebang = tmp_path / "wrap"
    shebang.write_text("#!/usr/bin/env -S bash scripts/build/package-macos-shell.sh --developer-id\n", encoding="utf-8")
    assert _names_an_entry_point(shebang)
    stray = tmp_path / "wrap.sh"
    stray.write_bytes(b"echo \xff\nexec bash scripts/build/package-macos-shell.sh\n")
    assert _names_an_entry_point(stray)
    comment = tmp_path / "note.sh"
    comment.write_text("# package-macos-shell.sh is run by hand\n", encoding="utf-8")
    assert not _names_an_entry_point(comment)


def test_only_the_listed_files_name_the_package_script_the_sign_tool_or_the_switch() -> None:
    assert ENTRY_POINT.search("exec bash scripts/build/package-macos-shell.sh --source-sha x")
    assert ENTRY_POINT.search("./release.sh --developer-id") and ENTRY_POINT.search("python packaging/clients/sign_bundle.py")
    assert not ENTRY_POINT.search("def sign_bundle(path):")
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True)
    namers = {name for name in listed.stdout.splitlines() if _names_an_entry_point(ROOT / name)}
    unlisted = sorted(namers - set(ENTRY_POINT_NAMERS))
    assert unlisted == [], unlisted
    stale = sorted(set(ENTRY_POINT_NAMERS) - namers)
    assert stale == [], stale


def test_the_package_script_signs_only_behind_the_switch() -> None:
    code = "\n".join(_code_lines(PACKAGE_SCRIPT))
    assert re.findall(r"^DEVELOPER_ID=(\S+)$", code, re.M) == ["0"]
    assert re.findall(r"DEVELOPER_ID=1", code) == ["DEVELOPER_ID=1"]
    assert "--developer-id) DEVELOPER_ID=1; shift ;;" in _function("parse_args")
    bodies = [_function(name) for name in SIGNED_STAGE_FUNCTIONS]
    for line in _code_lines(PACKAGE_SCRIPT):
        if "sign_bundle.py" in line:
            assert any(line in body for body in bodies) or line.strip().startswith(("--developer-id", "sign_bundle.py")), line
    main = _function("main")
    for name in SIGNED_STAGE_FUNCTIONS:
        stage = name.removeprefix("stage_")
        assert re.findall(rf"^\s+signed_stage {stage}$", main, re.M) == [f"    signed_stage {stage}"]
        assert not re.search(rf"^\s+(build_stage|smoke_stage|run_stage) {stage}\b", main, re.M), stage
    assert _function("signed_stage").splitlines()[0].strip() == 'if [ "${DEVELOPER_ID}" -eq 1 ]; then'


def test_signed_mode_has_no_ad_hoc_fallback() -> None:
    collect = _function("collect_signed")
    assert "${BUNDLE}" not in collect and "bundle/dmg" not in collect
    assert "find \"${SIGNED}\" -maxdepth 1 -name '*_aarch64-signed.dmg' -print" in collect
    assert 'if [ "${FAILED}" -eq 0 ]; then' in collect
    assert "remove_signed_work" in collect
    assert 'for dir in "${SIGNED}" "${SIGNED}.unfinished" "${FINAL}"; do' in _function("remove_signed_work")
    assert "collect_signed\n        exit 0" in _function("stage_collect").split("for dmg in", 1)[0]
    text = SIGN_BUNDLE.read_text(encoding="utf-8")
    signs = re.findall(r'"--sign", ([a-z_.]+)', text + SIGN_MODES.read_text(encoding="utf-8"))
    assert sorted(signs) == ["identity", "run.identity"]
    assert "SHA1_PATTERN.match(self.args.identity" in text and "self.identity not in known" in text


def test_no_workflow_names_a_signing_credential_or_runs_a_signing_tool() -> None:
    for path in _scanned():
        for line in _code_lines(path):
            if line.strip() in SCRUBBING_LINES and path == PACKAGE_SCRIPT:
                continue
            for forbidden in FORBIDDEN_IN_WORKFLOWS:
                assert forbidden not in line, f"{path.name}: {line.strip()}"


def test_codesign_in_a_workflow_or_the_package_script_signs_only_ad_hoc() -> None:
    for path in _scanned():
        for line in _code_lines(path):
            for identity in CODESIGN_SIGN.findall(line):
                assert identity.strip("\"'") == "-", f"{path.name}: {line.strip()}"


def test_the_package_script_runs_no_apple_tool_and_reads_no_secret() -> None:
    code = "\n".join(_code_lines(PACKAGE_SCRIPT) + _code_lines(SIGNED_COLLECT))
    assert "codesign --verify" in code
    assert CODESIGN_SIGN.findall(code) == []
    assert not SECRET_REFERENCE.findall(code)
    assert [line.strip() for line in _code_lines(PACKAGE_SCRIPT) if "APPLE_" in line] == list(SCRUBBING_LINES)
    for name in ("GITHUB_TOKEN", "CERTIFICATE", "KEYCHAIN", "PASSWORD", "spctl", "xcrun", "security "):
        assert name not in code, name


def test_the_codesign_pattern_catches_a_real_identity() -> None:
    assert CODESIGN_SIGN.findall('codesign --force --sign "Developer ID Application: X" app') == ['"Developer ID Application: X"']
    assert CODESIGN_SIGN.findall("codesign -s ABCDEF0123 app") == ["ABCDEF0123"]
    assert CODESIGN_SIGN.findall("codesign --sign=- app") == ["-"]
    assert CODESIGN_SIGN.findall("codesign --verify --deep --strict app") == []


def test_jobs_on_the_release_mac_read_only_the_job_token() -> None:
    for path in _workflows():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in (document.get("jobs") or {}).items():
            if "release-macos-arm64" in str(job.get("runs-on", "")):
                names = set(SECRET_REFERENCE.findall(yaml.safe_dump(job)))
                assert names <= {"GITHUB_TOKEN"}, f"{path.name}::{name}"


def test_no_repository_file_names_an_apple_secret_or_holds_key_material() -> None:
    assert APPLE_SECRET.search("${{ secrets.APPLE_CERTIFICATE_P12 }}") and APPLE_SECRET.search("secrets.NOTARY_PASSWORD")
    assert not APPLE_SECRET.search("${{ secrets.GITHUB_TOKEN }}")
    files = _repository_files()
    assert PACKAGE_SCRIPT in files and set(_workflows()) <= set(files)
    signing_workflow_path = WORKFLOW_DIRS[0] / SIGNING_WORKFLOW
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if path == signing_workflow_path:
            matches = [match.group(0) for match in APPLE_SECRET.finditer(text)]
            assert matches == [f"secrets.{SIGNING_SECRET_NAME}"], matches
            assert signing_workflow_offenders(_load_workflow(SIGNING_WORKFLOW), SIGNING_WORKFLOW) == []
            continue
        assert not APPLE_SECRET.search(text), path
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    assert [name for name in tracked if KEY_MATERIAL.search(name)] == []


def test_no_workflow_sets_the_test_only_tool_path_and_the_signing_path_never_traces() -> None:
    for path in _scanned():
        for line in _code_lines(path):
            assert "MOBE_SIGN_BUNDLE_TOOL_PATH" not in line or path == PACKAGE_SCRIPT, f"{path.name}: {line.strip()}"
    for line in _code_lines(PACKAGE_SCRIPT):
        for tracing in ("set -x", "set -o xtrace", "bash -x"):
            assert tracing not in line, f"{PACKAGE_SCRIPT.name}: {line.strip()}"
    assert [line.strip() for line in _code_lines(PACKAGE_SCRIPT) if "MOBE_SIGN_BUNDLE_TOOL_PATH" in line] == ["unset MOBE_SIGN_BUNDLE_TOOL_PATH"]


def test_the_tauri_build_signs_ad_hoc_only_without_hardened_runtime() -> None:
    macos = json.loads(TAURI_CONF.read_text(encoding="utf-8"))["bundle"]["macOS"]
    assert macos["signingIdentity"] == "-"
    assert macos["hardenedRuntime"] is False


def _signing_code() -> list[Path]:
    return [SIGN_BUNDLE, *sorted((PACKAGING / "signing").glob("*.py"))]


def test_no_workflow_or_signing_code_changes_the_account_keychains() -> None:
    signing = _signing_code()
    assert SIGN_MODES in signing and PACKAGING / "signing" / "notary.py" in signing
    signing_workflow_path = WORKFLOW_DIRS[0] / SIGNING_WORKFLOW
    for path in [*_scanned(), *signing]:
        for line in _code_lines(path):
            for forbidden in FORBIDDEN_KEYCHAIN_COMMANDS:
                if path == signing_workflow_path and forbidden in ALLOWED_SIGNING_JOB_KEYCHAIN_COMMANDS:
                    continue
                assert forbidden not in line, f"{path.name}: {line.strip()}"
    assert signing_workflow_offenders(_load_workflow(SIGNING_WORKFLOW), SIGNING_WORKFLOW) == []
    text = "".join(path.read_text(encoding="utf-8") for path in signing)
    assert re.findall(r'"security", "([a-z-]+)"', text) == ["find-identity"]
    assert set(re.findall(r'"notarytool", "([a-z-]+)"', text)) == {"history", "submit", "wait", "log"}


def test_the_retired_signing_helpers_stay_gone() -> None:
    assert not (PACKAGING / "sign_keychain.py").exists()
    assert not (PACKAGING / "sign_release.py").exists()


def test_signing_workflow_policy_rejects_missing_or_wrong_environment() -> None:
    baseline = _load_workflow(SIGNING_WORKFLOW)
    assert signing_workflow_offenders(baseline, SIGNING_WORKFLOW) == []
    assert gate_scope_policy.signing_runner_offenders(baseline, SIGNING_WORKFLOW) == []

    without_env = copy.deepcopy(baseline)
    without_env["jobs"][SIGNING_JOB].pop("environment", None)
    assert signing_workflow_offenders(without_env, SIGNING_WORKFLOW) != []
    assert gate_scope_policy.signing_runner_offenders(without_env, SIGNING_WORKFLOW) != []

    wrong_env = copy.deepcopy(baseline)
    wrong_env["jobs"][SIGNING_JOB]["environment"] = "staging"
    assert signing_workflow_offenders(wrong_env, SIGNING_WORKFLOW) != []
    assert gate_scope_policy.signing_runner_offenders(wrong_env, SIGNING_WORKFLOW) != []


def test_signing_workflow_policy_rejects_pull_request_triggers() -> None:
    baseline = _load_workflow(SIGNING_WORKFLOW)
    for trigger_name in ("pull_request", "pull_request_target"):
        mutated = copy.deepcopy(baseline)
        triggers_key = "on" if "on" in mutated else True
        mutated[triggers_key][trigger_name] = {}
        assert signing_workflow_offenders(mutated, SIGNING_WORKFLOW) != [], trigger_name
        assert gate_scope_policy.signing_runner_offenders(mutated, SIGNING_WORKFLOW) != [], trigger_name


def test_signing_workflow_policy_rejects_self_hosted_label() -> None:
    baseline = _load_workflow(SIGNING_WORKFLOW)
    on_signed = copy.deepcopy(baseline)
    on_signed["jobs"][SIGNING_JOB]["runs-on"] = ["self-hosted", SIGNING_RUNNER_LABEL]
    assert signing_workflow_offenders(on_signed, SIGNING_WORKFLOW) != []
    assert gate_scope_policy.signing_runner_offenders(on_signed, SIGNING_WORKFLOW) != []

    on_other = copy.deepcopy(baseline)
    on_other["jobs"][CANDIDATE_MACOS_JOB]["runs-on"] = ["self-hosted", "macos-15"]
    assert signing_workflow_offenders(on_other, SIGNING_WORKFLOW) != []
    assert gate_scope_policy.signing_runner_offenders(on_other, SIGNING_WORKFLOW) != []


def test_signing_workflow_policy_rejects_developer_id_secret_or_keychain_elsewhere() -> None:
    baseline = _load_workflow(SIGNING_WORKFLOW)

    dev_id_in_candidate = copy.deepcopy(baseline)
    dev_id_in_candidate["jobs"][CANDIDATE_MACOS_JOB]["steps"].append(
        {"name": "Sneak", "run": "bash scripts/build/package-macos-shell.sh --developer-id"}
    )
    assert signing_workflow_offenders(dev_id_in_candidate, SIGNING_WORKFLOW) != []

    direct_sign_bundle = copy.deepcopy(baseline)
    direct_sign_bundle["jobs"][SIGNING_JOB]["steps"].append(
        {"name": "Direct", "run": "uv run python packaging/clients/sign_bundle.py --check-only"}
    )
    assert signing_workflow_offenders(direct_sign_bundle, SIGNING_WORKFLOW) != []

    secret_in_other_job = copy.deepcopy(baseline)
    secret_in_other_job["jobs"][CANDIDATE_MACOS_JOB]["steps"].append(
        {"name": "Leak", "env": {"PW": SIGNING_SECRET_REF}, "run": "true"}
    )
    assert signing_workflow_offenders(secret_in_other_job, SIGNING_WORKFLOW) != []

    secret_in_job_env = copy.deepcopy(baseline)
    secret_in_job_env["jobs"][SIGNING_JOB]["env"][SIGNING_SECRET_NAME] = SIGNING_SECRET_REF
    assert signing_workflow_offenders(secret_in_job_env, SIGNING_WORKFLOW) != []

    keychain_in_other_job = copy.deepcopy(baseline)
    keychain_in_other_job["jobs"][CANDIDATE_MACOS_JOB]["steps"].append(
        {"name": "Unlock", "run": "security unlock-keychain /tmp/k"}
    )
    assert signing_workflow_offenders(keychain_in_other_job, SIGNING_WORKFLOW) != []

    forbidden_keychain_in_signed = copy.deepcopy(baseline)
    forbidden_keychain_in_signed["jobs"][SIGNING_JOB]["steps"].append(
        {"name": "Delete", "run": "security delete-keychain /tmp/k"}
    )
    assert signing_workflow_offenders(forbidden_keychain_in_signed, SIGNING_WORKFLOW) != []

    other_workflow = {
        "on": {"workflow_dispatch": {}},
        "jobs": {
            "build": {
                "runs-on": "macos-15",
                "steps": [{"run": "bash scripts/build/package-macos-shell.sh --developer-id"}],
            }
        },
    }
    assert signing_workflow_offenders(other_workflow, "other.yml") != []

    other_job_on_signing_runner = copy.deepcopy(baseline)
    other_job_on_signing_runner["jobs"][CANDIDATE_MACOS_JOB]["runs-on"] = [SIGNING_RUNNER_LABEL]
    assert signing_workflow_offenders(other_job_on_signing_runner, SIGNING_WORKFLOW) != []
    assert gate_scope_policy.signing_runner_offenders(other_job_on_signing_runner, SIGNING_WORKFLOW) != []
