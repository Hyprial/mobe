"""Only package-clients.yml::mobile-android holds the persistent Android signing key (owner ruling 2026-12-20).

The key lives in the non-gated environment ``android-candidate`` (deployment
branch policy: dev only, no reviewers), with no backup. The job builds with
``package-android-apk.sh --build-only`` before any key exists; one step decodes
the keystore to a mode-600 file under ``$RUNNER_TEMP/mobe-android-signing``,
runs ``--sign-staged`` with the pinned certificate SHA-256 and removes the file
on exit, and an ``always()`` step deletes the directory. The workflow-wide
boundaries live in ``test_signing_only_by_switch.py``; this file pins the
shape, shows with mutations that each boundary rejects a change, and checks
the two pieces of code that make the certificate claim: the signer digest
parser in ``scripts/build/android-package/sign.sh`` and ``emit-android``.
Like the other policy tests it guards against accidents, not deliberate
misuse: the control points are the environment's branch policy and branch
protection on ``dev``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.support.ci_download import gate_scope_policy
from tests.tooling.release.shell.signing import test_signing_only_by_switch as switch
from tests.tooling.release.shell.support import ROOT

WORKFLOW = switch.SIGNING_WORKFLOW
JOB = switch.ANDROID_JOB
SIGN_SH = ROOT / "scripts" / "build" / "android-package" / "sign.sh"
HELPER = ROOT / "scripts" / "build" / "client_packaging_manifest.py"
CERT = switch.ANDROID_CERT_SHA256
CERT_COLONS = "8D:62:54:DE:B4:77:5D:8B:0D:24:55:1B:71:7A:B2:2E:3F:61:05:CA:39:B7:EE:36:F2:4B:4D:4A:E5:2B:C0:CC"

def _workflow() -> dict[str, Any]:
    return switch._load_workflow(WORKFLOW)

def _step(job: dict[str, Any], step_id: str) -> dict[str, Any]:
    found = [step for step in job["steps"] if step.get("id") == step_id]
    assert len(found) == 1, step_id
    return found[0]

def test_the_pinned_certificate_is_the_one_t1rd_registered() -> None:
    assert CERT == CERT_COLONS.replace(":", "").lower()

def test_the_android_job_is_registered_and_holds_the_key_only_in_its_steps() -> None:
    workflow = _workflow()
    job = workflow["jobs"][JOB]
    assert switch.signing_workflow_offenders(workflow, WORKFLOW) == []
    assert gate_scope_policy.signing_runner_offenders(workflow, WORKFLOW) == []
    assert job["environment"] == "android-candidate" and job["runs-on"] == "ubuntu-24.04"
    assert "release-signing" not in str(job) and "permissions" not in job
    for step_id, env in switch.ANDROID_STEP_ENVS.items():
        assert _step(job, step_id)["env"] == env, step_id
    assert job["steps"][0]["id"] == switch.ANDROID_CHECK_STEP
    assert "Missing in the android-candidate environment" in _step(job, switch.ANDROID_CHECK_STEP)["run"]
    sign = _step(job, switch.ANDROID_SIGN_STEP)["run"]
    assert sign.index("export -n") < sign.index("base64 -d") < sign.index("--sign-staged")
    ids = [step.get("id") for step in job["steps"]]
    upload = next(i for i, step in enumerate(job["steps"]) if str(step.get("uses", "")).startswith("actions/upload-artifact@"))
    assert ids.index(switch.ANDROID_CLEANUP_STEP) < upload
    stage = next(step for step in job["steps"] if "emit-android" in str(step.get("run", "")))
    assert "ANDROID_SIGNING_REQUIRED=persistent-keystore" in stage["run"]
    for step in job["steps"]:
        with_block = step.get("with") or {}
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert with_block["persist-credentials"] is False
        for key in ("enable-cache", "cache", "package-manager-cache"):
            assert with_block.get(key, False) is False, (step.get("uses"), key)
    for name, other in workflow["jobs"].items():
        if name != JOB:
            assert "ANDROID_KEYSTORE" not in str(other) and other.get("environment") != "android-candidate", name

def test_mutations_are_rejected() -> None:
    baseline = _workflow()

    def offenders(mutate) -> list[str]:
        mutated = copy.deepcopy(baseline)
        mutate(mutated)
        return switch.signing_workflow_offenders(mutated, WORKFLOW)

    def job(doc: dict[str, Any]) -> dict[str, Any]:
        return doc["jobs"][JOB]

    def step(doc: dict[str, Any], step_id: str) -> dict[str, Any]:
        return _step(job(doc), step_id)

    def replace_run(doc: dict[str, Any], step_id: str, old: str, new: str) -> None:
        target = step(doc, step_id)
        assert old in target["run"], (step_id, old)
        target["run"] = target["run"].replace(old, new)

    cases = {
        "secret in the build step": lambda doc: step(doc, switch.ANDROID_BUILD_STEP).setdefault("env", {}).update({"K": "${{ secrets.ANDROID_KEYSTORE_BASE64 }}"}),
        "secret in job env": lambda doc: job(doc)["env"].update({"K": "${{ secrets.ANDROID_KEYSTORE_PASSWORD }}"}),
        "alias in the build step": lambda doc: step(doc, switch.ANDROID_BUILD_STEP).setdefault("env", {}).update({"A": "${{ vars.ANDROID_KEY_ALIAS }}"}),
        "extra env in the sign step": lambda doc: step(doc, switch.ANDROID_SIGN_STEP)["env"].update({"X": "1"}),
        "other pin": lambda doc: step(doc, switch.ANDROID_SIGN_STEP)["env"].update({"MOBE_ANDROID_CERT_SHA256": "0" * 64}),
        "keystore in the build step": lambda doc: replace_run(doc, switch.ANDROID_BUILD_STEP, "bash scripts", "MOBE_ANDROID_KEYSTORE=k bash scripts"),
        "sign while building": lambda doc: replace_run(doc, switch.ANDROID_BUILD_STEP, "--build-only", "--sign-staged"),
        "no chmod": lambda doc: replace_run(doc, switch.ANDROID_SIGN_STEP, 'chmod 600 "$keystore"', "true"),
        "no trap": lambda doc: replace_run(doc, switch.ANDROID_SIGN_STEP, "trap ", "true "),
        "key in the output dir": lambda doc: replace_run(doc, switch.ANDROID_SIGN_STEP, 'dir="$RUNNER_TEMP/mobe-android-signing"', 'dir="$MOBE_ANDROID_OUT"'),
        "traced sign": lambda doc: replace_run(doc, switch.ANDROID_SIGN_STEP, "set -euo pipefail", "set -euxo pipefail\nset -x"),
        "conditional cleanup": lambda doc: step(doc, switch.ANDROID_CLEANUP_STEP).update({"if": "success()"}),
        "no cleanup": lambda doc: job(doc).update(steps=[s for s in job(doc)["steps"] if s.get("id") != switch.ANDROID_CLEANUP_STEP]),
        "gated environment": lambda doc: job(doc).update(environment="release-signing"),
        "no environment": lambda doc: job(doc).pop("environment"),
        "self-hosted": lambda doc: job(doc).update({"runs-on": ["self-hosted", "linux"]}),
        "weaker guard": lambda doc: job(doc).update({"if": "needs.admit.outputs.run_android == 'true'"}),
        "key in another job": lambda doc: doc["jobs"]["mobile-ios"]["steps"].append({"env": {"K": "${{ secrets.ANDROID_KEYSTORE_BASE64 }}"}, "run": "true"}),
        "environment on another job": lambda doc: doc["jobs"]["mobile-ios"].update(environment="android-candidate"),
        "sign staged elsewhere": lambda doc: doc["jobs"]["mobile-ios"]["steps"].append({"run": "bash scripts/build/package-android-apk.sh --sign-staged arm64"}),
    }
    for name, mutate in cases.items():
        assert offenders(mutate), name
    other = {"on": {"workflow_dispatch": {}}, "jobs": {"apk": {"runs-on": "ubuntu-24.04", "environment": "android-candidate", "steps": [{"run": "true"}]}}}
    assert switch.signing_workflow_offenders(other, "other.yml")

def _digest(tmp_path: Path, log: str) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "verify.txt"
    path.write_text(log, encoding="utf-8")
    script = f'fail() {{ printf "%s\\n" "$*" >&2; exit 1; }}; source "{SIGN_SH}"; android_signer_sha256 "{path}"'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)

def test_the_signer_digest_is_read_from_apksigner_output(tmp_path: Path) -> None:
    measured = (
        "Verifies\nNumber of signers: 1\n"
        f"V3.0 Signer: certificate DN: CN=Mobe Mobile\nV3.0 Signer: certificate SHA-256 digest: {CERT}\n"
        f"V3.0 Signer: public key SHA-256 digest: {'a' * 64}\n"
    )
    ok = _digest(tmp_path, measured)
    assert ok.returncode == 0 and ok.stdout.strip() == CERT
    both = _digest(tmp_path, measured + f"Signer #1 certificate SHA-256 digest: {CERT}\n")
    assert both.returncode == 0 and both.stdout.strip() == CERT
    for name, log in {
        "two signers": measured.replace("Number of signers: 1", "Number of signers: 2"),
        "no count": measured.replace("Number of signers: 1\n", ""),
        "two certificates": measured + f"Signer #1 certificate SHA-256 digest: {'b' * 64}\n",
        "no digest": measured.replace(f"certificate SHA-256 digest: {CERT}", "certificate SHA-256 digest: none"),
    }.items():
        res = _digest(tmp_path, log)
        assert res.returncode != 0 and res.stderr, name

def _emit(tmp_path: Path, signing: object, required: str | None) -> subprocess.CompletedProcess[str]:
    pub = tmp_path / "pub"
    pub.mkdir(exist_ok=True)
    apk = pub / "mobe-mobile-arm64-v8a.apk"
    apk.write_bytes(b"apk")

    raw: dict[str, Any] = {"apk": {"sha256": hashlib.sha256(b"apk").hexdigest()}, "versionName": "0.5.6.3"}
    if signing is not None:
        raw["signing"] = signing
    raw_path = tmp_path / "raw.json"
    raw_path.write_text(json.dumps(raw), encoding="utf-8")
    env = {**os.environ, "SOURCE_SHA": "a" * 40, "MOBE_RELEASE_TRACK": "internal", "EXPECTED_VERSION": "0.5.6.3+gaaaaaaaaaa"}
    env.pop("ANDROID_SIGNING_REQUIRED", None)
    if required:
        env["ANDROID_SIGNING_REQUIRED"] = required
    return subprocess.run([sys.executable, str(HELPER), "emit-android", str(raw_path), str(pub)], capture_output=True, text=True, env=env, check=False)

def test_emit_android_reports_the_method_and_certificate_the_script_recorded(tmp_path: Path) -> None:
    ok = _emit(tmp_path, {"method": "persistent-keystore", "certSha256": CERT}, "persistent-keystore")
    assert ok.returncode == 0, ok.stderr
    signing = json.loads((tmp_path / "pub" / "manifest.json").read_text(encoding="utf-8"))["signing"]
    assert signing == {"mode": "candidate", "method": "persistent-keystore", "certSha256": CERT, "distributable": False}
    local = _emit(tmp_path, {"method": "local-ephemeral-keystore", "certSha256": "c" * 64}, None)
    assert local.returncode == 0, local.stderr
    for signing_record, required in (
        ({"method": "local-ephemeral-keystore", "certSha256": "c" * 64}, "persistent-keystore"),
        (None, None),
        ({"method": "persistent-keystore"}, None),
        ({"method": "persistent-keystore", "certSha256": CERT_COLONS}, None),
        ({"method": "debug", "certSha256": CERT}, None),
    ):
        res = _emit(tmp_path, signing_record, required)
        assert res.returncode != 0, (signing_record, required)
