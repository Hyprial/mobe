"""KP-463 staging GUI acceptance. Only dev workflow_dispatch supplies the two slots."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import time
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE
from mobe.daemon import NetworkProfile
from mobe.kernel import RequestPortError, is_user_id_segment

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint, resolve_mobe, short_temp_root
from _org_network_membership_auth import (
    STAGING_ACCOUNTS_ENV, PreconditionConfig, PrerequisiteUnavailable, RegistryFatalFailure,
    SegmentVerdict, staging_login_account, validate_preconditions,
)
from _org_network_membership_defaults import RunDefaultTracker, verify_final_defaults
from _org_network_membership_device_start import configure_and_start_daemon
from _org_network_membership_fixtures import staging_fixture_run
from _org_network_membership_gui_bridge import (
    REPO_ROOT, _unique_object_pairs, build_browser_child_env, invoke_browser_acceptance,
    start_isolated_gui_host, stop_gui_host,
)
from _org_network_membership_probes import (
    TAILCAT, ScenarioTimeout, cleanup_org_on_authority, daemon_request, is_daemon_registry_fatal,
    join_via_org_request, stop_daemons, wait_until,
)
from _org_network_membership_registry import cleanup_segment_defaults
from _org_network_membership_topology import assert_v2_address_matches, remove_preview_and_confirm
from _service_grant_runtime import checked_result
from _tailcat_isolation import require_tailcat_forwarding_isolation

SCRIPT = REPO_ROOT / "gui/scripts/user-dm-acceptance.mjs"
FLAGS = ("sentA", "sentB", "receivedA", "receivedB", "historyA", "historyB", "needsDaemonProbe", "refused")
COUNTS = ("sendRequestsA", "sendRequestsB")
HASHES = ("messageIdSha256A", "messageIdSha256B")
STEPS = re.compile(
    r"input|browser|audit|cleanup|complete|(?:session|organization|roster|target|compose|send|receipt|sent)[AB]"
    r"|(?:history|render)[AB]-from[AB]"
)


def require(condition: object) -> None:
    if not condition:
        raise AssertionError("acceptance evidence incomplete")


def parse_report(
    text: str, *, segment: str, exit_code: int, **_: Any,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    require(len(text.splitlines()) == 1)
    data = json.loads(text, object_pairs_hook=_unique_object_pairs)
    require(isinstance(data, dict) and set(data) == {"status", "step", *FLAGS, *COUNTS, *HASHES})
    status = data["status"]
    require({"PASS": 0, "FAIL": 1, "BLOCKED": 2}.get(status) == exit_code)
    require(isinstance(data["step"], str) and STEPS.fullmatch(data["step"]))
    require(all(type(data[k]) is bool for k in FLAGS))
    require(all(type(data[k]) is int and 0 <= data[k] <= 1 for k in COUNTS))
    require(all(data[k] is None or re.fullmatch("[a-f0-9]{64}", data[k]) for k in HASHES))
    counts = tuple(data[k] for k in COUNTS)
    if status == "BLOCKED":
        require(counts == (0, 0) and not any(data[k] for k in FLAGS))
    if status == "PASS":
        require(data["step"] == "complete")
        if segment == "revoked":
            require(data["needsDaemonProbe"] != data["refused"])
            require(counts == (int(data["refused"]), 0))
            require(not any(data[k] for k in (*FLAGS[:6], *HASHES)))
        else:
            require(segment in ("exchange", "history"))
            exchange = segment == "exchange"
            require(counts == (int(exchange), int(exchange)))
            require(data["sentA"] == data["sentB"] == exchange)
            require(data["receivedA"] and data["receivedB"] and data["historyA"] and data["historyB"])
            require(not data["needsDaemonProbe"] and not data["refused"])
            require(data[HASHES[0]] and data[HASHES[1]] and data[HASHES[0]] != data[HASHES[1]])
    return SegmentVerdict(segment, status), data


def check_history(exchange, history):
    require(all(exchange[key] == history[key] for key in HASHES))


def browser(phase, daemons, root, payload, protected, evidence):
    evidence["step"] = phase
    inputs = dict(payload, phase=phase)
    with ExitStack() as hosts:
        for side, daemon in zip("AB", daemons, strict=True):
            if side == "B" and phase == "revoked":
                break
            host = start_isolated_gui_host(
                daemon.executable, daemon, base_env=daemon.env, protected=protected,
            )
            hosts.callback(stop_gui_host, host)
            inputs["url" + side] = host.launch_url
        verdict, facts = invoke_browser_acceptance(
            SCRIPT, segment=phase, stdin_payload=inputs, browser_root=root / phase,
            protected=protected, report_parser=parse_report, require_chromium_pid=True,
        )
        evidence[phase] = {k: facts[k] for k in (*FLAGS, *COUNTS, "step", "status") if k in facts}
        if verdict.status == "BLOCKED":
            code = "BROWSER_INPUT_INVALID" if facts.get("step") == "input" else "BROWSER_UNAVAILABLE"
            raise PrerequisiteUnavailable("browser unavailable", item=code)
        require(verdict.status == "PASS")
        return facts


def roster(daemon, space, uids):
    members = daemon_request(daemon, "orgfs.members", {"spaceId": space})["members"]
    if len(members) != 2 or any(row.get("space_id") != space for row in members):
        return None
    names = {row.get("uidRef"): row["user"].removeprefix("user:") for row in members}
    if set(names) != set(uids) or len(set(names.values())) != 2 or not all(names.values()):
        return None
    return tuple(names[uid] for uid in uids)


def org_rows(daemon, space):
    listing = daemon_request(daemon, "org.list", {})
    require(listing["ok"] is True and isinstance(listing["orgs"], list))
    return [row for row in listing["orgs"] if row["spaceId"] == space]


def cleanup_org(authority, space, name):
    rows = org_rows(authority, space)
    org = "group-" + space
    require(len(rows) == 1 and rows[0]["org"] == org and rows[0]["name"] == name)
    require(rows[0]["authorityDevice"] is True)
    cleanup_org_on_authority(authority, org, step="dm-delete")
    require(not org_rows(authority, space))


def create_org(stack, authority, name):
    space = str(uuid4())
    require(not org_rows(authority, space))
    created = daemon_request(authority, "org.create", {"spaceId": space, "name": name}, timeout=90)
    require(created["spaceId"] == space and created["existed"] is False)

    def cleanup(_kind, error, _traceback):
        if error is None or not is_daemon_registry_fatal(error):
            cleanup_org(authority, space, name)

    stack.push(cleanup)
    require(created["devicePublished"] is True)
    org = "group-" + space
    daemon_request(authority, "org.request_policy.set", {"org": org, "accept": True}, timeout=30)
    return space, daemon_request(authority, "org.address", {"org": org})["address"]


def verify_pair(daemons, space, name, uids):
    org = "group-" + space
    names = []
    for daemon, self_uid, peer in zip(daemons, uids, uids[::-1], strict=True):
        rows = org_rows(daemon, space)
        require(len(rows) == 1 and rows[0]["org"] == org and rows[0]["name"] == name)
        require(rows[0]["state"] == "active")
        names.append(roster(daemon, space, uids))
        targets = daemon_request(daemon, "targets", {"kind": "user"})["targets"]
        for uid, status in ((self_uid, "local-inbox"), (peer, "unknown")):
            uri = "user:" + uid
            matches = [row for row in targets if row["targetUri"] == uri]
            require(len(matches) == 1)
            row = matches[0]
            require(row["targetKind"] == "user" and row["actor"] == uri and row["status"] == status)
            require(row["deliverable"] is True and (uid == self_uid or org in row["orgs"]))
    require(names[0] and names[0] == names[1])
    return names[0]


def snapshot(daemons, payload, hashes):
    """Read both queues without fetching, and require exactly the two original direct entries."""
    a, b = ("user:" + payload["uid" + side] for side in "AB")
    expected = sorted([
        (hashes[HASHES[0]], a, b, payload["bodyA"]),
        (hashes[HASHES[1]], b, a, payload["bodyB"]),
    ])
    state = []
    for daemon, actor, peer in zip(daemons, (a, b), (b, a), strict=True):
        for view in ("inbox", "outbox"):
            response = daemon_request(daemon, "message.query", {"from": actor, "view": view})
            require(response["ok"] is True and response["actor"] == actor and response["view"] == view)
            require(isinstance(response["entries"], list))
            state.append(sorted(row["messageId"] for row in response["entries"]))
        pending = daemon_request(daemon, "outbox.list", {})
        require(pending["ok"] is True and isinstance(pending["entries"], list))
        state.append(sorted(row["messageId"] for row in pending["entries"]))
        listing = daemon_request(daemon, "conversations.list", {"from": actor, "limit": 100})
        require(listing["ok"] is True and listing["participant"] == actor)
        require(listing["recordAvailable"] is True and listing["nextCursor"] is None)
        docs = [head["conversationId"] for head in listing["conversations"] if head["peer"] == peer]
        require(len(docs) == 1)
        page = daemon_request(daemon, "conversations.history", {
            "from": actor, "conversationId": docs[0], "limit": 100,
        })
        require(page["ok"] is True and page["conversationId"] == docs[0] and page["nextCursor"] is None)
        require(page["recordAvailable"] is True and page.get("pageCompleteness") == "complete")
        actual = sorted(
            (hashlib.sha256(row["messageId"].encode()).hexdigest(), row["from"], row["to"], row["message"])
            for row in page["entries"]
        )
        require(actual == expected)
        state.append(docs)
    return state


def refuse_once(daemon, uid_a, uid_b):
    marker = "dm-probe-" + secrets.token_hex(16)
    try:
        daemon_request(daemon, "message.send", {
            "from": "user:" + uid_a, "to": ["user:" + uid_b], "message": marker,
            "summary": marker, "idempotencyKey": marker,
        })
    except RequestPortError as error:
        require(error.code == "TARGET_UNRESOLVED" and error.data == {"target": "user:" + uid_b})
        return
    raise AssertionError("missing refusal")


def epochs(daemons):
    values = []
    for daemon in daemons:
        info = daemon.ps()["daemon"]
        require(info["running"] is True and info["nodeId"] == daemon.node_id)
        require(isinstance(info["epoch"], str) and info["epoch"])
        values.append(info["epoch"])
    require(len(set(values)) == 2)
    return values


def check_restart(before, after):
    require(set(before).isdisjoint(after))


def stop_pair(daemons):
    stop_daemons(daemons[::-1])
    for daemon in daemons:
        daemon.wait_stopped()
        require(not (daemon.root / "state" / "daemon.sock").exists())


def preflight_defaults(tracker, config, protected):
    for account in config.accounts[:2]:
        try:
            tracker.ensure_account_before_login(
                config.staging_issuer, account, protected=protected, step="dm-prelogin",
            )
        except RegistryFatalFailure as error:
            if error.code == "DEFAULT_ORG_LEFTOVER":
                raise PrerequisiteUnavailable("retained default", item="DEFAULT_ORG_LEFTOVER") from None
            raise


def exercise(stack, root, daemons, identities, issuer, protected, evidence):
    a, b = daemons
    uids = tuple("u." + identity.user_id for identity in identities)
    require(all(is_user_id_segment(uid) for uid in uids))
    require(uids[0] != uids[1] and a.node_id != b.node_id)
    name = "dm-" + secrets.token_hex(8)
    evidence["step"] = "create"
    space, address = create_org(stack, a, name)
    assert_v2_address_matches(
        address, expected_org_id=space, expected_issuer=issuer, step="dm-join", item="address",
    )
    evidence["step"] = "join"
    joined, _, code = join_via_org_request(b, address)
    if not joined:
        raise RequestPortError(code or "JOIN_FAILED", "join failed")
    org = "group-" + space

    def joined_pair():
        return wait_until(
            "both active rosters and targets", lambda: verify_pair(daemons, space, name, uids),
            bool, timeout=180, step="dm-join", item="roster",
        )

    names = joined_pair()
    require(names == tuple(identity.owner for identity in identities))
    evidence["joined"] = True
    payload = {
        "orgId": org, "orgName": name, "uidA": uids[0], "uidB": uids[1],
        "nameA": names[0], "nameB": names[1],
        "bodyA": "dm-a-" + secrets.token_hex(16), "bodyB": "dm-b-" + secrets.token_hex(16),
        "blockedBody": "dm-revoked-" + secrets.token_hex(16),
    }
    before = epochs(daemons)
    exchange = browser("exchange", daemons, root, payload, protected, evidence)
    evidence["step"] = "restart"
    stop_pair(daemons)
    for daemon in daemons:
        daemon.start()
    check_restart(before, epochs(daemons))
    require(joined_pair() == names)
    evidence["restartedBoth"] = True
    history = browser("history", daemons, root, payload, protected, evidence)
    check_history(exchange, history)
    evidence["sameMessageIds"] = True
    wait_until(
        "both restarted records", lambda: snapshot(daemons, payload, exchange),
        bool, timeout=30, step="dm-restart", item="histories",
    )
    evidence["verifiedBothRecords"] = True
    evidence["step"] = "remove"
    remove_preview_and_confirm(a, org, identities[1].owner, step="dm-remove", retry_on_timeout=False)
    evidence["removed"] = True
    evidence["step"] = "readback"
    baseline = wait_until(
        "settled histories", lambda: snapshot(daemons, payload, exchange),
        bool, timeout=30, step="dm-readback", item="histories",
    )
    browser("revoked", daemons, root, payload, protected, evidence)
    require(snapshot(daemons, payload, exchange) == baseline)
    evidence["step"] = "refusal"
    refuse_once(a, *uids)
    evidence["daemonRefused"] = True
    require(snapshot(daemons, payload, exchange) == baseline)
    time.sleep(2)
    require(snapshot(daemons, payload, exchange) == baseline)
    evidence.update({key: exchange[key] for key in HASHES})
    evidence["queuesAndHistoriesUnchanged"] = True


def run_pair(root, executable, config, protected, tracker, evidence):
    evidence["step"] = "defaults"
    preflight_defaults(tracker, config, protected)
    profile = NetworkProfile(org="dm-staging", issuer=config.staging_issuer, client_id=CLIENT_AUDIENCE)
    with ExitStack() as resources:
        relay, derp = TAILCAT["_start_labrelay"](config.labrelay_binary)
        resources.callback(TAILCAT["_stop_labrelay"], relay)
        daemons, identities = [], []
        resources.callback(stop_pair, daemons)
        evidence["cleanup"] = "UNKNOWN"
        try:
            with ExitStack() as orgs:
                for account, slot in zip(config.accounts, ("s1-a1", "s1-b1"), strict=True):
                    evidence["step"] = "login"
                    listen = free_tcp_endpoint()
                    daemon = IsolatedDaemon(executable, root / slot, slot, listen=listen, tailcat_forwarding=True)
                    daemon.env.update(build_browser_child_env(daemon.root / "os"))
                    daemon.env.update(MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_AUTOSTART="0")
                    daemons.append(daemon)
                    identity = staging_login_account(
                        daemon, profile, config.tailcat_binary, account, checked_result_fn=checked_result,
                        protected=protected, derp=derp, keep_running=True,
                    )
                    configure_and_start_daemon(
                        daemon, identity, listen=listen, binary=config.tailcat_binary, derp=derp,
                        issuer=config.staging_issuer, protected=protected,
                    )
                    require_tailcat_forwarding_isolation(daemon)
                    identities.append(identity)
                exercise(orgs, root, daemons, identities, config.staging_issuer, protected, evidence)
                evidence["step"] = "cleanup"
        except Exception as error:
            if is_daemon_registry_fatal(error):
                tracker.record_fatal(error)
            raise
        finally:
            if not tracker.fatal_triggered:
                groups = tuple((i, [("local", daemon)]) for i, daemon in enumerate(daemons))
                cleanup_segment_defaults(tracker, config, groups, protected=protected, step="dm-cleanup")
                verify_final_defaults(tracker, config, protected=protected)
            else:
                evidence["cleanup"] = "BLOCKED"
    evidence["cleanup"] = "PASS"


def execute(config: PreconditionConfig, evidence: dict[str, Any]):
    if not SCRIPT.is_file() or not shutil.which("node"):
        raise PrerequisiteUnavailable("browser runner unavailable", item="BROWSER_UNAVAILABLE")
    resolution = resolve_mobe()
    require(resolution.tree_head == evidence["sha"] and resolution.src_dir == REPO_ROOT)

    def expired(_signum, _frame):
        raise ScenarioTimeout("staging DM deadline")

    with tempfile.TemporaryDirectory(prefix="dm-", dir=short_temp_root()) as temp, staging_fixture_run():
        root = Path(temp)
        env = build_browser_child_env(root / "runner")
        env.pop("MOBE_BROWSER_EXECUTABLE", None)
        previous = dict(os.environ)
        original = signal.signal(signal.SIGALRM, expired)
        os.environ.clear()
        os.environ.update(env)
        try:
            signal.alarm(1800)
            run_pair(root, resolution.path, config, set(config.secret_literals()), RunDefaultTracker(), evidence)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, original)
            os.environ.clear()
            os.environ.update(previous)


def configuration():
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REF") != "refs/heads/dev"
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or not re.fullmatch("[0-9a-f]{40}", os.environ.get("GITHUB_SHA", ""))
    ):
        raise PrerequisiteUnavailable("dev dispatch required", item="DEV_DISPATCH_REQUIRED")
    try:
        config = validate_preconditions(os.environ)
    except ValueError:
        raise PrerequisiteUnavailable("invalid staging configuration") from None
    finally:
        os.environ.pop(STAGING_ACCOUNTS_ENV, None)
    if (
        urlsplit(config.staging_issuer).hostname.rstrip(".") == urlsplit(config.prod_issuer).hostname.rstrip(".")
        or config.accounts[0].email.casefold() == config.accounts[1].email.casefold()
    ):
        raise PrerequisiteUnavailable("issuers or accounts not distinct")
    return replace(config, accounts=config.accounts[:2])


def main():
    evidence = {"step": "preflight", "status": "BLOCKED"}
    try:
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            config = configuration()
            evidence["sha"] = os.environ["GITHUB_SHA"]
            execute(config, evidence)
            evidence.update(status="PASS", step="complete")
    except PrerequisiteUnavailable as error:
        evidence["code"] = error.item if error.item in (
            "DEV_DISPATCH_REQUIRED", "DEFAULT_ORG_LEFTOVER", "BROWSER_UNAVAILABLE", "BROWSER_INPUT_INVALID",
        ) else "STAGING_SETUP_INVALID"
    except Exception as error:
        evidence["status"] = "FAIL"
        code = getattr(error, "code", None)
        if code in (
            "AUTHORITY_UNREACHABLE", "RATE_LIMITED", "ORG_REGISTRY_UNAVAILABLE", "REQUEST_TIMEOUT",
            "LOGIN_FAILED", "LOGIN_TIMEOUT", "REGISTRY_AUTH_FAILED", "REGISTRY_API_FAILED",
            "MEMBERSHIP_SIDECAR_TIMEOUT", "DEFAULT_AUTHORITY_UNAVAILABLE", "TARGET_UNRESOLVED",
            "SUBMIT_OUTCOME_UNKNOWN", "IPC_TIMEOUT", "TIMEOUT", "GUI_HOST_INVALID",
            "OVERALL_TIMEOUT", "TEARDOWN_OUTCOME_UNKNOWN", "REGISTRY_OUTCOME_UNKNOWN",
        ):
            evidence["code"] = code
    if directory := os.environ.get("MOBE_E2E_ARTIFACTS"):
        try:
            target = Path(directory)
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (target / "result.json").open("x", encoding="utf-8") as output:
                json.dump(evidence, output, sort_keys=True)
                output.write("\n")
        except OSError:
            evidence.update(status="FAIL", step="artifact")
    print(json.dumps(evidence, sort_keys=True), flush=True)
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 3}[evidence["status"]]


if __name__ == "__main__":
    sys.exit(main())
