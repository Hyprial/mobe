"""Offline policy cases for the macOS desktop staging login runner. No DMG, login or service."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[5]
RUNNER = ROOT / "contract/e2e/run-staging-desktop.py"
SECRET = "MOBE_STAGING_ACCOUNTS_JSON"
SHA = "d" * 40
STAGING = "https://staging.example.test"
PROD = "https://prod.example.test"
PASSWORD = "sensitive-password-value"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stage(out, checkout, *, commit=SHA, track="stable", dmgs=1, tamper=False):
    out.mkdir(parents=True, exist_ok=True)
    installer = b"#!/bin/sh\nexit 0\n"
    (checkout / "install.sh").write_bytes(installer)
    names = [f"mobe_{n}_aarch64.dmg" for n in range(dmgs)]
    for name in names:
        (out / name).write_bytes(b"dmg-" + name.encode())
    manifest = json.dumps({"sourceCommit": commit, "track": track, "installerSha256": digest(installer),
                           "target": "aarch64-apple-darwin", "seedSha256": "e" * 64}).encode()
    (out / "bootstrap-manifest.json").write_bytes(manifest)
    lines = [f"{digest((out / n).read_bytes())}  {n}" for n in names]
    lines.append(f"{digest(manifest)}  bootstrap-manifest.json")
    if tamper:
        lines[0] = "0" * 64 + lines[0][64:]
    (out / "SHA256SUMS").write_text("\n".join(lines) + "\n")


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(RUNNER.parent))
    spec = importlib.util.spec_from_file_location("staging_desktop", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    temp = tmp_path / "runner"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    stage(temp / "macos-out", checkout)
    accounts = [{"email": f"tester-{n}@redacted.invalid", "password": PASSWORD} for n in range(1, 4)]
    for key, value in {
        "GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/dev", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "RUNNER_ENVIRONMENT": "github-hosted", "TARGET_SHA": SHA, "RUNNER_TEMP": str(temp),
        "MOBE_STAGING_ISSUER": STAGING, "MOBE_PROD_ISSUER": PROD,
        SECRET: json.dumps({"origin": STAGING, "accounts": accounts}),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(module, "checkout_head", lambda: SHA)
    monkeypatch.setattr(module, "hosted_macos_arm64", lambda: True)
    module.TEST_TEMP = temp
    module.TEST_CHECKOUT = checkout
    return module


def result_of(module):
    path = module.TEST_TEMP / "desktop-login/result.json"
    return path.read_text(), json.loads(path.read_text())


def assert_no_secret(text):
    for literal in (PASSWORD, "tester-1", "redacted.invalid", STAGING, PROD, "staging.example"):
        assert literal not in text


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_ACTIONS", ""), ("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "push"),
    ("RUNNER_ENVIRONMENT", "self-hosted"), ("TARGET_SHA", "d" * 39), ("TARGET_SHA", "e" * 40),
    ("MOBE_STAGING_ISSUER", "https://other.example.test"), ("MOBE_PROD_ISSUER", STAGING),
    ("MOBE_PROD_ISSUER", STAGING + ":443"), ("MOBE_STAGING_ISSUER", "http://staging.example.test"),
    (SECRET, "not-json-" + PASSWORD), ("RUNNER_TEMP", ""),
])
def test_rejects_before_install(desktop, monkeypatch, capsys, key, value):
    monkeypatch.setenv(key, value)
    execute = Mock()
    monkeypatch.setattr(desktop, "execute", execute)
    if key == "RUNNER_TEMP":
        assert desktop.main() == 3
        execute.assert_not_called()
        assert PASSWORD not in str(capsys.readouterr())
        return
    assert desktop.main() == 3
    execute.assert_not_called()
    text, data = result_of(desktop)
    assert data["status"] == "BLOCKED" and data["step"] == "inputs"
    assert data["checks"]["inputs"] == "BLOCKED"
    assert SECRET not in os.environ
    assert_no_secret(text + str(capsys.readouterr()))


@pytest.mark.parametrize("change", [
    {"commit": "f" * 40}, {"track": "nightly"}, {"dmgs": 0}, {"dmgs": 2}, {"tamper": True},
])
def test_rejects_a_package_that_is_not_the_target(desktop, monkeypatch, change):
    for item in (desktop.TEST_TEMP / "macos-out").iterdir():
        item.unlink()
    stage(desktop.TEST_TEMP / "macos-out", desktop.TEST_CHECKOUT, **change)
    execute = Mock()
    monkeypatch.setattr(desktop, "execute", execute)
    assert desktop.main() == 3
    execute.assert_not_called()
    _, data = result_of(desktop)
    assert data["status"] == "BLOCKED" and data["checks"]["dmg"] == "BLOCKED"


def test_secret_is_removed_before_any_child_and_children_get_an_allowlist(desktop, monkeypatch):
    seen = {}

    def run(config, evidence, cleanup):
        seen["inherited"] = SECRET in os.environ
        seen["child"] = desktop.child_env(Path("/private/tmp/work"))
        seen["accounts"] = len(config.accounts)
        evidence["checks"]["install"] = "PASS"

    monkeypatch.setenv("GITHUB_TOKEN", "token-" + PASSWORD)
    monkeypatch.setattr(desktop, "execute", run)
    monkeypatch.setattr(desktop, "cleanup", lambda work, evidence: evidence["checks"].update(cleanup="PASS"))
    desktop.main()
    assert seen["inherited"] is False and seen["accounts"] == 1
    child = seen["child"]
    assert not {key for key in child if key.startswith(("MOBE_STAGING", "MOBE_PROD", "GITHUB", "ACTIONS"))}
    assert set(child) <= desktop.CHILD_KEYS
    assert PASSWORD not in json.dumps(child)
    assert child["MOBE_USAGE_DISABLE"] == "1"


@pytest.mark.parametrize(("uri", "accepted"), [
    (STAGING + "/device", True), (STAGING + ":443/device?user_code=X", True),
    (PROD + "/device", False), ("http://staging.example.test/device", False),
    ("https://user@staging.example.test/device", False), ("https://staging.example.test.evil/device", False),
    ("", False), (None, False),
])
def test_challenge_must_come_from_staging_and_never_production(desktop, uri, accepted):
    assert desktop.challenge_matches(uri, STAGING, PROD) is accepted


def poll(states):
    replies = iter(states)

    def request(method, params, timeout):
        assert method == "auth.operation.get" and params == {"operationId": "op-1"}
        state = next(replies)
        operation = {"state": state, "operationId": "op-1", "kind": "login"}
        if ":" in state:
            operation["state"], stage = state.split(":")
            operation["completion"] = {"stage": stage}
        return {"ok": True, "operation": operation}

    return request


@pytest.mark.parametrize(("states", "outcome"), [
    (["pending", "pending", "authenticated"], ("PASS", "authenticated")),
    (["pending", "authenticated:authorizing", "authenticated:serving"], ("PASS", "authenticated")),
    (["pending", "authenticated:stopped"], ("FAIL", "stopped")),
    (["pending", "completed"], ("FAIL", "completed")),
    (["pending", "denied"], ("FAIL", "denied")),
    (["pending", "expired"], ("FAIL", "expired")),
    (["pending", "failed"], ("FAIL", "failed")),
    (["unknown"], ("FAIL", "unknown")),
    (["pending"] * 50, ("FAIL", "timeout")),
])
def test_login_operation_states_fail_closed(desktop, states, outcome):
    clock = iter(range(0, 10000, 10))
    result = desktop.wait_operation(poll(states), "op-1", budget=300, now=lambda: next(clock), sleep=lambda _: None)
    assert result == outcome


def test_result_contains_only_fixed_fields_and_enums(desktop):
    evidence = desktop.initial_evidence()
    evidence["checks"]["install"] = "PASS"
    evidence["checks"]["daemonLoginComplete"] = "FAIL"
    evidence["code"] = "LOGIN_TIMEOUT"
    evidence["states"] = ["pending", "timeout"]
    text = desktop.render(evidence, forbidden=(PASSWORD,))
    data = json.loads(text)
    assert set(data) == {"status", "step", "code", "checks", "states", "uncovered", "sourceCommit", "firstLaunchStage"}
    assert data["firstLaunchStage"] is None
    assert set(data["checks"]) == set(desktop.CHECKS)
    assert set(data["checks"].values()) <= {"PASS", "FAIL", "BLOCKED", "NOT_RUN"}
    assert data["uncovered"] == list(desktop.UNCOVERED)


def test_unknown_values_and_leaked_literals_are_refused(desktop):
    evidence = desktop.initial_evidence()
    evidence["code"] = "user tester-1@redacted.invalid failed"
    evidence["states"] = ["pending", "/Users/someone"]
    evidence["checks"]["install"] = "MAYBE"
    evidence["extra"] = PASSWORD
    data = json.loads(desktop.render(evidence, forbidden=(PASSWORD,)))
    assert data["code"] == "UNEXPECTED" and data["states"] == ["pending", "other"]
    assert data["checks"]["install"] == "FAIL" and "extra" not in data
    evidence["step"] = PASSWORD
    text = desktop.render(evidence, forbidden=(PASSWORD,))
    assert PASSWORD not in text and json.loads(text)["status"] == "FAIL"


@pytest.mark.parametrize(("stage_name", "raw_code", "expected"), [
    ("init", "NOT_READY", "NOT_READY"),
    ("init", "RETRY_INIT", "RETRY_INIT"),
    ("install", "SEED_UNAVAILABLE", "SEED_UNAVAILABLE"),
    ("install", "NONZERO", "NONZERO"),
    ("init", "NOT_READY-" + PASSWORD, "UNEXPECTED"),
    ("init", "UNKNOWN_UPPERCASE", "UNEXPECTED"),
    ("init", "LOGIN_FAILED", "UNEXPECTED"),
    (PASSWORD, "NOT_READY", "UNEXPECTED"),
])
@pytest.mark.parametrize("exit_code", [None, 1])
def test_first_launch_reports_only_the_new_bootstrap_failure(
    desktop, monkeypatch, capsys, stage_name, raw_code, expected, exit_code
):
    def run(config, evidence, work):
        runner = desktop.Desktop(config, evidence, work, Mock())
        log = work / "bootstrap.log"
        runner.case = desktop.SimpleNamespace(log=log, binary=work / "app", env={})
        previous = "stage=install error=SIGNATURE_INVALID status=1\n"
        log.write_text(previous)

        def start(*args, **kwargs):
            log.write_text(previous + f"stage={stage_name} error={raw_code} status=1\n")
            return Mock(**{"poll.return_value": exit_code})

        monkeypatch.setattr(desktop.subprocess, "Popen", start)
        runner.launch("firstLaunch", 10)

    monkeypatch.setattr(desktop, "execute", run)
    assert desktop.main() == 1
    text, data = result_of(desktop)
    assert data["step"] == "firstLaunch" and data["code"] == expected
    assert data["firstLaunchStage"] == (None if stage_name == PASSWORD else stage_name)
    assert data["checks"]["firstLaunch"] == "FAIL" and data["checks"]["cleanup"] == "PASS"
    assert "UNKNOWN_UPPERCASE" not in text
    assert_no_secret(text + str(capsys.readouterr()))


def test_bootstrap_stage_is_allowlisted_again_at_render(desktop):
    evidence = desktop.initial_evidence()
    evidence.update(status="FAIL", step="firstLaunch", code="NOT_READY", firstLaunchStage=PASSWORD)
    data = json.loads(desktop.render(evidence))
    assert data["firstLaunchStage"] is None
    assert_no_secret(json.dumps(data))
    evidence["firstLaunchStage"] = "init"
    redacted = json.loads(desktop.render(evidence, forbidden=("NOT_READY",)))
    assert redacted["step"] == "redaction" and redacted["firstLaunchStage"] is None
    assert "NOT_READY" not in json.dumps(redacted)


def test_a_failure_still_cleans_up_and_never_passes(desktop, monkeypatch):
    calls = []

    def run(config, evidence, cleanup):
        evidence["checks"]["install"] = "PASS"
        raise desktop.CheckFailed("firstLaunch", "GUI_START_FAILED")

    monkeypatch.setattr(desktop, "execute", run)
    monkeypatch.setattr(desktop, "cleanup", lambda work, evidence: (calls.append(1), evidence["checks"].update(cleanup="PASS")))
    assert desktop.main() == 1
    _, data = result_of(desktop)
    assert calls == [1]
    assert data["status"] == "FAIL" and data["step"] == "firstLaunch" and data["code"] == "GUI_START_FAILED"
    assert data["checks"]["firstLaunch"] == "FAIL" and data["checks"]["daemonLoginComplete"] == "NOT_RUN"


def test_cleanup_failure_turns_a_pass_into_a_fail(desktop, monkeypatch):
    def run(config, evidence, cleanup):
        for name in desktop.CHECKS:
            evidence["checks"][name] = "PASS"

    def broken(work, evidence):
        evidence["checks"]["cleanup"] = "FAIL"

    monkeypatch.setattr(desktop, "execute", run)
    monkeypatch.setattr(desktop, "cleanup", broken)
    assert desktop.main() == 1
    _, data = result_of(desktop)
    assert data["status"] == "FAIL" and data["checks"]["cleanup"] == "FAIL"


def test_pass_requires_every_check(desktop, monkeypatch):
    def run(config, evidence, cleanup):
        for name in desktop.CHECKS:
            evidence["checks"][name] = "PASS"
        evidence["checks"]["personalOrg"] = "NOT_RUN"

    monkeypatch.setattr(desktop, "execute", run)
    monkeypatch.setattr(desktop, "cleanup", lambda work, evidence: evidence["checks"].update(cleanup="PASS"))
    assert desktop.main() == 1
    _, data = result_of(desktop)
    assert data["status"] == "FAIL"


def test_transient_ipc_errors_during_the_rebind_do_not_end_the_wait(desktop):
    replies = iter([OSError("restoring"), {"ok": True}, {"ok": True, "operation": {"state": "pending"}},
                    RuntimeError("rebinding"), {"ok": True, "operation": {"state": "authenticated",
                                                                          "completion": {"stage": "serving"}}}])

    def request(method, params, timeout):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    clock = iter(range(0, 10000, 10))
    states = []
    result = desktop.wait_operation(request, "op-1", budget=300, now=lambda: next(clock), sleep=lambda _: None,
                                    states=states)
    assert result == ("PASS", "authenticated") and states == ["pending", "authenticated"]


def test_cleanup_never_touches_state_it_does_not_own(desktop, monkeypatch, tmp_path):
    touched = Mock()
    refused = desktop.SimpleNamespace(owned=False, teardown=touched)
    desktop.RUNTIME["desktop"] = refused
    monkeypatch.setattr(desktop, "launchctl", touched)
    evidence = desktop.initial_evidence()
    work = tmp_path / "work"
    work.mkdir()
    desktop.cleanup(work, evidence)
    touched.assert_not_called()
    assert evidence["checks"]["cleanup"] == "PASS" and not work.exists()


@pytest.mark.parametrize("failed", ["logout", "service", "daemon", "launchEnv", "files", "defaults"])
def test_unconfirmed_teardown_is_never_a_clean_pass(desktop, tmp_path, failed):
    results = dict.fromkeys(("app", "defaults", "logout", "service", "daemon", "launchEnv", "files"), True)
    results[failed] = False
    desktop.RUNTIME["desktop"] = desktop.SimpleNamespace(owned=True, teardown=lambda: dict(results))
    evidence = desktop.initial_evidence()
    work = tmp_path / "work"
    work.mkdir()
    desktop.cleanup(work, evidence)
    assert evidence["checks"]["cleanup"] == "FAIL"


def test_cleanup_preserves_failure_step_and_does_not_repeat_uncertain_delete(desktop, monkeypatch):
    runner = desktop.Desktop(desktop.configuration(os.environ), desktop.initial_evidence(), desktop.TEST_TEMP, Mock())
    runner.login_attempted = True
    runner.tracker = Mock()
    runner.clean_defaults = Mock()
    runner.logout = lambda: runner.mark("logout")
    runner.case = Mock()
    runner.case.python.is_file.return_value = False
    runner.case.plist.exists.return_value = False
    runner.case.state = desktop.TEST_TEMP
    runner.case.product = desktop.TEST_TEMP / "home"
    runner.case.log = desktop.TEST_TEMP / "logs" / "bootstrap.log"
    runner.case.log.parent.mkdir()
    unrelated = runner.case.log.parent / "other.log"
    unrelated.touch()
    monkeypatch.setattr(desktop, "launchctl", lambda *args: Mock(returncode=113, stdout=""))
    runner.mark("defaultsCleanup", "FAIL")
    results = runner.teardown()
    runner.clean_defaults.assert_not_called()
    assert not results["defaults"] and runner.evidence["step"] == "defaultsCleanup"
    assert unrelated.exists()


def test_personal_org_requires_registry_match(desktop, monkeypatch):
    import _org_network_membership_registry as registry

    runner = desktop.Desktop(desktop.configuration(os.environ), desktop.initial_evidence(), desktop.TEST_TEMP, Mock())
    runner.tracker = Mock()
    space = "baf72275-9762-4bcb-afa7-e615066529b8"
    monkeypatch.setattr(registry, "registry_get_default", lambda *a, **kw: (200, {"id": space, "type": "personal"}))
    runner.request = Mock(return_value={"ok": True, "orgs": [{"spaceId": "other"}]})
    assert not runner.personal_org()
    runner.request.return_value["orgs"][0]["spaceId"] = space
    assert runner.personal_org() and runner.default_id == space


def test_a_raising_teardown_is_a_failed_cleanup(desktop, tmp_path):
    def broken():
        raise RuntimeError("launchctl unavailable")

    desktop.RUNTIME["desktop"] = desktop.SimpleNamespace(owned=True, teardown=broken)
    evidence = desktop.initial_evidence()
    work = tmp_path / "work"
    work.mkdir()
    desktop.cleanup(work, evidence)
    assert evidence["checks"]["cleanup"] == "FAIL"
