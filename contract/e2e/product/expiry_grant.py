"""F20.06. Real isolated gateways. Measure admission and delivery on both sides of the recorded deadline."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from _local_members import ORG, Unavailable, members, test_tool
from _model_gateway_fixture import admin_token, gateway_states, provider_id
from _service_grant_model import free_port_from_endpoint, free_tcp_endpoint
from _service_grant_scenario import wait


class Grant(NamedTuple):
    grant_id: str
    provider: str
    model: str
    port: int
    expires: int | None


def missing_model(model, code, error):
    if code != 404 or not isinstance(error, dict) or error.get("type") != "not_found_error":
        return False
    message = error.get("message")
    return isinstance(message, str) and re.search(r"(?<![\w./:-])" + re.escape(model) + r"(?![\w/:-]|\.\w)", message) is not None


def withdrawn(lab, ref, *, disabled):
    """Check the original grant on both sides, including the last event for this exact provider."""
    rows = lab.a.command(
        "org", "service", "grants", "--org", ORG, "--port", str(ref.port), "--include-revoked", "--json",
    )["granted"]
    author = lab.devices["a"].owner
    matches = [row for row in rows if (row.get("org"), row.get("grantor"), row.get("grantId")) ==
               (ORG, author, ref.grant_id)]
    if len(matches) != 1:
        return False
    row = matches[0]
    if (row.get("service") or {}).get("port") != ref.port or row.get("effective") is not False:
        return False
    if row.get("expiresAtMs") != ref.expires:
        return False
    if disabled:
        if type(row.get("revokedAtMs")) is not int or row["revokedAtMs"] <= 0:
            return False
        exposures = lab.a.command("org", "service", "exposures", "--json")["exposures"]
        if any(item.get("port") == ref.port for item in exposures):
            return False
    elif ref.expires is None or time.time() * 1000 < ref.expires or row.get("revokedAtMs") is not None:
        return False
    if lab._received(lab.b, ref.grant_id) is not None:
        return False
    branch = lab.model_branch
    if ref.provider in branch.magpies["b"].providers(branch.token):
        return False
    states = gateway_states(lab.b, ORG, author, ref.grant_id)
    return "ready" in states and states[-1] == "removed"


def refusal_result(calls, *, withdrawn):
    if any(200 <= code < 300 or answered for code, answered, _ in calls):
        return "FAIL"
    if withdrawn and calls and all(code == 404 and rejected is True for code, _, rejected in calls):
        return "PASS"
    return "BLOCKED"


def deadline_result(data, *, withdrawn):
    cross, new, late = (data[label] for label in ("cross", "new", "later"))
    if any(row["started"] >= 0 and row.get("arrivals") for row in (new, late)):
        return "FAIL"
    if any(200 <= row["code"] < 300 or row["answered"] for row in (new, late) if row["started"] >= 0):
        return "FAIL"
    if cross["end"] >= 0 and (200 <= cross["code"] < 300 or cross["answered"]):
        return "FAIL"
    if not (
        -5 < cross["started"] < -2 and any(t < 0 for t in cross.get("arrivals", ()))
        and cross.get("release", 0) >= 0.75 and 0 <= new["started"] <= 1 and late["started"] >= 5
    ):
        return "BLOCKED"
    calls = [(row["code"], row["answered"], row["rejected"]) for row in (cross, new, late)]
    return refusal_result(calls, withdrawn=withdrawn)


def connect(lab, port, name, expiry=None):
    request = ["org", "service", "grant", str(port), "--org", ORG, "--device", lab._device_target("b"),
               "--name", name, "--protocol", "http", "--json"]
    if expiry is not None:
        request.extend(["--expires-at-ms", str(expiry)])
    grant = lab.a.command(*request, timeout=45)["grant"]
    if expiry is not None and grant.get("expiresAtMs") != expiry:
        raise Unavailable("issued deadline was not confirmed")
    grant_id = grant["grantId"]
    wait("effective exact grant", lambda: lab._received(lab.b, grant_id),
         lambda row: isinstance(row, dict) and row.get("effective") is True, timeout=38)
    client = lab.model_branch.magpies["b"]
    identity = provider_id(ORG, lab.devices["a"].owner, grant_id)
    client.expect(identity, lab._connect(lab.b, name))
    model = wait("granted service", lambda: next((m for m in client.models() if m.startswith(identity + "/")), None),
                 lambda value: isinstance(value, str), timeout=35)
    if not lab.model_branch.token:
        lab.model_branch.token = admin_token(lab.b.root)
        lab.protected.add(lab.model_branch.token)
    return Grant(grant_id, identity, model, port, expiry)


def answered(client, model, prompt):
    code, answer, error = client.chat_detail(model, prompt, timeout=18)
    return code, answer == "e2e-033:" + prompt, missing_model(model, code, error)


def observe_deadline(lab, port, checks):
    branch = lab.model_branch
    client = branch.magpies["b"]
    expiry = int(time.time() * 1000) + 45_000
    deadline = expiry / 1000
    grant = connect(lab, port, "timed-answer", expiry)
    model = grant.model
    client.allow_absent(grant.provider)
    if time.time() > deadline - 6:
        raise Unavailable("too little time to establish the before control")
    before = answered(client, model, uuid4().hex)
    if time.time() >= deadline:
        raise Unavailable("control missed the pre-expiry window")
    if before[0] != 200:
        return
    checks["action"] = "PASS" if before[1] else "FAIL"
    if not before[1]:
        return
    timings = {"cross": (-4, 0.75), "new": (0.4, 0.4), "later": (5.6, 5.6)}
    names = {uuid4().hex: label for label in timings}
    data = {label: {} for label in timings}

    def offset():
        return round(time.time() - deadline, 4)

    def at(delta):
        time.sleep(max(0.0, deadline + delta - time.time()))

    def hold(prompt):
        if prompt not in names:
            return
        label = names[prompt]
        data[label].setdefault("arrivals", []).append(offset())
        at(timings[label][1])
        data[label]["release"] = offset()

    def ask(prompt):
        label = names[prompt]
        at(timings[label][0])
        data[label]["started"] = offset()
        code, matched, rejected = answered(client, model, prompt)
        data[label].update(code=code, answered=matched, rejected=rejected, end=offset())

    branch.upstream.before_answer = hold
    try:
        with ThreadPoolExecutor(max_workers=len(names)) as workers:
            list(workers.map(ask, names))
    finally:
        branch.upstream.before_answer = None
    print("deadline samples", json.dumps(data, sort_keys=True), flush=True)
    checks["outcome"] = deadline_result(data, withdrawn=False)
    absent = withdrawn(lab, grant, disabled=False)
    print("expiry withdrawal confirmed", absent, flush=True)
    checks["outcome"] = deadline_result(data, withdrawn=absent)
    return grant


def isolate(lab, port, expired, checks):
    """An actual unexpose in the disposable provider, with an answer held upstream."""
    branch = lab.model_branch
    client = branch.magpies["b"]
    fresh = connect(lab, port, "cut-off-answer")
    current = fresh.model
    client.allow_absent(fresh.provider)
    if answered(client, current, uuid4().hex)[:2] != (200, True):
        return
    arrived = threading.Event()
    release = threading.Event()
    prompt = uuid4().hex
    timed_out = threading.Event()

    def hold(text):
        if text == prompt:
            arrived.set()
            if not release.wait(50):
                timed_out.set()

    branch.upstream.before_answer = hold
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(answered, client, current, prompt)
            try:
                if not arrived.wait(8):
                    return
                removed = lab.a.command("org", "service", "unexpose", str(port), "--json", timeout=13)
                if removed.get("port") != port:
                    checks["recovery"] = "FAIL"
                    return
            finally:
                release.set()
            calls = [pending.result(), answered(client, current, prompt),
                     answered(client, expired.model, uuid4().hex), answered(client, current, uuid4().hex)]
    finally:
        branch.upstream.before_answer = None
    print("service withdrawn, in flight / retry / old / fresh", calls, flush=True)
    checks["recovery"] = refusal_result(calls, withdrawn=False)
    removed = withdrawn(lab, fresh, disabled=True)
    previously_expired = withdrawn(lab, expired, disabled=False)
    print("unexposed and expired withdrawals confirmed", removed, previously_expired, flush=True)
    checks["recovery"] = refusal_result(calls, withdrawn=removed and previously_expired and not timed_out.is_set())


def run(checks):
    tool = test_tool("magpie")
    if not tool.is_file() or not os.access(tool, os.X_OK):
        raise Unavailable("explicit isolated Magpie binary required")
    with members(magpie=str(tool.resolve())) as lab:
        branch = lab.model_branch
        branch.phase_gateways()
        port = free_port_from_endpoint(free_tcp_endpoint())
        local_port = branch.magpies["a"].port
        lab.a.command("org", "service", "expose", str(port), "--target", f"tcp:127.0.0.1:{local_port}",
                      "--proxy-protocol", "none", "--kind", "model-gateway", "--json")
        grant = observe_deadline(lab, port, checks)
        if grant is not None:
            isolate(lab, port, grant, checks)
        branch._require_no_other_host()


if __name__ == "__main__":
    job = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    assert job["cases"] == {"F20.06": ["action", "outcome", "recovery"]}
    steps = dict.fromkeys(job["cases"]["F20.06"], "BLOCKED")
    try:
        run(steps)
    except Exception as error:
        print("isolated expiry prerequisite", type(error).__name__, flush=True)
        if "FAIL" not in steps and all(value == "PASS" for value in steps.values()):
            raise
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as out:
        json.dump({key: job[key] for key in ("token", "sha", "batch")} | {"results": {"F20.06": steps}}, out)
