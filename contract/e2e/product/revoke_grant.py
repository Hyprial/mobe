"""F20.05. Compare two real recipients, overlapping grants and the existing GUI. Phone work stays in #3182."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

from _local_members import ORG, ROOT, Unavailable, members
from _service_grant_fixture import probe_echo
from _service_grant_runtime import ScenarioFailure
from _service_grant_scenario import DuplicateReceivedGrant, InvalidGrantReceipt, wait


def available(lab, device, grant_id):
    return wait("usable grant", lambda: lab._received(device, grant_id),
                lambda row: isinstance(row, dict) and row.get("effective") is True, timeout=40)


def window(lab, ports, grant_ids):
    for daemon in (lab.a, lab.b):
        if daemon.request("org.use", {"org": ORG}).get("current") != ORG:
            raise Unavailable("grant window could not select the test organisation")
        orgs = daemon.request("org.list", {})["orgs"]
        if [row["org"] for row in orgs if row.get("current") is True] != [ORG]:
            raise Unavailable("grant window requires one current test organisation")
    result = subprocess.run(
        ["node", "gui/tests/acceptance/product/grant-window.mjs", str(lab.a.root), str(lab.b.root)],
        cwd=ROOT, env={"MOBE_TEST_GRANT_MAPPINGS": json.dumps(ports),
                       "MOBE_TEST_GRANT_IDS": json.dumps(grant_ids)} | {
            key: value for key, value in os.environ.items() if key in {
                "PATH", "LANG", "TMPDIR", "HOME", "MOBE_BROWSER_EXECUTABLE", "MOBE_BIN", "MOBE_NETWORK_ISOLATED",
                "MOBE_SERVICE_AUTOINSTALL", "MOBE_DAEMON_AUTOSTART", "PYTHONDONTWRITEBYTECODE",
            }
        },
        capture_output=True, text=True, timeout=140, stdin=subprocess.DEVNULL,
    )
    for line in result.stderr.splitlines():
        if line.startswith("window "):
            print(line[:60])
    if result.returncode:
        print("window process exited", result.returncode)
        return {}
    return json.loads(result.stdout.splitlines()[-1])


def observe_mapping(name, port, expected):
    evidence = set()

    def probe():
        result = probe_echo(port, uuid4().hex.encode())
        if result in {"echo", "closed"}:
            evidence.add(result)
        return result

    try:
        return wait(name, probe, lambda result: result == expected, timeout=35)
    except ScenarioFailure as error:
        print(name, "expected", expected, "observed", sorted(evidence), flush=True)
        if evidence:
            raise AssertionError("mapping remained in the opposite state") from error
        raise


def run(lab, steps):
    try:
        check_grants(lab, steps)
    except (InvalidGrantReceipt, DuplicateReceivedGrant):
        steps["action"] = "FAIL"


def check_grants(lab, steps):
    lab.phase_expose(keep_recipient_mapping=True)
    common = lab._grant("@members", "team-grant", credential=False)["grant"].get("grantId")
    if not isinstance(common, str) or not common.strip():
        steps["action"] = "FAIL"
        return
    for daemon in (lab.b, lab.c):
        available(lab, daemon, common)
    original = lab._connect(lab.b, "team-grant")
    port = lab.bob_mapping_port
    assert probe_echo(original, uuid4().hex.encode()) == "echo"
    carol = lab.carol_mapping_port

    def compare(name, b, c):
        actual = [observe_mapping(name, port, b), observe_mapping(name, carol, c)]
        print(name, actual, flush=True)
        assert actual == [b, c]

    compare("shared", "echo", "echo")
    direct = lab._grant(lab._device_target("c"), "direct-grant", credential=False)["grant"].get("grantId")
    if not isinstance(direct, str) or not direct.strip() or direct == common:
        steps["action"] = "FAIL"
        return
    first = available(lab, lab.c, direct)
    compare("both", "echo", "echo")

    def grants():
        rows = lab.a.command("org", "service", "grants", "--org", ORG, "--json").get("granted")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("grantId"), str) or not row["grantId"].strip()
            or not isinstance(row.get("effective"), bool) for row in rows
        ):
            raise InvalidGrantReceipt("malformed grant list")
        return rows

    def active_grant(rows, grant_id):
        matched = [row for row in rows if row.get("grantId") == grant_id]
        if len(matched) != 1 or matched[0].get("effective") is not True:
            raise InvalidGrantReceipt("expected exactly one active grant with the issued ID")
        return matched[0]

    issued = grants()
    shared = active_grant(issued, common)
    retained = active_grant(issued, direct)
    observations = window(lab, [port, carol, original], [common, direct])
    print("desktop steps", observations, flush=True)
    steps.update(observations)
    if steps["action"] == "FAIL" and steps["outcome"] == steps["recovery"] == "BLOCKED":
        return
    try:
        current = grants()
        assert active_grant(current, direct) == retained
        matches = [row for row in current if row["grantId"] == common]
        assert len(matches) <= 1
        if matches and matches[0]["effective"]:
            assert matches[0] == shared
            if steps["outcome"] == "PASS":
                steps["outcome"] = "FAIL"
            assert lab.a.command("org", "service", "revoke", common, "--org", ORG, "--json").get("revoked") is True
            print("explicit CLI control only")
        compare("only direct", "closed", "echo")
        previous = probe_echo(original, uuid4().hex.encode())
        print("revoked original named connection", previous, flush=True)
        if previous == "echo":
            raise AssertionError("original named connection still echoed")
        if previous not in {"closed", "connect-refused"}:
            raise ScenarioFailure("original named connection gave no conclusive response")
        assert active_grant(grants(), direct) == retained
        last = available(lab, lab.c, direct)
        for field in ("org", "grantId", "grantor", "recipient", "service", "expiresAtMs", "effective"):
            assert last.get(field) == first.get(field)
        assert lab.a.command("org", "service", "revoke", direct, "--org", ORG, "--json").get("revoked") is True
        compare("none", "closed", "closed")
    except (InvalidGrantReceipt, DuplicateReceivedGrant):
        steps["outcome"] = "FAIL"
    except ScenarioFailure:
        if steps["outcome"] != "FAIL":
            steps["outcome"] = "BLOCKED"
    except AssertionError:
        steps["outcome"] = "FAIL"
    print("iPhone requires the paired device from F20.07")
    if steps["outcome"] == "PASS":
        steps["outcome"] = "BLOCKED"


if __name__ == "__main__":
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    assert job["cases"] == {"F20.05": ["action", "outcome", "recovery"]}
    checks = dict.fromkeys(job["cases"]["F20.05"], "BLOCKED")
    with members() as scenario:
        run(scenario, checks)
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as out:
        json.dump({key: job[key] for key in ("token", "sha", "batch")} | {"results": {"F20.05": checks}}, out)
