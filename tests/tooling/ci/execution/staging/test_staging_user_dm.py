"""Offline staging DM policy and failure cases. No real login, services, or browser."""

import base64
import hashlib
import importlib.util
import json
import os
from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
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
    assert "env" not in workflow and str(workflow).count("secrets.") == 2
    (job,) = policy.jobs_of(workflow).values()
    assert job["if"] == "github.ref == 'refs/heads/dev'"
    assert job["environment"] == "staging" and job["runs-on"] == "ubuntu-latest"
    assert not {"env", "permissions", "continue-on-error"} & job.keys()
    steps = job["steps"]
    (original,) = policy.jobs_of(previous).values()
    assert steps[:-4] == original["steps"][:-2]
    recover, pause, run, upload = steps[-4:]
    assert recover["run"] == run["run"] + " --recover"
    assert recover["env"] == run["env"]
    assert pause["run"] == "sleep 601" and "env" not in pause
    for step in (recover, pause, run):
        assert not {"if", "continue-on-error"} & step.keys()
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
        "GITHUB_RUN_ID": "12345", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "staging-user-dm",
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
    seed_recovery(tmp_path)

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
    seed_recovery(tmp_path)
    def blocked(config, evidence):
        evidence["step"] = step
        raise dm.PrerequisiteUnavailable("sensitive", item=code)

    monkeypatch.setattr(dm, "execute", blocked)
    assert dm.main() == 3
    result = (tmp_path / "result.json").read_text()
    assert json.loads(result)["code"] == code
    assert "sensitive" not in result


SPACE = "12345678-1234-4234-8234-123456789abc"
SECOND = "bbbbbbbb-1234-4234-8234-123456789abc"
START_MS = int(datetime.fromisoformat("2026-12-16T07:07:04Z").timestamp() * 1000)
END_MS = int(datetime.fromisoformat("2026-12-16T07:10:25Z").timestamp() * 1000)


COMMON_CHECKS = (
    "sourceMatches defaultAbsentA defaultAbsentB slotsOk registryHealthy identityA identityB "
    "distinctAccounts distinctTokens registryListOk listStatusOk listEnvelopeOk listArrayOk"
).split()
GROUP_CHECKS = (
    "rowObjectOk rowFieldsOk uuidOk typeOk createdAtOk singleCandidate groupType creatorIsA bMember "
    "bCreatorRedacted sameType sameAddress sameCreatedAt createdInWindow locatorValid "
    "issuerMatches spaceMatches unchangedBeforeWrite removalConfirmed onlyARemains deletionConfirmed bothEmpty"
).split()


def expected_diagnostics(found):
    http = {"defaultA": 4, "defaultB": 4, "listA": 2, "listB": 2}
    if found:
        http.update(dict.fromkeys(("recheckA", "recheckB", "remove", "afterRemoveA", "afterRemoveB",
                                   "delete", "afterDeleteA", "afterDeleteB"), 2))
    return {
        "checks": dict.fromkeys(COMMON_CHECKS + (GROUP_CHECKS if found else []), True),
        "notEvaluated": {} if found else dict.fromkeys(GROUP_CHECKS, True),
        "counts": {"candidateCountA": int(found), "candidateCountB": int(found)},
        "httpClass": http,
    }


def recovery_record(found):
    return {
        "diagnostics": expected_diagnostics(found),
        "status": "PASS", "priorRunId": "49740421905", "runId": "12345", "runAttempt": "1",
        "orgIdSha256": hashlib.sha256(SPACE.encode()).hexdigest() if found else None,
        "memberCountBefore": "UNKNOWN", "memberCountAfter": "UNKNOWN",
        "observedSlotCountBefore": 2 if found else 0,
        "observedSlotCountAfterRemoval": 1 if found else None, "observedSlotCountAfter": 0,
    }


def seed_recovery(tmp_path, **changes):
    prior = {"step": "recover", "status": "PASS", "sha": SHA, "recovery": recovery_record(False)}
    prior["recovery"].update(changes)
    (tmp_path / "result.json").write_text(json.dumps(prior))


def locator(space=SPACE, issuer="https://staging.example.test"):
    wire = {"orgId": space, "issuer": issuer, "authorityServerPublic": "nodekey:" + "1" * 64,
            "mailboxId": "synthetic"}
    encoded = json.dumps(wire, separators=(",", ":"), sort_keys=True).encode()
    return "mobe-org:v2:" + base64.urlsafe_b64encode(encoded).decode().rstrip("=")


@pytest.fixture
def registry(dm, monkeypatch):
    import _org_network_membership_defaults as defaults
    import _org_network_membership_registry as api

    row = {"id": SPACE, "creator": A[2:], "createdAt": START_MS + 5000, "type": "group", "joinAddress": locator()}
    state = SimpleNamespace(
        rows=[[row], [dict(row, creator=None)]], subjects=[A[2:], B[2:]], retained=None, fault=None,
        reads=[], writes=[], events=[],
    )

    def mint(issuer, account, **kwargs):
        assert account.index in (0, 1)
        return str(account.index)

    def uid(issuer, account, *, access_token, **kwargs):
        assert access_token == str(account.index)
        return state.subjects[account.index]

    def request(url, *, method, headers, body):
        state.home = os.environ.get("HOME")
        index = int(headers["authorization"].removeprefix("Bearer "))
        assert url.startswith("https://staging.example.test" + api.REGISTRY_BASE_PATH)
        route = url.split(api.REGISTRY_BASE_PATH)[1]
        state.events.append((method, index, route))
        if method == "GET":
            state.reads.append(index)
            if route == "/orgs/default":
                if state.retained == index:
                    return 200, {"org": dict(row, type="personal", creator=state.subjects[index])}, []
                return 404, {"error": "org_not_found"}, []
            assert route == "/orgs"
            if state.fault == "list-forbidden":
                return 403, {"error": "sensitive"}, []
            if state.fault == "list-redirect":
                return 302, {"error": "sensitive"}, []
            if state.fault == "list-array":
                return 200, {"orgs": "sensitive"}, []
            if state.fault == "list-shape":
                return 200, {"orgs": [], "sensitive": 1}, []
            if state.fault == "no-response":
                raise OSError("sensitive")
            if state.fault == "fatal":
                return 500, {"error": "sensitive"}, []
            if state.fault == "changed" and state.events.count(("GET", index, route)) > 1:
                return 200, {"orgs": []}, []
            return 200, {"orgs": [dict(x) if isinstance(x, dict) else x for x in state.rows[index]]}, []
        assert method == "POST" and index == 0
        state.writes.append(route)
        if route == f"/orgs/{SPACE}/members/remove":
            assert json.loads(body) == {"memberUid": B[2:]}
            if state.fault == "interrupt-remove":
                raise KeyboardInterrupt
            if state.fault == "fatal-remove":
                return 500, {"error": "sensitive"}, []
            if state.fault != "still-member":
                state.rows[1].clear()
            if state.fault == "creator-changed":
                row["creator"] = B[2:]
            member = A if state.fault == "bad-remove" else B
            return 200, {"orgId": SPACE, "memberUid": member[2:], "deleted": True}, []
        assert route == f"/orgs/{SPACE}/delete" and json.loads(body) == {}
        if state.fault == "interrupt-delete":
            raise KeyboardInterrupt
        if state.fault != "still-present":
            state.rows[0].clear()
        return 200, {"id": SPACE, "deleted": state.fault != "bad-delete"}, []

    monkeypatch.setattr(api, "mint_mobe_access_token", mint)
    monkeypatch.setattr(defaults, "verified_account_uid", uid)
    monkeypatch.setattr(api, "default_http_request", request)
    monkeypatch.setattr(dm, "resolve_mobe", lambda: SimpleNamespace(src_dir=dm.REPO_ROOT, tree_head=SHA))
    monkeypatch.setattr(dm, "execute", Mock(side_effect=AssertionError("unexpected normal execution")))
    return state


@pytest.mark.parametrize("found", [False, True])
def test_recover_and_bind_normal_run_even_on_gui_failure(dm, registry, monkeypatch, tmp_path, capsys, found):
    if not found:
        registry.rows = [[], []]
    secret = os.environ[SECRET]
    assert dm.main(["--recover"]) == 0
    dm.execute.assert_not_called()
    assert registry.writes == ([f"/orgs/{SPACE}/members/remove", f"/orgs/{SPACE}/delete"] if found else [])
    assert set(registry.reads) == {0, 1}
    assert registry.rows == [[], []]
    assert len(registry.events) == (12 if found else 4)
    path = tmp_path / "result.json"
    prior = json.loads(path.read_text())
    assert prior == {"step": "recover", "status": "PASS", "sha": SHA, "recovery": recovery_record(found)}
    monkeypatch.setenv(SECRET, secret)
    dm.execute.side_effect = dm.RequestPortError("GUI_HOST_INVALID", "sensitive")
    assert dm.main([]) == 1
    dm.execute.assert_called_once()
    result = json.loads(path.read_text())
    assert result["status"] == "FAIL" and result["code"] == "GUI_HOST_INVALID"
    assert result["recovery"] == prior["recovery"]
    output = str(capsys.readouterr())
    assert not any(value in path.read_text() + output for value in
                   (SPACE, A[2:], B[2:], "sensitive", "synthetic", "mobe-org:", "@"))


@pytest.mark.parametrize("case", [
    "multiple", "partial", "other-creator", "same-identity", "foreign-issuer", "wrong-space", "unpublished",
    "unredacted", "invalid-uuid", "before", "after", "malformed", "wrong-date", "different-date", "personal",
    "changed", "extra-field", "default-A", "default-B", "fatal", "list-forbidden", "list-shape", "list-array", "list-redirect",
    "invalid-type", "different-type", "different-space", "different-address", "no-response",
])
def test_recover_unproven_or_default_never_writes(dm, registry, tmp_path, case):
    a, b = (rows[0] for rows in registry.rows)
    if case == "multiple":
        for rows in registry.rows:
            rows.append(dict(rows[0], id=SECOND, joinAddress=locator(SECOND)))
    elif case == "partial":
        registry.rows[1].clear()
    elif case == "other-creator":
        a["creator"] = B[2:]
    elif case == "same-identity":
        registry.subjects[1] = registry.subjects[0]
    elif case in ("foreign-issuer", "wrong-space", "unpublished"):
        a["joinAddress"] = b["joinAddress"] = {
            "foreign-issuer": locator(issuer="https://foreign.invalid"), "wrong-space": locator(SECOND),
            "unpublished": None,
        }[case]
    elif case == "unredacted":
        b["creator"] = A[2:]
    elif case == "invalid-type":
        b["type"] = "sensitive"
    elif case == "different-type":
        b["type"] = "personal"
    elif case == "different-space":
        b["id"] = SECOND
    elif case == "different-address":
        b["joinAddress"] = None
    elif case == "invalid-uuid":
        a["id"] = b["id"] = SPACE.upper()
    elif case in ("before", "after", "wrong-date"):
        a["createdAt"] = b["createdAt"] = {"before": START_MS - 1, "after": END_MS + 1, "wrong-date": True}[case]
    elif case == "different-date":
        b["createdAt"] += 1
    elif case == "personal":
        a["type"] = b["type"] = "personal"
    elif case == "extra-field":
        a["extra"] = "sensitive"
    elif case == "malformed":
        registry.rows[1].append(None)
    elif case.startswith("default-"):
        registry.retained = int(case.endswith("B"))
    else:
        registry.fault = case
    assert dm.main(["--recover"]) == (1 if case in ("fatal", "no-response") else 3)
    assert not registry.writes
    dm.execute.assert_not_called()
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["recovery"]["status"] == "UNKNOWN"
    check = {
        "multiple": "singleCandidate", "partial": "singleCandidate", "other-creator": "creatorIsA",
        "same-identity": "distinctAccounts", "foreign-issuer": "issuerMatches", "wrong-space": "spaceMatches",
        "unpublished": "locatorValid", "unredacted": "bCreatorRedacted", "invalid-uuid": "uuidOk",
        "before": "createdInWindow", "after": "createdInWindow", "malformed": "rowObjectOk",
        "wrong-date": "createdAtOk", "different-date": "sameCreatedAt", "personal": "groupType",
        "changed": "unchangedBeforeWrite", "extra-field": "rowFieldsOk", "default-A": "defaultAbsentA",
        "default-B": "defaultAbsentB", "fatal": "registryListOk", "list-forbidden": "registryListOk",
        "list-shape": "listEnvelopeOk", "list-array": "listArrayOk", "list-redirect": "listStatusOk", "invalid-type": "typeOk", "different-type": "sameType",
        "different-space": "bMember", "different-address": "sameAddress", "no-response": "registryListOk",
    }[case]
    diag = result["recovery"]["diagnostics"]
    assert diag["checks"][check] is False and check not in diag["notEvaluated"]
    assert set(diag["checks"]) | set(diag["notEvaluated"]) == set(COMMON_CHECKS + GROUP_CHECKS)
    assert diag["notEvaluated"]["removalConfirmed"] and "remove" not in diag["httpClass"]
    assert all(type(v) in (bool, int) for section in diag.values() for v in section.values())
    assert not any(token in json.dumps(diag) for token in (SPACE, A[2:], B[2:], "sensitive", "synthetic", "mobe-org:"))
    if case in ("multiple", "partial"):
        assert diag["counts"] == {"candidateCountA": len(registry.rows[0]), "candidateCountB": len(registry.rows[1])}
    if case.startswith("list-"):
        assert diag["checks"]["registryListOk"] is False and "listB" not in diag["httpClass"]
    if case == "list-redirect":
        assert diag["httpClass"]["listA"] == 3
    if case in ("fatal", "no-response", "list-forbidden"):
        assert diag["httpClass"]["listA"] == {"fatal": 5, "no-response": 0, "list-forbidden": 4}[case]
        assert "listB" not in diag["httpClass"]
    if case.startswith("default-"):
        assert diag["httpClass"]["default" + case[-1]] == 2
        assert result["code"] == "DEFAULT_ORG_LEFTOVER"
    if case == "fatal":
        assert registry.events[-1] == ("GET", 0, "/orgs")
    assert "sensitive" not in json.dumps(result)


@pytest.mark.parametrize("fault", [
    "bad-remove", "still-member", "creator-changed", "bad-delete", "still-present", "fatal-remove",
])
def test_no_retry_or_unverified_deletion_after_partial_cleanup(dm, registry, tmp_path, fault):
    registry.fault = fault
    assert dm.main(["--recover"]) != 0
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["recovery"]["status"] == "UNKNOWN"
    assert result["recovery"]["orgIdSha256"] == recovery_record(True)["orgIdSha256"]
    assert len(registry.writes) == (2 if fault in ("bad-delete", "still-present") else 1)
    diag = result["recovery"]["diagnostics"]
    failed = {"bad-remove": "removalConfirmed", "still-member": "onlyARemains",
              "creator-changed": "onlyARemains", "bad-delete": "deletionConfirmed",
              "still-present": "bothEmpty", "fatal-remove": "removalConfirmed"}[fault]
    assert diag["checks"][failed] is False
    assert diag["httpClass"]["remove"] == (5 if fault == "fatal-remove" else 2)
    assert ("delete" in diag["httpClass"]) == (len(registry.writes) == 2)
    if fault == "fatal-remove":
        assert registry.events[-1][0] == "POST"


@pytest.mark.parametrize("fault", [
    "missing", "runId", "runAttempt", "sha", "invalid", "extra", "count", "status", "duplicate", "replayed",
    "injected", "false-guard", "wrong-class",
])
def test_normal_requires_same_successful_recovery(dm, monkeypatch, tmp_path, capsys, fault):
    path = tmp_path / "result.json"
    if fault != "missing":
        seed_recovery(tmp_path)
        data = json.loads(path.read_text())
        if fault in ("runId", "runAttempt"):
            data["recovery"][fault] = "42"
        elif fault == "sha":
            data["sha"] = "a" * 40
        elif fault == "extra":
            data["recovery"]["sensitive"] = True
        elif fault == "count":
            data["recovery"]["observedSlotCountBefore"] = False
        elif fault == "status":
            data["recovery"]["status"] = "UNKNOWN"
        elif fault == "injected":
            data["recovery"]["diagnostics"]["checks"]["sensitive"] = True
        elif fault == "false-guard":
            data["recovery"]["diagnostics"]["checks"]["identityA"] = False
        elif fault == "wrong-class":
            data["recovery"]["diagnostics"]["httpClass"]["listA"] = 5
        elif fault == "replayed":
            data["step"] = "complete"
        text = json.dumps(data)
        if fault == "invalid":
            text = "sensitive"
        elif fault == "duplicate":
            text = '{"sha":"sensitive",' + text[1:]
        path.write_text(text)
    execute = Mock()
    monkeypatch.setattr(dm, "execute", execute)
    assert dm.main([]) == 3
    execute.assert_not_called()
    assert "sensitive" not in str(capsys.readouterr())


@pytest.mark.parametrize("fault", [
    "gui", "fatal", "teardown-fatal", "org-failed", "registry-retained", "defaults", "daemons", "relay",
    "bootstrap", "wrong-authority",
])
def test_gui_failure_retains_original_with_verified_cleanup(dm, registry, tmp_path, monkeypatch, fault):
    registry.rows = [[], []]
    daemons = []
    rows = []
    relay = Mock()
    relay.poll.return_value = None if fault == "relay" else 0
    stop_relay = Mock()
    stop = Mock()
    defaults = Mock()
    final = Mock()
    if fault == "defaults":
        final.side_effect = dm.RegistryFatalFailure("sensitive", code="REGISTRY_API_FAILED")

    def isolated(executable, root, slot, **kwargs):
        proc = Mock()
        proc.poll.return_value = None if fault == "bootstrap" else 0
        daemon = SimpleNamespace(
            root=root, node_id=slot, env={}, wait_stopped=Mock(), _e2e_bootstrap_proc=proc,
        )
        if fault == "daemons":
            daemon.wait_stopped.side_effect = TimeoutError("sensitive")
        daemons.append(daemon)
        return daemon

    def login(daemon, profile, binary, account, **kwargs):
        return SimpleNamespace(owner="AB"[account.index], user_id=registry.subjects[account.index])

    def request(daemon, method, params, **kwargs):
        if method == "org.list":
            return {"ok": True, "orgs": rows}
        if method == "org.create":
            rows.append({**params, "org": "group-" + params["spaceId"], "authorityDevice": fault != "wrong-authority"})
            return {"existed": False, "spaceId": params["spaceId"], "devicePublished": True}
        if method == "org.request_policy.set":
            return {}
        if method == "org.address":
            return {"address": locator(rows[0]["spaceId"])}
        pytest.fail(method)

    def cleanup(authority, org, **kwargs):
        assert authority is daemons[0] and org == rows[0]["org"]
        if fault == "teardown-fatal":
            raise dm.RegistryFatalFailure("sensitive", code="REGISTRY_API_FAILED")
        if fault != "org-failed":
            rows.clear()
        if fault == "registry-retained":
            registry.rows[1].append({"id": org.removeprefix("group-"), "type": "group", "creator": None,
                                     "createdAt": START_MS, "joinAddress": None})

    def browser(phase, daemons, root, payload, protected, evidence):
        evidence["step"] = phase
        if fault == "fatal":
            raise dm.RegistryFatalFailure("sensitive", code="ORG_REGISTRY_UNAVAILABLE")
        raise dm.RequestPortError("GUI_HOST_INVALID", "sensitive")

    org_cleanup = Mock(side_effect=cleanup)
    monkeypatch.setitem(dm.TAILCAT, "_start_labrelay", lambda _: (relay, {}))
    monkeypatch.setitem(dm.TAILCAT, "_stop_labrelay", stop_relay)
    for key, fn in {
        "free_tcp_endpoint": Mock(), "IsolatedDaemon": isolated, "build_browser_child_env": lambda _: {},
        "staging_login_account": login, "configure_and_start_daemon": Mock(), "require_tailcat_forwarding_isolation": Mock(),
        "daemon_request": request, "join_via_org_request": lambda *_: (True, None, None),
        "verify_pair": lambda *_: ("A", "B"), "epochs": Mock(), "browser": browser,
        "cleanup_org_on_authority": org_cleanup, "cleanup_segment_defaults": defaults, "verify_final_defaults": final,
        "stop_daemons": stop,
    }.items():
        monkeypatch.setattr(dm, key, fn)
    seed_recovery(tmp_path)
    monkeypatch.setattr(dm, "execute", lambda config, evidence: dm.run_pair(
        tmp_path, RUNNER, config, set(), dm.RunDefaultTracker(), evidence,
    ))
    assert dm.main() == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "FAIL" and result["step"] == "exchange"
    assert result["code"] == ("ORG_REGISTRY_UNAVAILABLE" if fault == "fatal" else "GUI_HOST_INVALID")
    assert result["joined"] is True
    assert "sensitive" not in json.dumps(result)
    assert not registry.writes
    stop.assert_called_once_with(daemons[::-1])
    stop_relay.assert_called_once_with(relay)
    ledger = result["cleanupDetails"]
    assert ledger["daemons"] == ("FAIL" if fault in ("daemons", "bootstrap") else "PASS")
    assert ledger["relay"] == ("FAIL" if fault == "relay" else "PASS")
    assert org_cleanup.call_count == int(fault not in ("fatal", "wrong-authority"))
    if fault in ("fatal", "teardown-fatal"):
        defaults.assert_not_called()
        final.assert_not_called()
        assert ledger["defaults"] == "BLOCKED" and ledger["org"] != "PASS"
    else:
        defaults.assert_called_once()
        final.assert_called_once()
        assert ledger["defaults"] == ("FAIL" if fault == "defaults" else "PASS")
        assert ledger["org"] == ("FAIL" if fault in ("org-failed", "registry-retained", "wrong-authority") else "PASS")
    assert (result["cleanup"] == "PASS") == (fault == "gui")


@pytest.mark.parametrize("fault", ["interrupt-remove", "interrupt-delete"])
def test_recovery_checkpoint_precedes_each_mutation(dm, registry, tmp_path, fault):
    registry.fault = fault
    with pytest.raises(KeyboardInterrupt):
        dm.main(["--recover"])
    data = json.loads((tmp_path / "result.json").read_text())
    assert data["status"] != "PASS"
    record = data["recovery"]
    assert record["status"] == "UNKNOWN"
    assert record["orgIdSha256"] == recovery_record(True)["orgIdSha256"]
    assert record["observedSlotCountBefore"] == 2
    assert record["observedSlotCountAfterRemoval"] == (1 if fault == "interrupt-delete" else None)
    assert record["observedSlotCountAfter"] is None


def test_receipt_consumed_before_normal_work(dm, monkeypatch, tmp_path):
    seed_recovery(tmp_path)
    monkeypatch.setattr(dm, "execute", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        dm.main([])
    data = json.loads((tmp_path / "result.json").read_text())
    assert data["status"] != "PASS" and data["step"] != "recover"
    assert data["recovery"] == recovery_record(False)


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_JOB", "other"), ("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "pull_request"),
    ("GITHUB_RUN_ID", ""), ("GITHUB_RUN_ATTEMPT", "0"), ("GITHUB_SHA", "a" * 40),
    ("MOBE_PROD_ISSUER", "https://staging.example.test"), ("MOBE_E2E_ARTIFACTS", ""),
])
def test_no_recovery_outside_bound_dispatch(dm, registry, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    assert dm.main(["--recover"]) != 0
    assert not registry.events


def test_recovery_isolated_and_no_reuse(dm, registry, monkeypatch, tmp_path):
    home = os.environ["HOME"]
    secret = os.environ[SECRET]
    registry.rows = [[], []]
    assert dm.main(["--recover"]) == 0
    assert registry.home != home and os.environ["HOME"] == home
    original = (tmp_path / "result.json").read_bytes()
    monkeypatch.setenv(SECRET, secret)
    registry.events.clear()
    assert dm.main(["--recover"]) != 0
    assert not registry.events
    assert (tmp_path / "result.json").read_bytes() == original


def test_remaining_b_membership_fails_even_after_successful_exercise(dm, registry, monkeypatch):
    registry.rows[0].clear()
    evidence = {"cleanupDetails": {}}
    relay = Mock()
    relay.poll.return_value = 0
    monkeypatch.setitem(dm.TAILCAT, "_stop_labrelay", Mock())
    monkeypatch.setattr(dm, "stop_pair", Mock())
    monkeypatch.setattr(dm, "cleanup_segment_defaults", Mock())
    monkeypatch.setattr(dm, "verify_final_defaults", Mock())
    with pytest.raises(AssertionError):
        dm.finish_pair(ExitStack(), [], relay, dm.RunDefaultTracker(), dm.configuration(), set(), evidence, None)
    assert evidence["cleanup"] == "FAIL"
    assert evidence["cleanupDetails"] == {"org": "FAIL", "defaults": "PASS", "daemons": "PASS", "relay": "PASS"}
    assert not registry.writes

@pytest.mark.parametrize("guard", [
    "slotsOk", "registryHealthy", "identityA", "identityB", "distinctTokens", "sourceMatches",
])
def test_unverified_recovery_prerequisite(dm, registry, tmp_path, monkeypatch, guard):
    import _org_network_membership_defaults as defaults

    if guard == "sourceMatches":
        monkeypatch.setattr(dm, "resolve_mobe", lambda: SimpleNamespace(tree_head="sensitive"))
    elif guard in ("identityA", "identityB"):
        original = defaults.verified_account_uid

        def resolve(issuer, account, **params):
            if account.index == int(guard.endswith("B")):
                raise OSError("sensitive")
            return original(issuer, account, **params)

        monkeypatch.setattr(defaults, "verified_account_uid", resolve)
    else:
        original = dm.recover_prior

        def prior(tracker, config, *args):
            if guard == "slotsOk":
                config = dm.replace(config, accounts=config.accounts[::-1])
            elif guard == "registryHealthy":
                tracker.record_fatal(dm.RegistryFatalFailure("sensitive", code="REGISTRY_API_FAILED"))
            else:
                monkeypatch.setattr(tracker, "token_for", lambda *a, **k: "sensitive")
                monkeypatch.setattr(defaults, "verified_account_uid", lambda issuer, account, **k: registry.subjects[account.index])
            return original(tracker, config, *args)

        monkeypatch.setattr(dm, "recover_prior", prior)
    assert dm.main(["--recover"]) != 0
    text = (tmp_path / "result.json").read_text()
    diag = json.loads(text)["recovery"]["diagnostics"]
    assert diag["checks"][guard] is False and diag["notEvaluated"]["registryListOk"]
    assert "sensitive" not in text and not registry.writes
