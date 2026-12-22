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
- S4a (owner option B, 2026-12-15, supersedes the dedicated signing runner):
  formal Developer ID signing and notarization run only in
  ``package-clients.yml::desktop-macos-signed`` under these constraints:
  * GitHub-hosted macOS arm64 runner (``macos-15``).
  * Approval-gated ``environment: release-signing`` (dev only).
  * The five environment secrets are scoped to one credential setup step's
    ``env``. It creates a temporary keychain under ``RUNNER_TEMP`` after the
    unsigned build. The unconditional cleanup step restores the user search
    list and deletes the keychain before verification and smokes.
  * Notary profile ``mobe-notary`` and Team ID ``X477ZWLC8H``.
  * Invokes ``scripts/build/package-macos-shell.sh --developer-id --discover-identity
    --notary-profile mobe-notary --source-sha <sha>`` (never ``sign_bundle.py`` directly).
  * Workflow triggers on ``workflow_dispatch`` only (no ``pull_request`` or
    ``pull_request_target``); signed job requires ``workflow_dispatch``,
    ``refs/heads/dev``, and ``signing == 'formal'``.
- TestFlight (owner approved 2026-12-20, option B): App Store signing and
  upload run only in ``testflight.yml::upload`` (same environment, hosted
  ``macos-15``), with manual signing, never ``-allowProvisioningUpdates``.
  ``check_app_store_secrets`` sees only whether each secret is set;
  ``prepare_app_store_credentials`` alone holds the distribution certificate,
  its password and the App Store profile (``build_app_store_archive`` and it
  also get the public ``APPLE_TEAM_ID``) and may create and
  populate a temporary keychain; ``upload_to_testflight`` alone holds the three
  ``ASC_API_*`` secrets and runs ``xcodebuild -exportArchive``; the
  ``always()`` step ``cleanup_app_store_credentials`` may only restore the list
  and delete the keychain. ``package-ios-app.sh app-store`` stays ad hoc and
  runs in that job and, without any credential (placeholder team), in
  ``mobile-guard.yml::package-ios-unsigned`` only. Shape checks:
  ``policy/test_app_store_upload.py``.
- Android persistent key (owner ruling 2026-12-20): only
  ``package-clients.yml::mobile-android`` holds the Android signing key, in the
  non-gated environment ``android-candidate`` (dev only, no reviewers; no
  backup of the key). ``check_android_signing_secrets`` sees only whether each
  value is set; ``build_android_apk`` runs ``--build-only`` with no key;
  ``sign_android_apk`` alone holds the two ``ANDROID_KEYSTORE_*`` secrets, the
  ``ANDROID_KEY_ALIAS`` variable and the pinned certificate SHA-256 and runs
  ``--sign-staged``; the ``always()`` step ``cleanup_android_signing`` deletes
  the key directory. No other job may name an Android secret, use the
  environment or sign staged. Shape checks: ``policy/test_android_signing.py``.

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
- Workflow and repository boundaries: no workflow invokes ``sign_bundle.py``,
  ``stapler``, ``altool`` or non-ad-hoc ``codesign --sign``, or sets the
  test-only tool path. ``package-clients.yml`` invokes the package script
  (``desktop-macos`` ad hoc, ``desktop-macos-signed`` formal). The staging
  acceptance job ``macos-desktop-login`` builds an ad hoc DMG. Only the formal
  job may pass ``--developer-id``. Its provisioning step alone may reference
  Apple secrets (in its ``env``), create and populate the keychain, and store
  the notary profile. Its cleanup step may only restore the list and delete
  the keychain. No other workflow or step may mutate Apple keychains.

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
The real control points are outside the repository: the owner-approved GitHub
``release-signing`` environment holding the secrets, deployment restricted to
``dev``, and branch protection on ``dev``.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from scripts.ci.probe_dirs import is_probe_path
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
SIGNING_WORKFLOW = "package-clients.yml"
SIGNING_JOB = "desktop-macos-signed"
CANDIDATE_MACOS_JOB = "desktop-macos"
PACKAGE_SCRIPT_JOBS = frozenset({
    (SIGNING_WORKFLOW, SIGNING_JOB),
    (SIGNING_WORKFLOW, CANDIDATE_MACOS_JOB),
    ("staging-acceptance.yml", "macos-desktop-login"),
})
PACKAGE_SCRIPT_WORKFLOWS = frozenset(name for name, _ in PACKAGE_SCRIPT_JOBS)
SIGNING_SECRET_NAMES = (
    "MACOS_DEVELOPER_ID_P12_BASE64",
    "MACOS_DEVELOPER_ID_P12_PASSWORD",
    "APPLE_NOTARY_API_KEY_P8_BASE64",
    "APPLE_NOTARY_API_KEY_ID",
    "APPLE_NOTARY_API_ISSUER_ID",
)
SIGNING_SECRET_ENV = {name: "${{ secrets." + name + " }}" for name in SIGNING_SECRET_NAMES}
APP_STORE_WORKFLOW = "testflight.yml"
APP_STORE_JOB = "upload"
APP_STORE_CHECK_STEP = "check_app_store_secrets"
APP_STORE_BUILD_STEP = "build_app_store_archive"
APP_STORE_PREPARE_STEP = "prepare_app_store_credentials"
APP_STORE_UPLOAD_STEP = "upload_to_testflight"
APP_STORE_CLEANUP_STEP = "cleanup_app_store_credentials"
APP_STORE_VERIFY_STEP = "verify_signing_certificate"
APP_STORE_TESTERS_STEP = "add_build_to_testers"
APP_STORE_CERT_SECRET_NAMES = ("IOS_DIST_CERT_P12_BASE64", "IOS_DIST_CERT_PASSWORD", "IOS_APPSTORE_PROFILE_BASE64")
APP_STORE_KEY_SECRET_NAMES = ("ASC_API_KEY_P8_BASE64", "ASC_API_KEY_ID", "ASC_API_ISSUER_ID")
APP_STORE_SECRET_NAMES = (*APP_STORE_CERT_SECRET_NAMES, *APP_STORE_KEY_SECRET_NAMES)
APP_STORE_STEP_ENVS = {
    APP_STORE_CHECK_STEP: {
        **{f"HAS_{name}": "${{ secrets." + name + " != '' }}" for name in APP_STORE_SECRET_NAMES},
        "HAS_TEAM_ID": "${{ vars.APPLE_TEAM_ID != '' }}",
        "HAS_PROFILE_NAME": "${{ vars.IOS_APPSTORE_PROFILE_NAME != '' }}",
    },
    APP_STORE_BUILD_STEP: {
        "MOBE_IOS_MARKETING_VERSION": "${{ needs.admit.outputs.marketing_version }}",
        "MOBE_IOS_BUILD_NUMBER": "${{ github.run_number }}.${{ github.run_attempt }}",
        "MOBE_IOS_TEAM_ID": "${{ vars.APPLE_TEAM_ID }}",
        "MOBE_IOS_PROFILE_NAME": "${{ vars.IOS_APPSTORE_PROFILE_NAME }}",
    },
    APP_STORE_PREPARE_STEP: {
        **{name: "${{ secrets." + name + " }}" for name in APP_STORE_CERT_SECRET_NAMES},
        "TEAM_ID": "${{ vars.APPLE_TEAM_ID }}",
    },
    APP_STORE_UPLOAD_STEP: {name: "${{ secrets." + name + " }}" for name in APP_STORE_KEY_SECRET_NAMES},
    APP_STORE_TESTERS_STEP: {
        **{name: "${{ secrets." + name + " }}" for name in APP_STORE_KEY_SECRET_NAMES},
        "MARKETING_VERSION": "${{ needs.admit.outputs.marketing_version }}",
        "BUILD_NUMBER": "${{ github.run_number }}.${{ github.run_attempt }}",
        "TESTFLIGHT_GROUP": "${{ vars.IOS_TESTFLIGHT_GROUP }}",
    },
}
APP_STORE_PREPARE_COMMANDS = frozenset({
    "security import", "create-keychain", "unlock-keychain", "set-keychain-settings",
    "list-keychains -d user -s", "set-key-partition-list",
})
APP_STORE_UPLOAD_TOKENS = ("-exportArchive", "-authenticationKey", "ASC_API_")
APP_STORE_CLOUD_SIGNING = "-allowProvisioningUpdates"
APP_STORE_PACKAGE = "package-ios-app.sh app-store"
APP_STORE_ARCHIVE_CHECK_JOB = ("mobile-guard.yml", "package-ios-unsigned")
APP_STORE_STEP_TOKENS = {
    APP_STORE_CHECK_STEP: frozenset({"ASC_API_"}),
    APP_STORE_BUILD_STEP: frozenset({APP_STORE_PACKAGE}),
    APP_STORE_UPLOAD_STEP: frozenset(APP_STORE_UPLOAD_TOKENS),
    APP_STORE_TESTERS_STEP: frozenset({"ASC_API_"}),
}
ANDROID_JOB = "mobile-android"
ANDROID_ENVIRONMENT = "android-candidate"
ANDROID_RUNNER = "ubuntu-24.04"
ANDROID_GUARD = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && needs.admit.outputs.run_android == 'true'"
ANDROID_CHECK_STEP = "check_android_signing_secrets"
ANDROID_BUILD_STEP = "build_android_apk"
ANDROID_SIGN_STEP = "sign_android_apk"
ANDROID_CLEANUP_STEP = "cleanup_android_signing"
ANDROID_CERT_SHA256 = "8d6254deb4775d8b0d24551b717ab22e3f6105ca39b7ee36f24b4d4ae52bc0cc"
ANDROID_SECRET_NAMES = ("ANDROID_KEYSTORE_BASE64", "ANDROID_KEYSTORE_PASSWORD")
ANDROID_STEP_ENVS = {
    ANDROID_CHECK_STEP: {
        **{f"HAS_{name}": "${{ secrets." + name + " != '' }}" for name in ANDROID_SECRET_NAMES},
        "HAS_ANDROID_KEY_ALIAS": "${{ vars.ANDROID_KEY_ALIAS != '' }}",
    },
    ANDROID_SIGN_STEP: {
        **{name: "${{ secrets." + name + " }}" for name in ANDROID_SECRET_NAMES},
        "MOBE_ANDROID_KEY_ALIAS": "${{ vars.ANDROID_KEY_ALIAS }}",
        "MOBE_ANDROID_CERT_SHA256": ANDROID_CERT_SHA256,
    },
}
ANDROID_STEP_ORDER = [ANDROID_CHECK_STEP, ANDROID_BUILD_STEP, ANDROID_SIGN_STEP, ANDROID_CLEANUP_STEP]
ANDROID_SIGN_SHAPE = (
    "umask 077", "export -n ANDROID_KEYSTORE_BASE64 ANDROID_KEYSTORE_PASSWORD", 'chmod 600 "$keystore"',
    'trap \'rm -f "$keystore"\' EXIT', "base64 -d", "bash scripts/build/package-android-apk.sh --sign-staged arm64",
)
ANDROID_KEY_DIR = '"$RUNNER_TEMP/mobe-android-signing"'
ANDROID_KEY_REFERENCE = re.compile(r"""\b(?:secrets|vars)\s*(?:\.\s*|\[\s*['"])ANDROID_""", re.I)
ANDROID_SIGN_SWITCH = "--sign-staged"
PREPARE_CREDENTIALS = "prepare_signing_credentials"
CLEANUP_CREDENTIALS = "cleanup_signing_credentials"
SIGNING_NOTARY_PROFILE = "mobe-notary"
SIGNING_TEAM_ID = "X477ZWLC8H"
PREPARE_COMMANDS = frozenset({
    "security import", "create-keychain", "unlock-keychain", "set-keychain-settings",
    "list-keychains -d user -s", "set-key-partition-list", "notarytool store-credentials",
})
CLEANUP_COMMANDS = frozenset({"list-keychains -d user -s", "delete-keychain"})
DELETED_WORKFLOWS = ("shell-macos-candidate", "shell-macos-signed")
SECRET_REFERENCE = re.compile(r"secrets\.([A-Za-z0-9_]+)")
APPLE_SECRET = re.compile(r"""\bsecrets\s*(?:\.\s*|\[\s*['"])[a-z0-9_]*(?:APPLE|P12|PFX|P8|ASC_|APP_?STORE|PASSWORD|CERTIFICATE|NOTAR|KEYCHAIN|SIGNING|IDENTITY|DEVELOPER)[a-z0-9_]*""", re.I)
SCAN_ROOTS = (".github", ".github", ".agents", ".claude", "scripts", "packaging", "clients")
CODE_SUFFIXES = {".sh", ".py", ".yml", ".yaml", ".mjs", ".js", ".ps1", ".json", ".toml"}
KEY_MATERIAL = re.compile(r"\.(p12|pfx|cer|der|p8|key|mobileprovision|provisionprofile|keychain|keychain-db)$", re.I)
FORBIDDEN_IN_WORKFLOWS = (
    "APPLE_", "stapler", "altool", "keychain-profile", "sign_release", "sign_keychain", "import-certificate",
    *APP_STORE_UPLOAD_TOKENS, APP_STORE_CLOUD_SIGNING, APP_STORE_PACKAGE,
)
SECURITY_IMPORT = re.compile(r"\b(?:security(?:\s+-[a-z]+)*|run_security)\s+import\b")
NOTARY_TOOL = re.compile(r"\bnotarytool(?:\s+store-credentials\b)?")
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
    "create-keychain",
    "unlock-keychain",
    "lock-keychain",
    "set-keychain-settings",
    "set-keychain-password",
    "set-key-partition-list",
    "set-generic-password-partition-list",
    "set-internet-password-partition-list",
    "add-generic-password",
    "add-internet-password",
    "add-certificates",
    "add-trusted-cert",
    "delete-keychain",
    "delete-identity",
    "delete-certificate",
)
ENTRY_POINT = re.compile(r"package-macos-shell|sign_bundle\.py|--developer-id")
_SHELL_TESTS = "tests/tooling/release/shell/"
ENTRY_POINT_NAMERS = {
    ".github/workflows/staging-acceptance.yml": "macos-desktop-login builds an ad hoc DMG for local acceptance only",
    ".github/workflows/package-clients.yml": "owner option B: desktop-macos (ad hoc) and desktop-macos-signed (--developer-id behind release-signing); never calls sign_bundle.py directly",
    "scripts/build/package-macos-shell.sh": "the package script itself (its usage text and the sign stages)",
    "scripts/build/macos-package/signed-collect.sh": "the package script's signed collection, sourced by it (BUILD-INFO.txt names the switch)",
    "scripts/ci/wheel_source_remote.py": "docstring: the signed run uses it for BUILD-INFO.txt; it calls nothing",
    "packaging/clients/stage_runtime.py": "docstring: sign_bundle.py reuses its manifest function",
    "packaging/clients/signing/archives.py": "failure message naming sign_bundle.py",
    "scripts/verify/mobe_rename_allowlist.json": "data: the rename's whitelist lists the package script as a file that keeps an old name; it calls nothing",
    "tests/tooling/ci/tailcat_wheel/test_wheel_builds_record_public_remote.py": "test: the script counts as a wheel build step",
    "tests/tooling/build/test_client_version_source.py": "test (owner ruling 2026-12-20): the script must inject VERSION through --config; it calls nothing",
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


def _command_hits(text: str) -> set[str]:
    text = re.sub(r"\\\r?\n[ \t]*", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    hits = {cmd for cmd in FORBIDDEN_KEYCHAIN_COMMANDS if re.search(rf"(?<![\w-]){re.escape(cmd)}\b", text)}
    if SECURITY_IMPORT.search(text):
        hits.add("security import")
    hits.update(NOTARY_TOOL.findall(text))
    return hits


def _step_signing_offenders(
    step: dict[str, Any], where: str, *, signing: bool = False, app_store: bool = False, tokens: frozenset[str] = frozenset(),
) -> list[str]:
    step_id = step.get("id")
    prepare = signing and step_id == PREPARE_CREDENTIALS
    cleanup = signing and step_id == CLEANUP_CREDENTIALS
    if app_store:
        return _app_store_step_offenders(step, where)
    env = step.get("env") or {}
    body = {key: value for key, value in step.items() if key != "env"} if prepare else step
    offenders = _unprivileged_signing_offenders(
        body, where, allowed=PREPARE_COMMANDS if prepare else CLEANUP_COMMANDS if cleanup else frozenset(), prepare=prepare, tokens=tokens,
    )
    run = str(step.get("run") or "")
    if prepare:
        if env != SIGNING_SECRET_ENV:
            offenders.append(f"{where}: expected the five signing secrets only in provisioning env")
        if not PREPARE_COMMANDS <= _command_hits(run) or "-T /usr/bin/codesign" not in run or re.search(r"(?:^|\s)-A\b", run):
            offenders.append(f"{where}: provisioning must install credentials without allow-all access")
        if re.search(r"\b(?:set\s+-[^\s]*x|set\s+-o\s+xtrace|bash\s+-[^\s]*x)\b", run):
            offenders.append(f"{where}: provisioning cannot trace commands")
    if cleanup and (step.get("if") != "always()" or not CLEANUP_COMMANDS <= _command_hits(run)):
        offenders.append(f"{where}: cleanup must always restore the search list and delete the keychain")
    return offenders


def _app_store_step_offenders(step: dict[str, Any], where: str) -> list[str]:
    step_id = step.get("id")
    expected_env = APP_STORE_STEP_ENVS.get(step_id)
    body = {key: value for key, value in step.items() if key != "env"} if expected_env else step
    allowed = APP_STORE_PREPARE_COMMANDS if step_id == APP_STORE_PREPARE_STEP else CLEANUP_COMMANDS if step_id == APP_STORE_CLEANUP_STEP else frozenset()
    tokens = APP_STORE_STEP_TOKENS.get(step_id, frozenset())
    offenders = _unprivileged_signing_offenders(body, where, allowed=allowed, tokens=tokens)
    run = str(step.get("run") or "")
    if expected_env and (step.get("env") or {}) != expected_env:
        offenders.append(f"{where}: expected exactly the registered App Store env in {step_id}")
    if step_id == APP_STORE_PREPARE_STEP:
        if not APP_STORE_PREPARE_COMMANDS <= _command_hits(run) or "-T /usr/bin/codesign" not in run or re.search(r"(?:^|\s)-A\b", run):
            offenders.append(f"{where}: provisioning must install the certificate without allow-all access")
    if step_id in (APP_STORE_PREPARE_STEP, APP_STORE_UPLOAD_STEP, APP_STORE_TESTERS_STEP) and re.search(r"\b(?:set\s+-[^\s]*x|set\s+-o\s+xtrace|bash\s+-[^\s]*x)\b", run):
        offenders.append(f"{where}: credential steps cannot trace commands")
    if step_id == APP_STORE_CLEANUP_STEP and (step.get("if") != "always()" or not CLEANUP_COMMANDS <= _command_hits(run)):
        offenders.append(f"{where}: cleanup must always restore the search list and delete the keychain")
    return offenders


def _unprivileged_signing_offenders(
    value: Any, where: str, *, allowed: frozenset[str] = frozenset(), prepare: bool = False, tokens: frozenset[str] = frozenset(),
) -> list[str]:
    offenders: list[str] = []
    for text in _strings_of(value):
        if APPLE_SECRET.search(text):
            offenders.append(f"{where}: Apple/keychain secrets are allowed only in provisioning env")
        for forbidden in FORBIDDEN_IN_WORKFLOWS:
            if forbidden in text and not (prepare and forbidden == "APPLE_") and forbidden not in tokens:
                offenders.append(f"{where}: forbidden signing reference {forbidden!r}")
        for cmd in sorted(_command_hits(text) - allowed):
            offenders.append(f"{where}: forbidden keychain command {cmd!r}")
    return offenders


def _android_job_offenders(job: dict[str, Any], where: str) -> list[str]:
    offenders: list[str] = []
    if job.get("environment") != ANDROID_ENVIRONMENT or job.get("runs-on") != ANDROID_RUNNER:
        offenders.append(f"{where}: must run on {ANDROID_RUNNER} in environment {ANDROID_ENVIRONMENT}")
    if " ".join(str(job.get("if", "")).split()) != ANDROID_GUARD:
        offenders.append(f"{where}: must keep the dev dispatch guard {ANDROID_GUARD!r}")
    steps = [step for step in job.get("steps") or [] if isinstance(step, dict)]
    if [step.get("id") for step in steps if step.get("id")] != ANDROID_STEP_ORDER:
        offenders.append(f"{where}: expected the check, build, sign and cleanup steps once each, in order")
    for step in steps:
        step_id = step.get("id")
        run = str(step.get("run") or "")
        expected_env = ANDROID_STEP_ENVS.get(step_id)
        if expected_env is not None and (step.get("env") or {}) != expected_env:
            offenders.append(f"{where}: expected exactly the registered Android env in {step_id}")
        body = {key: value for key, value in step.items() if key != "env"} if expected_env is not None else step
        if any(ANDROID_KEY_REFERENCE.search(text) for text in _strings_of(body)):
            offenders.append(f"{where}: Android secrets and variables are allowed only in the registered step env")
        if (ANDROID_SIGN_SWITCH in run) != (step_id == ANDROID_SIGN_STEP):
            offenders.append(f"{where}: {ANDROID_SIGN_SWITCH} runs only in {ANDROID_SIGN_STEP}")
        if re.search(r"\b(?:set\s+-[^\s]*x|set\s+-o\s+xtrace|bash\s+-[^\s]*x)\b", run):
            offenders.append(f"{where}: Android steps cannot trace commands")
    by_id = {step.get("id"): step for step in steps if step.get("id")}
    build = str((by_id.get(ANDROID_BUILD_STEP) or {}).get("run") or "")
    if "package-android-apk.sh --build-only arm64" not in build or "MOBE_ANDROID_KEYSTORE" in build or "MOBE_ANDROID_STORE_PASS" in build:
        offenders.append(f"{where}: {ANDROID_BUILD_STEP} must build with --build-only and no key")
    sign = str((by_id.get(ANDROID_SIGN_STEP) or {}).get("run") or "")
    if not all(needle in sign for needle in ANDROID_SIGN_SHAPE) or f"dir={ANDROID_KEY_DIR}" not in sign:
        offenders.append(f"{where}: {ANDROID_SIGN_STEP} must decode a mode-600 key under {ANDROID_KEY_DIR} and remove it on exit")
    cleanup = by_id.get(ANDROID_CLEANUP_STEP) or {}
    if cleanup.get("if") != "always()" or str(cleanup.get("run") or "").strip() != f"rm -rf {ANDROID_KEY_DIR}":
        offenders.append(f"{where}: {ANDROID_CLEANUP_STEP} must always delete {ANDROID_KEY_DIR}")
    return offenders


def _signing_job_shape_offenders(workflow_name: str, job_name: str, job: dict[str, Any]) -> list[str]:
    offenders: list[str] = []
    job_env = job.get("env") or {}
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
        with_block = step.get("with") or {}
        if uses.startswith("actions/cache@"):
            offenders.append(f"{workflow_name}::{job_name}: actions/cache is forbidden in signing job")
        if uses.startswith("astral-sh/setup-uv@") and with_block.get("enable-cache") is not False:
            offenders.append(f"{workflow_name}::{job_name}: setup-uv must set enable-cache: false")
        if uses.startswith("actions/setup-go@") and with_block.get("cache") is not False:
            offenders.append(f"{workflow_name}::{job_name}: setup-go must set cache: false")
        if uses.startswith("actions/setup-node@") and with_block.get("package-manager-cache") is not False:
            offenders.append(f"{workflow_name}::{job_name}: setup-node must set package-manager-cache: false")
    for step_id in (PREPARE_CREDENTIALS, CLEANUP_CREDENTIALS):
        if sum(step.get("id") == step_id for step in steps) != 1:
            offenders.append(f"{workflow_name}::{job_name}: expected exactly one {step_id} step")
    return offenders


def signing_workflow_offenders(document: dict[str, Any], workflow_name: str) -> list[str]:
    offenders = [finding.message for finding in gate_scope_policy.signing_runner_offenders(document, workflow_name)]
    jobs = document.get("jobs") or {}
    top_level = {key: value for key, value in document.items() if key != "jobs"}
    offenders.extend(_unprivileged_signing_offenders(top_level, workflow_name))
    for text in _strings_of(top_level):
        if "sign_bundle" in text or SWITCH in text:
            offenders.append(f"{workflow_name}: top-level names signing entry point in {text!r}")
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        is_signing_job = (workflow_name, job_name) == (SIGNING_WORKFLOW, SIGNING_JOB)
        is_app_store_job = (workflow_name, job_name) == (APP_STORE_WORKFLOW, APP_STORE_JOB)
        is_android_job = (workflow_name, job_name) == (SIGNING_WORKFLOW, ANDROID_JOB)
        where = f"{workflow_name}::{job_name}"
        if is_android_job:
            offenders.extend(_android_job_offenders(job, where))
        else:
            if job.get("environment") == ANDROID_ENVIRONMENT or (isinstance(job.get("environment"), dict) and job["environment"].get("name") == ANDROID_ENVIRONMENT):
                offenders.append(f"{where}: only {SIGNING_WORKFLOW}::{ANDROID_JOB} may use {ANDROID_ENVIRONMENT}")
            if any(ANDROID_KEY_REFERENCE.search(text) or ANDROID_SIGN_SWITCH in text for text in _strings_of(job)):
                offenders.append(f"{where}: Android signing is allowed only in {SIGNING_WORKFLOW}::{ANDROID_JOB}")
        non_steps = {key: value for key, value in job.items() if key != "steps"}
        offenders.extend(_unprivileged_signing_offenders(non_steps, where))
        for idx, step in enumerate(job.get("steps") or []):
            if isinstance(step, dict):
                if is_android_job and step.get("id") in ANDROID_STEP_ENVS:
                    step = {key: value for key, value in step.items() if key != "env"}
                offenders.extend(_step_signing_offenders(
                    step, f"{where} step[{idx}]", signing=is_signing_job, app_store=is_app_store_job,
                    tokens=frozenset({APP_STORE_PACKAGE}) if (workflow_name, job_name) == APP_STORE_ARCHIVE_CHECK_JOB else frozenset(),
                ))
        if is_app_store_job:
            step_ids = [step.get("id") for step in job.get("steps") or [] if isinstance(step, dict) and step.get("id")]
            if step_ids != [APP_STORE_CHECK_STEP, APP_STORE_BUILD_STEP, APP_STORE_PREPARE_STEP, APP_STORE_VERIFY_STEP, APP_STORE_UPLOAD_STEP,
                            APP_STORE_TESTERS_STEP, APP_STORE_CLEANUP_STEP]:
                offenders.append(f"{where}: expected the check, build, prepare, verify, upload, testers and cleanup steps once each, in order: {step_ids}")
        for text in _strings_of(job):
            if "sign_bundle" in text:
                offenders.append(f"{workflow_name}::{job_name}: direct sign_bundle reference is forbidden")
            if SWITCH in text and not is_signing_job:
                offenders.append(f"{workflow_name}::{job_name}: {SWITCH} is allowed only in {SIGNING_WORKFLOW}::{SIGNING_JOB}")
            if "package-macos-shell" in text and (workflow_name, job_name) not in PACKAGE_SCRIPT_JOBS:
                offenders.append(f"{workflow_name}::{job_name}: unregistered macOS package job")
        if is_signing_job:
            offenders.extend(_signing_job_shape_offenders(workflow_name, job_name, job))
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
    namers = {name for name in listed.stdout.splitlines() if not is_probe_path(name) and _names_an_entry_point(ROOT / name)}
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
    assert APPLE_SECRET.search("${{ secrets.ASC_API_KEY_P8_BASE64 }}") and APPLE_SECRET.search("secrets['APPSTORE_KEY']")
    expected_secrets = {SIGNING_WORKFLOW: (*SIGNING_SECRET_NAMES, "ANDROID_KEYSTORE_PASSWORD", "ANDROID_KEYSTORE_PASSWORD"), APP_STORE_WORKFLOW: APP_STORE_SECRET_NAMES * 2 + APP_STORE_KEY_SECRET_NAMES}
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if path.parent == WORKFLOW_DIRS[0] and path.name in expected_secrets:
            matches = [match.group(0) for match in APPLE_SECRET.finditer(text)]
            assert sorted(matches) == sorted(f"secrets.{name}" for name in expected_secrets[path.name]), matches
            assert signing_workflow_offenders(_load_workflow(path.name), path.name) == []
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
    for path in [PACKAGE_SCRIPT, SIGNED_COLLECT, *signing]:
        for line in _code_lines(path):
            hits = _command_hits(line) - {"notarytool"}
            assert not hits, f"{path.name}: {sorted(hits)}"
    assert signing_workflow_offenders(_load_workflow(SIGNING_WORKFLOW), SIGNING_WORKFLOW) == []
    text = "".join(path.read_text(encoding="utf-8") for path in signing)
    assert re.findall(r'"security", "([a-z-]+)"', text) == ["find-identity"]
    assert set(re.findall(r'"notarytool", "([a-z-]+)"', text)) == {"history", "submit", "wait", "log"}


def test_the_retired_signing_helpers_stay_gone() -> None:
    assert not (PACKAGING / "sign_keychain.py").exists()
    assert not (PACKAGING / "sign_release.py").exists()


def test_formal_signing_provisions_credentials_on_the_hosted_runner() -> None:
    job = _load_workflow(SIGNING_WORKFLOW)["jobs"][SIGNING_JOB]
    assert job["runs-on"] == "macos-15"
    provision, = [step for step in job["steps"] if step.get("id") == "prepare_signing_credentials"]
    assert provision["env"] == SIGNING_SECRET_ENV
    cleanup, = [step for step in job["steps"] if step.get("id") == "cleanup_signing_credentials"]
    assert cleanup["if"] == "always()"


def test_staging_packaging_is_ad_hoc_and_scoped_to_desktop_login() -> None:
    name = "staging-acceptance.yml"
    workflow = _load_workflow(name)
    assert signing_workflow_offenders(workflow, name) == []
    job = workflow["jobs"]["macos-desktop-login"]
    commands = [step["run"] for step in job["steps"] if "package-macos-shell" in step.get("run", "")]
    assert len(commands) == 1
    assert _packaging_lines_of_text(commands[0]) == [
        'bash scripts/build/package-macos-shell.sh --source-sha "$TARGET_SHA" --out "$RUNNER_TEMP/macos-out"'
    ]
    assert signing_workflow_offenders({"jobs": {"other": job}}, name)
    assert signing_workflow_offenders(workflow, "other.yml")
    job["steps"].append({"run": "bash scripts/build/package-macos-shell.sh --developer-id"})
    assert signing_workflow_offenders(workflow, name)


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
    on_signed["jobs"][SIGNING_JOB]["runs-on"] = ["self-hosted", "macos-15"]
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

    for name, ref in SIGNING_SECRET_ENV.items():
        secret_in_job_env = copy.deepcopy(baseline)
        secret_in_job_env["jobs"][SIGNING_JOB]["env"][name] = ref
        assert signing_workflow_offenders(secret_in_job_env, SIGNING_WORKFLOW) != [], name
        for job in (SIGNING_JOB, CANDIDATE_MACOS_JOB):
            misplaced = copy.deepcopy(baseline)
            misplaced["jobs"][job]["steps"].append({"env": {"BAD": "${{ secrets['" + name + "'] }}"}, "run": "true"})
            assert signing_workflow_offenders(misplaced, SIGNING_WORKFLOW) != [], (job, name)

    for run in (
        "security create-keychain /tmp/k", "security -v import /tmp/cert.p12",
        "security list-keychains -d user -s /tmp/k", "security set-key-partition-list /tmp/k",
        "security delete-keychain /tmp/k", "xcrun notarytool store-credentials p",
    ):
        for job in (SIGNING_JOB, CANDIDATE_MACOS_JOB):
            misplaced = copy.deepcopy(baseline)
            misplaced["jobs"][job]["steps"].append({"run": run})
            assert signing_workflow_offenders(misplaced, SIGNING_WORKFLOW) != [], (job, run)
        assert signing_workflow_offenders({"jobs": {"build": {"steps": [{"run": run}]}}}, "other.yml") != [], run

    privileged_cleanup = copy.deepcopy(baseline)
    cleanup = next(step for step in privileged_cleanup["jobs"][SIGNING_JOB]["steps"] if step.get("id") == CLEANUP_CREDENTIALS)
    cleanup["run"] += "\nsecurity import /tmp/cert.p12\n"
    assert signing_workflow_offenders(privileged_cleanup, SIGNING_WORKFLOW) != []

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

    other_job_in_signing_env = copy.deepcopy(baseline)
    other_job_in_signing_env["jobs"][CANDIDATE_MACOS_JOB]["environment"] = "release-signing"
    assert signing_workflow_offenders(other_job_in_signing_env, SIGNING_WORKFLOW) != []
    assert gate_scope_policy.signing_runner_offenders(other_job_in_signing_env, SIGNING_WORKFLOW) != []
