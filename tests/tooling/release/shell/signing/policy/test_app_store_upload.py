"""Only testflight.yml::upload may sign for and upload to the App Store (TestFlight, owner approved 2026-12-20).

Owner option B: manual signing with an Apple Distribution certificate and the
App Store profile "mobe CI App Store"; the App Manager API key only
authenticates the upload. The workflow-wide boundaries (secrets, keychain
commands and App Store switches allowed only in their registered steps) live in
``test_signing_only_by_switch.py``; the repository-wide switch scan lives in
``test_repository_scan.py``. This file pins the shape of the one job and shows
with mutations that each boundary rejects a change. Like the other policy
tests, it guards against accidents, not deliberate misuse: the control points
are the approval-gated ``release-signing`` environment and branch protection on
``dev``.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from tests.support.ci_download import gate_scope_policy
from tests.tooling.release.shell.signing import test_signing_only_by_switch as switch
from tests.tooling.release.shell.support import ROOT

WORKFLOW = switch.APP_STORE_WORKFLOW
JOB = switch.APP_STORE_JOB
APP_STORE_SCRIPT = ROOT / "scripts" / "build" / "ios-package" / "app-store.sh"
PACKAGE_SCRIPT = ROOT / "scripts" / "build" / "package-ios-app.sh"
GUIDE = ROOT / "docs" / "guides" / "ios-testflight.md"
IOS_RUNNER = "xcode-27"
IOS_XCODE = "/Applications/Xcode_27.2.app/Contents/Developer"
SDK_CHECK = "scripts/build/ios-package/verify_sdk.py"
UPLOAD_COMMAND = (
    'xcodebuild -exportArchive -archivePath "$RUNNER_TEMP/ios-app-store/Mobe.xcarchive" '
    '-exportOptionsPlist "$RUNNER_TEMP/ios-app-store/ExportOptions.plist" -exportPath "$RUNNER_TEMP/ios-export" '
    '-authenticationKeyPath "$p8" -authenticationKeyID "$ASC_API_KEY_ID" -authenticationKeyIssuerID "$ASC_API_ISSUER_ID"'
)


def _workflow() -> dict[str, Any]:
    return switch._load_workflow(WORKFLOW)


def _triggers(document: dict[Any, Any]) -> dict[str, Any]:
    return document["on"] if "on" in document else document[True]


def _step(job: dict[str, Any], step_id: str) -> dict[str, Any]:
    found = [step for step in job["steps"] if step.get("id") == step_id]
    assert len(found) == 1, step_id
    return found[0]


def _flat(run: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\\\n\s*", " ", run))


def test_the_workflow_is_a_dev_dispatch_with_a_verified_ancestor_ref() -> None:
    workflow = _workflow()
    assert set(_triggers(workflow)) == {"workflow_dispatch"}
    inputs = _triggers(workflow)["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"ref", "track"} and inputs["ref"]["required"] is True and inputs["ref"]["type"] == "string"
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == {"group": "testflight", "cancel-in-progress": False}
    assert set(workflow["jobs"]) == {"admit", JOB}
    admit = workflow["jobs"]["admit"]
    assert admit["if"] == "github.ref == 'refs/heads/dev'" and "environment" not in admit
    assert admit["steps"][0]["with"] == {"fetch-depth": 0, "persist-credentials": False}
    verify = next(step for step in admit["steps"] if step.get("id") == "verify")["run"]
    for needle in ('[[ "$TARGET" =~ ^[0-9a-f]{40}$ ]] || exit 1', 'git merge-base --is-ancestor "$TARGET" "$GITHUB_SHA" || exit 1',
                   'git show "$TARGET:VERSION"', "printf 'marketing_version=%s\\n' \"${BASH_REMATCH[1]}\""):
        assert needle in verify, needle
    assert "secrets" not in str(admit)


def test_the_upload_job_is_the_registered_hosted_release_signing_job() -> None:
    workflow = _workflow()
    job = workflow["jobs"][JOB]
    assert (WORKFLOW, JOB) in gate_scope_policy.SIGNING_RUNNER_GUARDS
    assert job["needs"] == "admit" and job["environment"] == gate_scope_policy.SIGNING_ENVIRONMENT_EXPRESSION
    assert job["runs-on"] == IOS_RUNNER
    assert job["if"] == gate_scope_policy.APP_STORE_UPLOAD_GUARD
    assert job["env"]["DEVELOPER_DIR"] == IOS_XCODE
    assert job["env"]["PROFILE_NAME"] == "${{ vars.IOS_APPSTORE_PROFILE_NAME }}"
    assert "permissions" not in job and "continue-on-error" not in str(job)
    assert gate_scope_policy.signing_runner_offenders(workflow, WORKFLOW) == []
    assert switch.signing_workflow_offenders(workflow, WORKFLOW) == []
    for step in job["steps"]:
        with_block = step.get("with") or {}
        if step.get("uses", "").startswith("actions/checkout@"):
            assert with_block["persist-credentials"] is False
        for key in ("enable-cache", "cache", "package-manager-cache"):
            assert with_block.get(key, False) is False, (step.get("uses"), key)
    uses = [step["uses"] for step in job["steps"] if "uses" in step]
    assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", item) for item in uses), uses
    assert not any(item.startswith(("actions/upload-artifact@", "actions/cache@", ".")) for item in uses)


def test_the_testflight_archive_sdk_is_checked_before_any_credentials_are_imported() -> None:
    job = _workflow()["jobs"][JOB]
    build = _step(job, switch.APP_STORE_BUILD_STEP)
    check = _step(job, switch.APP_STORE_SDK_STEP)
    assert job["steps"].index(build) < job["steps"].index(check) < job["steps"].index(_step(job, switch.APP_STORE_PREPARE_STEP))
    assert not {"if", "env", "continue-on-error"} & check.keys()
    assert f'{SDK_CHECK} "$RUNNER_TEMP/ios-app-store/Mobe.xcarchive/Products/Applications/Mobe.app/Info.plist"' in check["run"]


def test_ios_candidate_builds_use_the_same_toolchain() -> None:
    job = switch._load_workflow(switch.SIGNING_WORKFLOW)["jobs"]["mobile-ios"]
    assert job["runs-on"] == IOS_RUNNER and job["env"]["DEVELOPER_DIR"] == IOS_XCODE
    assert all("DEVELOPER_DIR" not in step.get("env", {}) for step in job["steps"])


def test_secrets_reach_only_their_steps_and_the_key_is_removed() -> None:
    job = _workflow()["jobs"][JOB]
    for step_id, env in switch.APP_STORE_STEP_ENVS.items():
        assert _step(job, step_id)["env"] == env, step_id
    assert job["steps"][0]["id"] == switch.APP_STORE_CHECK_STEP
    check = _step(job, switch.APP_STORE_CHECK_STEP)["run"]
    assert "Missing in the %s environment: %s" in check and '"$SIGNING_ENVIRONMENT"' in check and "exit 1" in check
    prepare = _step(job, switch.APP_STORE_PREPARE_STEP)["run"]
    assert "umask 077" in prepare and 'trap \'rm -f "$p12" "$dir/profile.plist"\' EXIT' in prepare
    assert '"$HOME/Library/Developer/Xcode/UserData/Provisioning Profiles"' in prepare and '[[ "$name" == "$PROFILE_NAME" ]]' in prepare
    assert 'Apple Distribution: .*($TEAM_ID)' in prepare
    upload = _step(job, switch.APP_STORE_UPLOAD_STEP)["run"]
    assert UPLOAD_COMMAND in _flat(upload)
    assert "umask 077" in upload and 'chmod 600 "$p8"' in upload and "trap 'rm -f \"$p8\"' EXIT" in upload
    assert upload.index("export -n") < upload.index("base64 -D")
    cleanup = _step(job, switch.APP_STORE_CLEANUP_STEP)
    assert cleanup["if"] == "always()" and job["steps"][-1] is cleanup
    assert 'rm -rf "$dir"' in cleanup["run"] and 'rm -f "$installed"' in cleanup["run"] and 'rm -rf "$RUNNER_TEMP/ios-export"' in cleanup["run"]
    for step in job["steps"]:
        assert "echo $" not in str(step.get("run", "")) and "set -x" not in str(step.get("run", ""))


def test_mutations_are_rejected() -> None:
    baseline = _workflow()
    assert switch.signing_workflow_offenders(baseline, WORKFLOW) == []

    def offenders(mutate) -> list[str]:
        mutated = copy.deepcopy(baseline)
        mutate(mutated)
        return switch.signing_workflow_offenders(mutated, WORKFLOW) + [f.message for f in gate_scope_policy.signing_runner_offenders(mutated, WORKFLOW)]

    def job(doc: dict[str, Any]) -> dict[str, Any]:
        return doc["jobs"][JOB]

    build_index = next(i for i, step in enumerate(baseline["jobs"][JOB]["steps"]) if step.get("id") == switch.APP_STORE_BUILD_STEP)
    cases = {
        "secret in the build step": lambda doc: job(doc)["steps"][build_index]["env"].update({"K": "${{ secrets.ASC_API_KEY_ID }}"}),
        "package in the prepare step": lambda doc: _step(job(doc), switch.APP_STORE_PREPARE_STEP).update(run=_step(job(doc), switch.APP_STORE_PREPARE_STEP)["run"] + "\nbash scripts/build/package-ios-app.sh app-store"),
        "cert secret in the upload step": lambda doc: _step(job(doc), switch.APP_STORE_UPLOAD_STEP)["env"].update({"P": "${{ secrets.IOS_DIST_CERT_PASSWORD }}"}),
        "key secret in job env": lambda doc: job(doc)["env"].update({"K": "${{ secrets.ASC_API_KEY_P8_BASE64 }}"}),
        "cloud signing": lambda doc: _step(job(doc), switch.APP_STORE_UPLOAD_STEP).update(run=_step(job(doc), switch.APP_STORE_UPLOAD_STEP)["run"] + "\n-allowProvisioningUpdates"),
        "upload in the build step": lambda doc: job(doc)["steps"][build_index].update(run="xcodebuild -exportArchive"),
        "keychain in the upload step": lambda doc: _step(job(doc), switch.APP_STORE_UPLOAD_STEP).update(run="security create-keychain k"),
        "allow-all import": lambda doc: _step(job(doc), switch.APP_STORE_PREPARE_STEP).update(run=_step(job(doc), switch.APP_STORE_PREPARE_STEP)["run"].replace("-T /usr/bin/codesign", "-A")),
        "traced upload": lambda doc: _step(job(doc), switch.APP_STORE_UPLOAD_STEP).update(run="set -x\n" + _step(job(doc), switch.APP_STORE_UPLOAD_STEP)["run"]),
        "conditional cleanup": lambda doc: _step(job(doc), switch.APP_STORE_CLEANUP_STEP).update({"if": "success()"}),
        "no cleanup": lambda doc: job(doc).update(steps=[s for s in job(doc)["steps"] if s.get("id") != switch.APP_STORE_CLEANUP_STEP]),
        "no environment": lambda doc: job(doc).pop("environment"),
        "self-hosted": lambda doc: job(doc).update({"runs-on": ["self-hosted", IOS_RUNNER]}),
        "desktop runner": lambda doc: job(doc).update({"runs-on": "macos-15"}),
        "pull request trigger": lambda doc: _triggers(doc).update(pull_request={}),
        "weaker guard": lambda doc: job(doc).update({"if": "github.ref == 'refs/heads/dev'"}),
        "admit in release-signing": lambda doc: doc["jobs"]["admit"].update(environment="release-signing"),
        "admit in ios-auto-upload": lambda doc: doc["jobs"]["admit"].update(environment="ios-auto-upload"),
        "upload pinned to one environment": lambda doc: job(doc).update(environment="ios-auto-upload"),
        "testers step without the group helper": lambda doc: _step(job(doc), "add_build_to_testers")["env"].update({"P": "${{ secrets.IOS_DIST_CERT_PASSWORD }}"}),
        "no SDK check": lambda doc: job(doc).update(steps=[s for s in job(doc)["steps"] if s.get("id") != switch.APP_STORE_SDK_STEP]),
        "no certificate check": lambda doc: job(doc).update(steps=[s for s in job(doc)["steps"] if s.get("id") != "verify_signing_certificate"]),
    }
    for name, mutate in cases.items():
        assert offenders(mutate), name


def test_no_other_workflow_or_job_may_sign_for_or_upload_to_the_app_store() -> None:
    other = {"on": {"workflow_dispatch": {}}, "jobs": {"build": {"runs-on": "macos-15", "steps": []}}}
    for run in ("xcodebuild -exportArchive -archivePath a", "xcodebuild -allowProvisioningUpdates", "bash scripts/build/package-ios-app.sh app-store",
                "xcodebuild -authenticationKeyPath k", "echo ${{ secrets.ASC_API_KEY_ID }}", "echo ${{ secrets.IOS_APPSTORE_PROFILE_BASE64 }}"):
        mutated = copy.deepcopy(other)
        mutated["jobs"]["build"]["steps"].append({"run": run})
        assert switch.signing_workflow_offenders(mutated, "other.yml"), run
        assert switch.signing_workflow_offenders({"jobs": {"other": mutated["jobs"]["build"]}}, WORKFLOW), run
    in_env = copy.deepcopy(other)
    in_env["jobs"]["build"]["environment"] = "release-signing"
    assert gate_scope_policy.signing_runner_offenders(in_env, "other.yml")
    package_clients = switch._load_workflow(switch.SIGNING_WORKFLOW)
    package_clients["jobs"]["mobile-ios"]["steps"].append({"run": "bash scripts/build/package-ios-app.sh app-store"})
    assert switch.signing_workflow_offenders(package_clients, switch.SIGNING_WORKFLOW)


def test_the_app_store_package_mode_stays_ad_hoc_and_holds_no_credential() -> None:
    for path in (PACKAGE_SCRIPT, APP_STORE_SCRIPT):
        code = "\n".join(switch._code_lines(path))
        assert set(switch.CODESIGN_SIGN.findall(code)) <= {"-"}, path
        assert not switch.SECRET_REFERENCE.findall(code), path
        for needle in ("-exportArchive", "-allowProvisioningUpdates", "-authenticationKey", "ASC_", "IOS_DIST", "security ", "APPLE_"):
            assert needle not in code, (path, needle)
        assert switch._command_hits(code) == set(), path
    script = APP_STORE_SCRIPT.read_text(encoding="utf-8")
    options = script[script.index("with open(export_options"):]
    assert '"signingStyle": "manual"' in options and '"signingCertificate": "Apple Distribution"' in options
    assert '"provisioningProfiles": {"app.mobe.mobile": profile_name}' in options
    assert 'PROFILE_NAME="${MOBE_IOS_PROFILE_NAME:-mobe CI App Store}"' in (APP_STORE_SCRIPT.parent.parent / "package-ios-app.sh").read_text(encoding="utf-8")
    assert '"destination": "upload"' in options and '"method": "app-store-connect"' in options
    assert '"manageAppVersionAndBuildNumber": False' in options and '"testFlightInternalTestingOnly": True' in options
    assert '"teamID": team_id' in options
    for key in ('"application-identifier": app_id', '"keychain-access-groups": [app_id]', '"get-task-allow": False'):
        assert key in script, key
    assert 'codesign --force --sign - --entitlements "$OUT/app-store.entitlements"' in script


def test_the_guide_names_the_secrets_and_the_yearly_renewal() -> None:
    guide = GUIDE.read_text(encoding="utf-8")
    for name in (*switch.APP_STORE_SECRET_NAMES, "APPLE_TEAM_ID", "mobe CI App Store", "testflight.yml"):
        assert name in guide, name
    assert "续期" in guide


def test_the_mobile_guard_archive_check_builds_without_any_credential() -> None:
    name, job_name = switch.APP_STORE_ARCHIVE_CHECK_JOB
    workflow = switch._load_workflow(name)
    job = workflow["jobs"][job_name]
    builds = [step for step in job["steps"] if switch.APP_STORE_PACKAGE in str(step.get("run", ""))]
    assert len(builds) == 1
    assert builds[0]["env"]["MOBE_IOS_TEAM_ID"] == "AAAAAAAAAA"
    assert job["runs-on"] == IOS_RUNNER and job["env"]["DEVELOPER_DIR"] == IOS_XCODE
    assert all("DEVELOPER_DIR" not in step.get("env", {}) for step in job["steps"])
    assert f'{SDK_CHECK} "$app/Info.plist" --source-sha "$GITHUB_SHA"' in builds[0]["run"]
    assert 'cp "$app/Info.plist" "$evidence/app-store-Info.plist"' in builds[0]["run"]
    evidence = next(step for step in job["steps"] if step.get("with", {}).get("name") == "mobile-ios-evidence")
    files = [line.rsplit("/", 1)[-1] for line in evidence["with"]["path"].splitlines()]
    assert set(files) == {
        "simulator-manifest.json", "app-store-manifest.json", "app-store-Info.plist", "app-store-sdk.json",
        "app-stdout.log", "app-stderr.log", "sim-log.txt",
    }
    assert len(files) == len(set(files))
    assert "secrets" not in str(job) and "vars." not in str(job) and "environment" not in job
    assert 'codesign -d --entitlements - --xml "$app"' in builds[0]["run"]
    assert switch.signing_workflow_offenders(workflow, name) == []
    other = next(key for key in workflow["jobs"] if key != job_name)
    workflow["jobs"][other].setdefault("steps", []).append({"run": "bash scripts/build/package-ios-app.sh app-store"})
    assert switch.signing_workflow_offenders(workflow, name)
    leaked = switch._load_workflow(name)
    leaked["jobs"][job_name]["steps"].append({"run": "xcodebuild -exportArchive -archivePath a"})
    assert switch.signing_workflow_offenders(leaked, name)
