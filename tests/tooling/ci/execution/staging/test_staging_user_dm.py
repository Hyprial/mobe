"""Offline staging DM policy and failure cases. No real login, services, or browser."""

import hashlib
import importlib.util
import json
import os
from contextlib import ExitStack
from unittest.mock import Mock

import pytest

from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)
from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

RUNNER = policy.WORKFLOW_DIR.parents[1] / "contract/e2e/run-staging-user-dm.py"
WORKFLOW = "staging-user-dm-e2e.yml"
SECRET = "MOBE_STAGING_ACCOUNTS_JSON"
A, B = ("u.ou_" + c * 32 for c in "ab")
SHA = "d" * 40


def test_staging_workflow_scope():
    tree = scope.tree_documents()
    workflow = tree[WORKFLOW]
    previous = tree["staging-org-network-e2e.yml"]
    assert policy.triggers(workflow) == "workflow_dispatch"
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == previous["concurrency"]
    assert "env" not in workflow and str(workflow).count("secrets.") == 1
    (job,) = policy.jobs_of(workflow).values()
    assert job["if"] == "github.ref == 'refs/heads/dev'"
    assert job["environment"] == "staging" and job["runs-on"] == "ubuntu-latest"
    assert not {"env", "permissions", "continue-on-error"} & job.keys()
    steps = job["steps"]
    (original,) = policy.jobs_of(previous).values()
    assert steps[:-2] == original["steps"][:-2]
    run, upload = steps[-2:]
    assert run["run"].endswith("python contract/e2e/run-staging-user-dm.py")
    assert "continue-on-error" not in run
    assert run["env"] == {**original["steps"][-2]["env"],
                          "MOBE_E2E_ARTIFACTS": "${{ runner.temp }}/staging-user-dm-evidence"}
    assert upload["if"] == "always()" and upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["path"] == "${{ runner.temp }}/staging-user-dm-evidence/result.json"
    assert not policy.unpinned_action_offenders(workflow, WORKFLOW)
    assert not scope.gate_scope_offenders(tree)


@pytest.fixture
def dm(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(RUNNER.parent))
    spec = importlib.util.spec_from_file_location("staging_dm", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    staging = "https://staging.example.test"
    accounts = [{"email": f"tester-{n}@redacted.invalid", "password": "sensitive"} for n in range(1, 4)]
    for key, value in {
        "GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/dev",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_SHA": SHA,
        "MOBE_E2E_ARTIFACTS": str(tmp_path), "MOBE_TAILCAT_BINARY": str(RUNNER),
        "MOBE_TAILCAT_LABRELAY": str(RUNNER), "MOBE_STAGING_ISSUER": staging,
        "MOBE_PROD_ISSUER": "https://prod.example.test",
        SECRET: json.dumps({"origin": staging, "accounts": accounts}),
    }.items():
        monkeypatch.setenv(key, value)
    return module


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_ACTIONS", ""), ("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "push"),
    ("MOBE_STAGING_ISSUER", "https://other.example.test"),
    ("MOBE_PROD_ISSUER", "https://staging.example.test"),
    ("MOBE_PROD_ISSUER", "https://staging.example.test:443"),
    (SECRET, "sensitive"),
])
def test_reject_before_subprocess(dm, monkeypatch, tmp_path, capsys, key, value):
    monkeypatch.setenv(key, value)
    execute = Mock()
    monkeypatch.setattr(dm, "execute", execute)
    assert dm.main() == 3
    execute.assert_not_called()
    result = (tmp_path / "result.json").read_text()
    assert json.loads(result)["status"] == "BLOCKED"
    assert json.loads(result)["code"] in {"DEV_DISPATCH_REQUIRED", "STAGING_SETUP_INVALID"}
    assert "sensitive" not in result + str(capsys.readouterr())


def test_only_two_slots_and_no_unfiltered_diagnostics(dm, monkeypatch, tmp_path, capsys):
    calls = []

    def fail(config, evidence):
        calls.append(([a.index for a in config.accounts], SECRET in os.environ))
        raise RuntimeError("sensitive")

    monkeypatch.setattr(dm, "execute", fail)
    assert dm.main() == 1
    assert calls == [([0, 1], False)]
    result = (tmp_path / "result.json").read_text()
    assert json.loads(result)["status"] == "FAIL"
    assert "sensitive" not in result + str(capsys.readouterr())


def report(phase="exchange", **changes):
    return dict({
        "status": "PASS", "step": "complete",
        "sendRequestsA": int(phase == "exchange"), "sendRequestsB": int(phase == "exchange"),
        "sentA": phase == "exchange", "sentB": phase == "exchange",
        "receivedA": phase != "revoked", "receivedB": phase != "revoked",
        "historyA": phase != "revoked", "historyB": phase != "revoked",
        "messageIdSha256A": None if phase == "revoked" else "a" * 64,
        "messageIdSha256B": None if phase == "revoked" else "b" * 64,
        "needsDaemonProbe": phase == "revoked", "refused": False,
    }, **changes)


@pytest.mark.parametrize(("phase", "changes"), [
    ("exchange", {"sendRequestsA": 2}), ("exchange", {"sentB": 1}),
    ("exchange", {"receivedB": False}), ("exchange", {"messageIdSha256A": None}),
    ("history", {"historyA": False}), ("history", {"sendRequestsB": 1}),
    ("revoked", {"needsDaemonProbe": False}), ("revoked", {"refused": True}),
])
def test_false_browser_success(dm, phase, changes):
    with pytest.raises(AssertionError):
        dm.parse_report(json.dumps(report(phase, **changes)), segment=phase, exit_code=0)


def test_browser_wire_and_restart_comparison(dm):
    raw = json.dumps(report())
    for text, rc in [(raw, 1), (raw + "\n" + raw, 0), ('{"status":"FAIL",' + raw[1:], 0)]:
        with pytest.raises((AssertionError, ValueError)):
            dm.parse_report(text, segment="exchange", exit_code=rc)
    verdict, safe = dm.parse_report(raw, segment="exchange", exit_code=0)
    assert "sensitive" not in repr((verdict, safe))
    with pytest.raises(AssertionError):
        dm.check_history(safe, report("history", messageIdSha256A="c" * 64))


def test_partial_creation_cleanup(dm, monkeypatch):
    calls = []
    orgs = []

    def request(daemon, method, params, **kwargs):
        assert_valid_daemon_request_params(method, params)
        calls.append(method)
        if method == "org.list":
            return {"ok": True, "orgs": orgs}
        if method == "org.create":
            orgs.append({**params, "org": "group-" + params["spaceId"], "authorityDevice": True})
            return {"existed": False, "spaceId": params["spaceId"], "devicePublished": True}
        if method == "org.request_policy.set":
            raise dm.RequestPortError("AUTHORITY_UNREACHABLE", "sensitive")
        pytest.fail(method)

    def cleanup(daemon, org, **kwargs):
        assert org == orgs[0]["org"]
        calls.append("cleanup")
        orgs.clear()

    monkeypatch.setattr(dm, "daemon_request", request)
    monkeypatch.setattr(dm, "cleanup_org_on_authority", cleanup)
    with pytest.raises(dm.RequestPortError), ExitStack() as stack:
        dm.create_org(stack, object(), "temporary")
    assert calls.count("org.create") == 1 and calls.count("cleanup") == 1


def test_roster_cannot_use_display_name_as_uid(dm, monkeypatch):
    members = [{"space_id": "space", "user": "user:first", "uidRef": A}, {"space_id": "space", "user": "user:second", "uidRef": B}]
    monkeypatch.setattr(dm, "daemon_request", lambda *_: {"members": members})
    assert dm.roster(None, "space", (A, B)) == ("first", "second")
    members[1]["uidRef"] = A
    assert not dm.roster(None, "space", (A, B))


@pytest.mark.parametrize("outcome", [
    "TARGET_UNRESOLVED", "IPC_TIMEOUT", "INVALID_ARGUMENT", "accepted", "wrong-target", "delivery-attempt",
])
def test_only_explicit_refusal_counts_and_no_retry(dm, monkeypatch, outcome):
    calls = []

    def request(daemon, method, params):
        calls.append(method)
        assert_valid_daemon_request_params(method, params)
        assert params["from"] == "user:" + A and params["to"] == ["user:" + B]
        if outcome == "accepted":
            return {"ok": True}
        if outcome == "wrong-target":
            raise dm.RequestPortError("TARGET_UNRESOLVED", "sensitive", {"target": "user:" + A})
        if outcome == "delivery-attempt":
            raise dm.RequestPortError("TARGET_UNRESOLVED", "sensitive", {"target": "user:" + B, "messageId": "id"})
        raise dm.RequestPortError(outcome, "sensitive", {"target": "user:" + B})

    monkeypatch.setattr(dm, "daemon_request", request)
    if outcome == "TARGET_UNRESOLVED":
        dm.refuse_once(None, A, B)
    else:
        with pytest.raises((AssertionError, dm.RequestPortError)):
            dm.refuse_once(None, A, B)
    assert calls == ["message.send"]


@pytest.mark.parametrize("mutated", ["inbox", "outbox", "outbox.list", "history", "unavailable"])
def test_readback_rejects_insertion_or_unknown(dm, monkeypatch, mutated):
    original = [{"messageId": c, "message": c, "from": "user:" + sender, "to": "user:" + peer}
                for c, sender, peer in [("a", A, B), ("b", B, A)]]
    changed = False

    def request(daemon, method, params):
        assert_valid_daemon_request_params(method, params)
        if method == "message.query":
            rows = [{"messageId": "extra"}] if changed and params["view"] == mutated else []
            return {"ok": True, "actor": params["from"], "view": params["view"], "entries": rows}
        if method == "outbox.list":
            return {"ok": True, "entries": [{"messageId": "extra"}] if changed and mutated == method else []}
        if method == "conversations.list":
            return {"ok": True, "recordAvailable": True, "participant": params["from"], "nextCursor": None,
                    "conversations": [{"conversationId": "c." + "a" * 26, "peer": "user:" + (B if daemon == 0 else A)}]}
        assert method == "conversations.history"
        extra = [{**original[0], "messageId": "extra"}] if changed and mutated == "history" else []
        return {"ok": True, "conversationId": "c." + "a" * 26, "entries": original + extra,
                "nextCursor": None, "pageCompleteness": "complete",
                "recordAvailable": not (changed and mutated == "unavailable")}

    monkeypatch.setattr(dm, "daemon_request", request)
    payload = dict(uidA=A, uidB=B, bodyA="a", bodyB="b")
    hashes = {f"messageIdSha256{c.upper()}": hashlib.sha256(c.encode()).hexdigest() for c in "ab"}
    before = dm.snapshot((0, 1), payload, hashes)
    changed = True
    with pytest.raises(AssertionError):
        assert dm.snapshot((0, 1), payload, hashes) == before


def test_bridge_requires_live_pid_even_for_well_formed_success(tmp_path):
    import sys

    sys_path = str(RUNNER.parent)
    sys.path.insert(0, sys_path)
    try:
        import _org_network_membership_gui_bridge as bridge
    finally:
        sys.path.remove(sys_path)
    script = tmp_path / "probe.py"
    script.write_text("import sys\nprint(sys.stdin.readline().strip())\n")
    parser = Mock(return_value=(bridge.SegmentVerdict("exchange", "PASS"), {}))
    verdict, _ = bridge.invoke_browser_acceptance(
        script, command_prefix=[sys.executable], segment="exchange", stdin_payload={"phase": "exchange"},
        browser_root=tmp_path / "browser", protected=set(), report_parser=parser, require_chromium_pid=True,
    )
    parser.assert_called_once()
    assert verdict.status == "FAIL"


def test_retained_default_never_deleted_or_logged_in(dm, monkeypatch):
    tracker = Mock()
    tracker.ensure_account_before_login.side_effect = [
        None, dm.RegistryFatalFailure("sensitive", code="DEFAULT_ORG_LEFTOVER"),
    ]
    with pytest.raises(dm.PrerequisiteUnavailable):
        dm.preflight_defaults(tracker, dm.validate_preconditions(os.environ), set())
    assert [call.args[1].index for call in tracker.ensure_account_before_login.call_args_list] == [0, 1]
    tracker.prepare_account_before_login.assert_not_called()
    tracker.cleanup_run_created_default.assert_not_called()


def test_both_epochs_must_change_on_same_devices(dm):
    daemons = [Mock(node_id=f"d{n}") for n in range(2)]
    for n, daemon in enumerate(daemons):
        daemon.ps.return_value = {"daemon": {"epoch": f"epoch{n}", "nodeId": daemon.node_id, "running": True}}
    before = dm.epochs(daemons)
    daemons[0].ps.return_value["daemon"]["epoch"] = "new"
    with pytest.raises(AssertionError):
        dm.check_restart(before, dm.epochs(daemons))
    daemons[1].ps.return_value["daemon"]["epoch"] = "newer"
    dm.check_restart(before, dm.epochs(daemons))
    daemons[1].ps.return_value["daemon"]["nodeId"] = "different"
    with pytest.raises(AssertionError):
        dm.epochs(daemons)


@pytest.mark.parametrize("reason", ["existing", "fatal"])
def test_no_deletion_on_unowned_or_unknown_registry_state(dm, monkeypatch, reason):
    rows = []

    def request(daemon, method, params, **kwargs):
        if method == "org.list":
            return {"ok": True, "orgs": rows}
        if method == "org.create":
            rows.append({**params, "org": "group-" + params["spaceId"], "authorityDevice": True})
            return {**params, "existed": reason == "existing", "devicePublished": True}
        if method == "org.request_policy.set":
            raise dm.RegistryFatalFailure("sensitive", code="ORG_REGISTRY_UNAVAILABLE")
        pytest.fail(method)

    cleanup = Mock()
    monkeypatch.setattr(dm, "daemon_request", request)
    monkeypatch.setattr(dm, "cleanup_org_on_authority", cleanup)
    with pytest.raises(AssertionError), ExitStack() as stack:
        dm.create_org(stack, object(), "temporary")
    cleanup.assert_not_called()


def test_browser_rejects_unrecognized_step_and_validates_revocation_modes(dm):
    for changes in [{"needsDaemonProbe": True}, {"needsDaemonProbe": False, "refused": True, "sendRequestsA": 1}]:
        verdict, _ = dm.parse_report(json.dumps(report("revoked", **changes)), segment="revoked", exit_code=0)
        assert verdict.status == "PASS"
    with pytest.raises(AssertionError):
        dm.parse_report(json.dumps(report(step="sensitive")), segment="exchange", exit_code=0)


@pytest.mark.parametrize(("step", "code"), [
    ("defaults", "DEFAULT_ORG_LEFTOVER"), ("browser", "BROWSER_UNAVAILABLE"),
])
def test_blocked_reasons_are_fixed(dm, monkeypatch, tmp_path, step, code):
    def blocked(config, evidence):
        evidence["step"] = step
        raise dm.PrerequisiteUnavailable("sensitive", item=code)

    monkeypatch.setattr(dm, "execute", blocked)
    assert dm.main() == 3
    result = (tmp_path / "result.json").read_text()
    assert json.loads(result)["code"] == code
    assert "sensitive" not in result
