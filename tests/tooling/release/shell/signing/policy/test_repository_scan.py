"""Whole-repository scan for the Apple signing tools (PR #2980 review, item C).

Every tracked file is read, except Markdown (documentation, never executed:
README sections and design notes describe these commands), and in files whose
comments start with ``#`` comment lines are skipped (file-header decision
records name the tools; a ``#!`` line is code, and a file with bytes that are
not UTF-8 is read with replacement characters, review 38872). What counts as a use: ``notarytool``, ``altool``,
``stapler`` or ``spctl`` as a word; a ``security`` subcommand from the list of
``security(1)`` subcommands, in shell or Python argv form; ``codesign`` with
``--sign``/``-s`` and an identity other than ``-`` (shell form) or a Python
argv line naming ``"codesign"`` with ``"--sign"``/``"-s"`` followed by
anything but ``"-"``; and, since TestFlight (owner approved 2026-12-20), the
App Store export and upload switches ``-exportArchive``,
``-allowProvisioningUpdates`` and ``-authenticationKeyPath``/``ID``/``IssuerID``. A file with a use must be listed in EXEMPT with the
reason it may; every listed file must still have a use (no dead entries). New
entries only through review of this file. Exemptions are by file, never by
directory.

A narrower exemption than EXEMPT, by one call and not by file: SPCTL_ASSESS
with the reason in each entry. For a file named there exactly one call is
left out of the scan, the one SPCTL_ASSESS_CALL matches (the tool path opens
the line, and ``--assess`` is the first argument); every other line of the
file is scanned like any other, so a second use of a signing tool in the same
file still fails. An entry whose call is gone, or is no longer the only one
in its file, is dead like a dead EXEMPT entry and must be removed.

What it does NOT catch, stated plainly: a tool name or the switch assembled
at run time (string concatenation, a variable holding ``codesign``, base64)
in any file. Formal signing and temporary credential provisioning are confined
by ``test_signing_only_by_switch.py`` to the signed job in ``package-clients.yml``;
but a new script with an assembled name,
called from a workflow, or such a line inside an exempt file or the package
script, is deliberate misuse and is out of reach of a text scan (KP-100: the
control points are outside the repository).

``uses: ./...`` (a local composite action, whose steps no scan above sees in
the workflow file) is refused in every job that runs on the release Mac
(``release-macos-arm64`` and ``macos-host``, two runner processes of the same
macOS account) and in the hosted formal signing and App Store upload
jobs, job-level ``uses:``
included. Workflows are read from
``.github/workflows`` and, when present, ``.github/workflows`` (PR #2980
re-review, item 3). Not covered: a remote action (``uses: owner/action@ref``)
or a remote reusable workflow on a Mac job runs code that is outside this
repository, and a ``pull_request`` job runs the workflow files of the pull
request's own head.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

from scripts.ci.probe_dirs import is_probe_path
from tests.tooling.release.shell.support import ROOT

SUBCOMMANDS = (
    "add-certificates|add-generic-password|add-internet-password|add-trusted-cert|authorize|authorizationdb|cms|create-keychain|"
    "default-keychain|delete-certificate|delete-generic-password|delete-identity|delete-internet-password|delete-keychain|"
    "dump-keychain|dump-trust-settings|export|find-certificate|find-generic-password|find-identity|find-internet-password|import|"
    "leaks|list-keychains|lock-keychain|login-keychain|remove-trusted-cert|set-generic-password-partition-list|"
    "set-identity-preference|set-internet-password-partition-list|set-key-partition-list|set-keychain-password|"
    "set-keychain-settings|show-keychain-info|smartcard|trust-settings-export|trust-settings-import|unlock-keychain|"
    "user-trust-settings-enable|verify-cert"
)
APPLE_TOOL = re.compile(r"\b(notarytool|altool|stapler|spctl)\b")
SECURITY = re.compile(r"(?<![\w.-])security\b[\"',\s]+(?:-[a-z]\b[\"',\s]+)*(" + SUBCOMMANDS + r")\b")
CODESIGN_SHELL = re.compile(r"codesign\b[^\n]*?(?:--sign|\s-s)(?:=|\s+)(\"[^\"]*\"|'[^']*'|\S+)")
APP_STORE_SWITCH = re.compile(r"(?<![\w-])-(?:exportArchive|allowProvisioningUpdates|authenticationKey(?:Path|ID|IssuerID))\b")
CODESIGN_ARGV = re.compile(r"[\"']codesign[\"'][^\n]*[\"'](?:--sign|-s)[\"']\s*,\s*+(?![\"']-[\"'])")
HASH_COMMENTS = {".sh", ".bash", ".py", ".yml", ".yaml", ".toml", ".ps1", ""}
MAC_LABELS = {"release-macos-arm64", "macos-host"}
HOSTED_SIGNING_JOBS = {("package-clients.yml", "desktop-macos-signed"), ("testflight.yml", "upload")}

EXEMPT = {
    ".github/workflows/testflight.yml": "TestFlight (owner option B, 2026-12-20): the upload job provisions and deletes a temporary keychain and the App Store profile and runs xcodebuild -exportArchive; per-step boundaries enforced by test_signing_only_by_switch.py and test_app_store_upload.py",
    "tests/tooling/release/shell/signing/policy/test_app_store_upload.py": "policy test: the App Store upload job's shape and its mutations",
    ".github/workflows/package-clients.yml": "owner option B: hosted signed job provisions and deletes a temporary keychain; per-step boundaries enforced by test_signing_only_by_switch.py",
    "packaging/clients/sign_bundle.py": "the Developer ID signing tool: the one place that signs, notarizes, staples and assesses",
    "packaging/clients/signing/modes.py": "sign_bundle's --check-only / --verify-only (test signature, notary history, final checks)",
    "packaging/clients/signing/notary.py": "sign_bundle's notarization (submit, history poll for the id, wait, log)",
    "scripts/build/setup-macos-signing-identity.sh": "owner-run identity setup, never in a workflow (test_identity_setup_policy.py)",
    "scripts/build/import-app-dev-id.sh": "owner-run guide driving the identity setup, never in a workflow (test_identity_setup_policy.py)",
    "tests/tooling/release/shell/candidate/test_package_script.py": "test: lists the tool names the ad-hoc script must not contain",
    "tests/tooling/release/shell/candidate/test_package_script_run.py": "test: asserts no notary call in the ad-hoc run",
    "tests/tooling/release/shell/signing/bundle/bundle_fakes.py": "test: fake codesign/xcrun/spctl for sign_bundle",
    "tests/tooling/release/shell/signing/bundle/test_sign_bundle_audit.py": "test of sign_bundle against the fakes",
    "tests/tooling/release/shell/signing/bundle/test_sign_bundle_flow.py": "test of sign_bundle against the fakes",
    "tests/tooling/release/shell/signing/bundle/test_sign_bundle_modes.py": "test of sign_bundle's modes against the fakes",
    "tests/tooling/release/shell/signing/bundle/test_sign_bundle_refusals.py": "test of sign_bundle's refusals against the fakes",
    "tests/tooling/release/shell/signing/conftest.py": "test fixture: removes the throw-away keychains of the Darwin identity tests",
    "tests/tooling/release/shell/signing/identity_fakes.py": "test: fakes for the identity setup scripts",
    "tests/tooling/release/shell/signing/test_identity_setup_behaviour.py": "test of the identity setup scripts against fakes",
    "tests/tooling/release/shell/signing/test_identity_setup_macos.py": "Darwin test of the identity setup with throw-away keychains",
    "tests/tooling/release/shell/signing/test_identity_setup_policy.py": "policy test: lists the keychain commands the setup may use",
    "tests/tooling/release/shell/signing/test_signing_only_by_switch.py": "policy test: lists the forbidden commands",
    "tests/tooling/release/shell/signing/wizard/test_wizard_flow.py": "test of the identity guide against fakes",
    "tests/tooling/release/shell/signing/wizard/test_wizard_macos.py": "Darwin test of the identity guide with throw-away keychains",
    "tests/tooling/release/shell/signing/policy/test_repository_scan.py": "this test: the patterns and their controls",
    "tests/tooling/release/shell/signing/hardening/test_defence_in_depth.py": "test of sign_bundle's individual checks against the fakes",
    "tests/tooling/release/shell/signing/hardening/test_notary_evidence.py": "test of sign_bundle's notary evidence against the fakes",
    "tests/tooling/release/shell/signing/hardening/test_final_copy.py": "test of --verify-only --extract-to against the fakes",
}

SPCTL_ASSESS = {
    "clients/native/launcher/src/app_update/system.rs": "launch-time app update: Gatekeeper assesses the verified copy before it replaces the application (checking only, no signing, key or keychain; approved by t1rd 2026-12-22)",
}

SPCTL_ASSESS_CALL = re.compile(
    r'^(?P<base>[ \t]*)checked\(\n'
    r'(?P=base)(?P<indent>[ \t]+)(?P<tool>"/usr/sbin/spctl",)\n'
    r'(?P=base)(?P=indent)&\[arg\("--assess"\), arg\("--type"\), arg\("execute"\), path\],\n'
    r'(?P=base)(?P=indent)deadline,\n'
    r'(?P=base)(?P=indent)Reason::Gatekeeper,\n'
    r'(?P=base)\)\?;$',
    re.MULTILINE,
)
WITHOUT_TOOL = '"/usr/bin/true",'


def without_spctl_assess(name: str, text: str) -> str:
    """``text`` without its one allowed ``spctl --assess`` call, when ``name`` is listed.

    Only the tool path is replaced; the rest of the call stays
    and is scanned. When the file is not listed, or the call is not there exactly
    once, ``text`` is returned unchanged and every use in it counts: an allowance
    that cannot be placed with certainty allows nothing."""

    if name not in SPCTL_ASSESS:
        return text
    found = list(SPCTL_ASSESS_CALL.finditer(text))
    if len(found) != 1:
        return text
    start, end = found[0].span("tool")
    return text[:start] + WITHOUT_TOOL + text[end:]


def dead_spctl_assess(texts: dict[str, str]) -> list[str]:
    """The SPCTL_ASSESS entries whose allowed call is gone from their file, or is
    no longer the only one there. Such an entry allows nothing and must be removed."""

    return sorted(
        name
        for name in SPCTL_ASSESS
        if len(SPCTL_ASSESS_CALL.findall(texts.get(name, ""))) != 1
    )


def _tracked() -> list[str]:
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [name for name in listed.stdout.splitlines() if not is_probe_path(name)]


def uses_in(text: str, suffix: str) -> list[str]:
    """The signing-tool uses in ``text`` (comment lines skipped for ``#``-comment suffixes)."""

    found = []
    for line in text.splitlines():
        if suffix in HASH_COMMENTS and line.lstrip().startswith("#") and not line.startswith("#!"):
            continue
        found += [match.group(0) for match in APPLE_TOOL.finditer(line)]
        found += [match.group(0) for match in SECURITY.finditer(line)]
        found += [match.group(0) for match in CODESIGN_SHELL.finditer(line) if match.group(1).strip("\"'") != "-"]
        found += [match.group(0) for match in CODESIGN_ARGV.finditer(line)]
        found += [match.group(0) for match in APP_STORE_SWITCH.finditer(line)]
    return found


def file_uses(path: Path, name: str = "") -> list[str]:
    """The signing-tool uses in one repository file (Markdown, symlinks and non-files have none).

    ``name`` is the path from the repository root; only then can the one allowed
    ``spctl --assess`` call of a SPCTL_ASSESS file be left out."""

    if path.suffix == ".md" or path.is_symlink() or not path.is_file():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    return uses_in(without_spctl_assess(name, text), path.suffix)


def _users() -> dict[str, list[str]]:
    users = {}
    for name in _tracked():
        found = file_uses(ROOT / name, name)
        if found:
            users[name] = found
    return users


def test_a_shebang_line_and_a_file_with_a_stray_byte_are_still_scanned(tmp_path: Path) -> None:
    shebang = tmp_path / "wrap.sh"
    shebang.write_text("#!/usr/bin/xcrun notarytool\n", encoding="utf-8")
    assert file_uses(shebang) == ["notarytool"]
    stray = tmp_path / "stray.sh"
    stray.write_bytes(b"echo \xff\nxcrun notarytool submit x\n")
    assert file_uses(stray) == ["notarytool"]


def test_only_the_listed_files_use_the_signing_tools_and_every_listed_file_still_does() -> None:
    users = _users()
    unlisted = {name: found[:3] for name, found in users.items() if name not in EXEMPT}
    assert unlisted == {}, unlisted
    stale = sorted(name for name in EXEMPT if name not in users)
    assert stale == [], stale
    texts = {name: (ROOT / name).read_text(encoding="utf-8") for name in SPCTL_ASSESS}
    dead = dead_spctl_assess(texts)
    assert dead == [], f"dead SPCTL_ASSESS entries, remove them: {dead}"


SPCTL_FILE = "clients/native/launcher/src/app_update/system.rs"
OTHER_FILE = "clients/native/launcher/src/app_update/state.rs"


def _spctl_text() -> str:
    return (ROOT / SPCTL_FILE).read_text(encoding="utf-8")


def _call(text: str) -> str:
    found = SPCTL_ASSESS_CALL.search(text)
    assert found is not None, "the allowed call is not in the text"
    return found.group(0)


def _uses_of(name: str, text: str) -> list[str]:
    return uses_in(without_spctl_assess(name, text), ".rs")


def test_the_real_file_passes_only_through_its_one_allowed_call() -> None:
    text = _spctl_text()
    assert len(SPCTL_ASSESS_CALL.findall(text)) == 1
    assert SPCTL_FILE in SPCTL_ASSESS and SPCTL_FILE not in EXEMPT
    assert uses_in(text, ".rs") == ["spctl"], "the control: without the allowance the file is caught"
    assert _uses_of(SPCTL_FILE, text) == []


def test_the_allowance_changes_one_line_and_the_rest_of_the_call_is_still_scanned() -> None:
    text = _spctl_text()
    after = without_spctl_assess(SPCTL_FILE, text)
    assert after == text.replace('"/usr/sbin/spctl",', WITHOUT_TOOL, 1), "exactly the tool path of the call is replaced"
    assert '&[arg("--assess"), arg("--type"), arg("execute"), path],' in after, "the arguments of the call stay in the scanned text"
    tampered = text.replace('arg("--type"), arg("execute")', 'arg("--type"), arg("notarytool")')
    assert tampered != text
    assert _uses_of(SPCTL_FILE, tampered) == ["spctl", "notarytool"], "changing the allowed call exposes both tools to the scan"


def test_the_allowance_is_by_call_not_by_file() -> None:
    text = _spctl_text()
    assert without_spctl_assess(OTHER_FILE, text) == text, "an unlisted file is returned unchanged"
    assert _uses_of(OTHER_FILE, text) == ["spctl"]


def test_a_second_spctl_use_in_the_same_file_fails() -> None:
    text = _spctl_text()
    for label, extra, expected in [
        ("a second identical call", "\n" + _call(text) + "\n", ["spctl", "spctl"]),
        ("an isolated path and argument slice", '\n    "/usr/sbin/spctl",\n    &[arg("--assess"), arg("--type"), arg("execute"), path],\n', ["spctl"]),
        ("a second call with the tool path inside the line", '\n    checked("/usr/sbin/spctl", &[arg("--assess"), path], deadline, Reason::Gatekeeper)?;\n', ["spctl"]),
        ("a comment that names the tool", "\n// a note that names spctl\n", ["spctl"]),
        ("the tool path in a string", '\nconst TOOL: &str = "/usr/sbin/spctl";\n', ["spctl"]),
    ]:
        assert _uses_of(SPCTL_FILE, text + extra) == expected, (label, _uses_of(SPCTL_FILE, text + extra))


def test_spctl_with_another_first_argument_fails() -> None:
    for arguments in ["--status", "--disable", "--add", "--enable", "--assess-foo"]:
        text = _spctl_text().replace('&[arg("--assess"),', f'&[arg("{arguments}"),', 1)
        assert text != _spctl_text()
        assert _uses_of(SPCTL_FILE, text) == ["spctl"], arguments


def test_the_assessment_does_not_allow_additional_arguments() -> None:
    text = _spctl_text()
    modified = text.replace('arg("execute"), path],', 'arg("execute"), arg("--unexpected"), path],', 1)
    assert modified != text
    assert _uses_of(SPCTL_FILE, modified) == ["spctl"]
    assert dead_spctl_assess({SPCTL_FILE: modified}) == [SPCTL_FILE]


def test_the_assessment_must_be_passed_to_checked() -> None:
    text = _spctl_text()
    modified = text.replace('checked(\n            "/usr/sbin/spctl",', 'unapproved_helper(\n            "/usr/sbin/spctl",', 1)
    assert modified != text
    assert _uses_of(SPCTL_FILE, modified) == ["spctl"]
    assert dead_spctl_assess({SPCTL_FILE: modified}) == [SPCTL_FILE]


def test_another_signing_tool_in_the_same_file_fails() -> None:
    for extra in [
        '\n    checked("/usr/bin/xcrun", &[arg("notarytool"), arg("submit"), path], deadline, Reason::Gatekeeper)?;\n',
        '\n    checked("/usr/bin/xcrun", &[arg("stapler"), arg("staple"), path], deadline, Reason::Gatekeeper)?;\n',
        '\n    let request = ProcessRequest { command: LaunchCommand::new("/usr/bin/env").with_prefix(["-i", "security", "unlock-keychain"]), ..};\n',
        '\n    checked("/usr/bin/xcodebuild", &[arg("-exportArchive"), path], deadline, Reason::Gatekeeper)?;\n',
    ]:
        own = uses_in(extra, ".rs")
        assert len(own) == 1 and own != ["spctl"], (extra, "the control: the pattern catches this line alone")
        assert uses_in(extra, ".rs") == uses_in(extra.replace('arg("--assess"),', ""), ".rs"), "the control does not depend on --assess"
        assert _uses_of(SPCTL_FILE, _spctl_text() + extra) == own, (extra, "the allowed call is still left out; the other tool is caught")


def test_the_entry_is_dead_when_the_call_is_gone_or_no_longer_unique() -> None:
    text = _spctl_text()
    call = _call(text)
    assert dead_spctl_assess({SPCTL_FILE: text}) == [], "the real file keeps its entry alive"
    for label, changed in [
        ("call removed", text.replace(call, "")),
        ("tool path changed", text.replace(call, call.replace('"/usr/sbin/spctl",', WITHOUT_TOOL))),
        ("first argument changed", text.replace(call, call.replace('&[arg("--assess"),', '&[arg("--status"),'))),
        ("call written on one line", text.replace(call, call.replace('",\n', '", &[').replace('&[&[', '&['))),
        ("a second identical call", text + "\n" + call + "\n"),
        ("file gone", ""),
    ]:
        assert changed != text or label == "a second identical call", label
        assert dead_spctl_assess({SPCTL_FILE: changed}) == [SPCTL_FILE], label
    assert dead_spctl_assess({}) == [SPCTL_FILE]
    inside = text.replace(call, call.replace('    "/usr/sbin/spctl",', '    checked("/usr/sbin/spctl",'))
    assert inside != text
    assert dead_spctl_assess({SPCTL_FILE: inside}) == [SPCTL_FILE], "the tool path must open the line of the allowed call"
    assert _uses_of(SPCTL_FILE, inside) == ["spctl"], "the same call with other text before the tool path is a use"


def test_another_file_with_the_same_call_still_fails(tmp_path: Path) -> None:
    body = 'fn f() {\n' + _call(_spctl_text()) + '\n}\n'
    other = tmp_path / "other.rs"
    other.write_text(body, encoding="utf-8")
    assert file_uses(other, OTHER_FILE) == ["spctl"]
    assert file_uses(other) == ["spctl"]


def test_the_patterns_catch_each_form_and_spare_the_harmless_ones() -> None:
    caught = [
        'xcrun notarytool submit x --keychain-profile p',
        'subprocess.run(["xcrun", "stapler", "staple", app])',
        "spctl --assess --type execute app",
        "security unlock-keychain ~/Library/Keychains/login.keychain-db",
        'tools.must("security", "find-identity", "-v")',
        "security -v import key.p12",
        'codesign --force --sign "Developer ID Application: X" app',
        "codesign -s ABCDEF app",
        'run("codesign", "--force", "--sign", identity, path)',
        "xcodebuild -exportArchive -archivePath a.xcarchive",
        "xcodebuild -exportArchive -allowProvisioningUpdates",
        'xcodebuild -authenticationKeyPath "$p8" -authenticationKeyID k -authenticationKeyIssuerID i',
    ]
    for line in caught:
        assert uses_in(line, ".sh"), line
    spared = [
        "from fastapi.security import HTTPBearer",
        "codesign --force --sign - app",
        'run("codesign", "--force", "--sign", "-", path)',
        "codesign --verify --deep --strict app",
        "the security consequence is accepted",
        '["git", "status", "--short"]',
        "# xcrun notarytool submit in a comment",
        "xcodebuild archive -exportArchived-notes",
        "# xcodebuild -exportArchive in a comment",
    ]
    for line in spared:
        assert not uses_in(line, ".sh"), line
    assert uses_in("# xcrun notarytool", ".json")


def _mac_jobs() -> list[tuple[str, str, dict]]:
    found = []
    directories = (ROOT / ".github" / "workflows", ROOT / ".github" / "workflows")
    for path in sorted(path for directory in directories for pattern in ("*.yml", "*.yaml") for path in directory.glob(pattern)):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for name, job in (document.get("jobs") or {}).items():
            labels = job.get("runs-on", [])
            labels = {labels} if isinstance(labels, str) else set(labels)
            if labels & MAC_LABELS or (path.name, name) in HOSTED_SIGNING_JOBS:
                found.append((path.name, name, job))
    return found


def test_no_job_on_the_release_mac_uses_a_local_action() -> None:
    """Disallow local actions on release Macs and in the hosted signing and upload jobs."""

    assert {(workflow, name) for workflow, name, _ in _mac_jobs()} >= HOSTED_SIGNING_JOBS

    for workflow, name, job in _mac_jobs():
        uses = [str(job.get("uses", ""))] + [str(step.get("uses", "")) for step in job.get("steps") or []]
        local = [item for item in uses if item.startswith(".")]
        assert local == [], f"{workflow}::{name}: {local}"
