"""F08.06. Revoke the old device grant explicitly while the member is absent."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

PRODUCT = Path(__file__).resolve().parents[1]
CODE = "F08.06"
FIELDS = ("org", "grantor", "grantId", "recipient", "service", "grantedAtMs", "expiresAtMs")


def exact(row, original):
    return all(row.get(key) == original.get(key) for key in FIELDS)


def record(rows, grant):
    matches = [row for row in rows if row.get("grantId") == grant["grantId"]]
    return matches[0] if len(matches) == 1 and exact(matches[0], grant) else {}


def withdrawn(row):
    when = row.get("revokedAtMs")
    return type(when) is int and when > 0 and row.get("effective") is False


def active(row):
    return bool(row.get("grantId")) and row.get("effective") is True and row.get("revokedAtMs") is None


def listening(row, port):
    return (row is not None and row.get("name") == "manual-echo" and row.get("state") == "listening"
            and row.get("localPort") == port and type(port) is int and 0 < port < 65536)


def denial(*, old, issued, received, attempt, hits, control, group, peer):
    row = record(issued, old)
    if (attempt == "echo" or (hits is not None and hits > 0) or "FAIL" in (group, peer)
            or row.get("effective") is True or (received or {}).get("effective") is True):
        return "FAIL"
    if (active(old) and withdrawn(row) and received is None and attempt == "closed" and hits == 0
            and control == "echo" and group == peer == "PASS"):
        return "PASS"
    return "BLOCKED"


def repair(old, current, issued, response):
    before = record(issued, old)
    if current.get("grantId") == old["grantId"] or before.get("effective") is True:
        return "FAIL"
    same = ("org", "grantor", "recipient", "service")
    if (active(old) and withdrawn(before) and all(old[key] == current.get(key) for key in same)
            and active(current) and active(record(issued, current))
            and response == "echo"):
        return "PASS"
    return "BLOCKED"


def issued_by_owner(lab, org):
    reply = lab.a.request("service.grants", {"org": org, "port": lab.remote_port, "includeRevoked": True})
    if reply.get("unreadableOrgs") or reply.get("limitedGrantors"):
        raise RuntimeError("incomplete grant records")
    return reply["granted"]


def recipient(lab, actor, grant):
    reply = actor.request("service.grants", {"org": grant["org"], "port": lab.remote_port})
    if reply.get("unreadableOrgs") or reply.get("limitedGrantors"):
        raise RuntimeError("recipient records unavailable")
    rows = [row for row in reply["received"] if row["grantId"] == grant["grantId"]]
    if len(rows) > 1:
        raise RuntimeError("ambiguous recipient records")
    return rows[0] if rows else None


def confirm_grants(lab, org, grants):
    issued = issued_by_owner(lab, org)
    for role in "bc":
        row = grants[role]
        peer = lab.devices[role]
        if (row["recipient"] != {"owner": peer.owner, "deviceId": peer.device_id}
                or row["service"]["deviceId"] != lab.devices["a"].device_id
                or row["service"]["port"] != lab.remote_port or row["org"] != org
                or row["grantor"] != lab.devices["a"].owner or not active(row)
                or not active(record(issued, row))):
            raise RuntimeError("unverified initial service")


def rejoin(root, payload):
    try:
        process = subprocess.run(
            ["node", "gui/tests/acceptance/product/rejoin-access/verify.mjs"],
            cwd=root, input=json.dumps(payload), capture_output=True, text=True, timeout=540,
            env={key: value for key, value in os.environ.items() if key in {
                "PATH", "LANG", "TMPDIR", "HOME", "MOBE_BROWSER_EXECUTABLE", "MOBE_BIN", "MOBE_NETWORK_ISOLATED",
                "MOBE_SERVICE_AUTOINSTALL", "MOBE_DAEMON_AUTOSTART", "PYTHONDONTWRITEBYTECODE"}},
        )
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        lines = (output.decode("utf-8", "replace") if isinstance(output, bytes) else output).splitlines()
    else:
        lines = (process.stdout or "").splitlines()
        if not process.returncode and lines:
            try:
                return json.loads(lines[-1])
            except json.JSONDecodeError:
                pass
    report = {"action": "BLOCKED", "stage": "interrupted"}
    for role in ("peer", "group"):
        report[role] = "FAIL" if "F08.06 failed " + role in lines else "BLOCKED"
    return report


def observe_rejoin(report, steps):
    if "FAIL" in (report["group"], report["peer"]):
        steps["outcome"] = "FAIL"
    if report["action"] != "PASS":
        return False
    steps["action"] = "PASS"
    return True


def exercise(lab, steps):
    from _local_members import ORG, ROOT
    from _service_grant_fixture import probe_echo
    from _service_grant_scenario import wait
    from revoke_grant import available
    from team import expose

    actors = runpy.run_path(str(PRODUCT / "roles" / "verify.py"))
    groups = runpy.run_path(str(PRODUCT / "removal" / "verify.py"))
    payload = actors["participants"](lab, ORG)
    groups["prepare"](lab, ORG, payload)
    _, grants = expose(lab)
    confirm_grants(lab, ORG, grants)
    old, kept = grants["c"], grants["b"]
    payload.update(grantId=old["grantId"], port=lab.remote_port)
    report = rejoin(ROOT, payload)
    print(CODE, "explicit withdrawal and readmission", report["action"], "group", report["group"],
          report["stage"], report.get("reason", ""))
    if not observe_rejoin(report, steps):
        return
    port = lab.carol_mapping_port

    def probe(actor, local):
        if not listening(lab._service_row(actor, "manual-echo"), local):
            return "unverified"
        return probe_echo(local, uuid4().hex.encode())

    count = lab.backend.tcp_echo_count
    attempt = probe(lab.c, port)
    hits = lab.backend.tcp_echo_count - count
    if attempt == "echo" or hits > 0:
        steps["outcome"] = "FAIL"
    control = probe(lab.b, lab.bob_mapping_port)
    issued = issued_by_owner(lab, ORG)
    received = recipient(lab, lab.c, old)
    peer = report["peer"]
    retained = recipient(lab, lab.b, kept) or {}
    if not active(record(issued, kept)) or not active(retained) or not exact(retained, kept):
        peer = "BLOCKED" if peer != "FAIL" else peer
    steps["outcome"] = denial(old=old, issued=issued, received=received, attempt=attempt, hits=hits,
                              control=control, group=report["group"], peer=peer)
    print(CODE, "original route", attempt, "backend arrivals", hits, "retained peer", control)
    if steps["outcome"] != "PASS":
        return
    new = lab._grant(lab._device_target("c"), old["service"]["name"], credential=False)["grant"]
    current = available(lab, lab.c, new["grantId"])
    response = wait("new device grant opens original route", lambda: probe(lab.c, port),
                    lambda result: result == "echo", timeout=40)
    steps["recovery"] = repair(old, current, issued_by_owner(lab, ORG), response)
    if recipient(lab, lab.c, old) is not None:
        steps["recovery"] = "FAIL"


def main():
    if os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        return 2
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    if job["cases"] != {CODE: ["action", "outcome", "recovery"]}:
        return 2
    steps = dict.fromkeys(job["cases"][CODE], "BLOCKED")
    sys.path.insert(0, str(PRODUCT))
    try:
        from _local_members import members

        with members() as lab:
            exercise(lab, steps)
    except (AssertionError, ImportError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print(CODE, "incomplete experiment", type(error).__name__, file=sys.stderr)
        if steps["recovery"] == "PASS":
            steps["recovery"] = "BLOCKED"
    result = {key: job[key] for key in ("token", "sha", "batch")}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as output:
        json.dump(result | {"results": {CODE: steps}}, output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
