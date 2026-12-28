"""F20.06. Real isolated gateways. Measure admission and delivery on both sides of the recorded deadline."""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from _local_members import ORG, Unavailable, members, test_tool
from _model_gateway_fixture import provider_id
from _service_grant_model import free_port_from_endpoint, free_tcp_endpoint
from _service_grant_scenario import wait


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
    return identity, model


def answered(client, model, prompt):
    code, answer = client.chat(model, prompt, timeout=18)
    return code, answer == "e2e-033:" + prompt


def observe_deadline(lab, port, checks):
    branch = lab.model_branch
    client = branch.magpies["b"]
    expiry = int(time.time() * 1000) + 45_000
    deadline = expiry / 1000
    identity, model = connect(lab, port, "timed-answer", expiry)
    client.allow_absent(identity)
    if time.time() > deadline - 6:
        raise Unavailable("too little time to establish the before control")
    before = answered(client, model, uuid4().hex)
    if time.time() >= deadline:
        raise Unavailable("control missed the pre-expiry window")
    checks["action"] = "PASS" if before == (200, True) else "FAIL"
    if checks["action"] != "PASS":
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
        code, matched = answered(client, model, prompt)
        data[label].update(code=code, answered=matched, end=offset())

    branch.upstream.before_answer = hold
    try:
        with ThreadPoolExecutor(max_workers=len(names)) as workers:
            list(workers.map(ask, names))
    finally:
        branch.upstream.before_answer = None
    print("deadline samples", json.dumps(data, sort_keys=True), flush=True)
    cross, new, late = (data[label] for label in ("cross", "new", "later"))
    if any(row["started"] >= 0 and row["code"] == 200 for row in (new, late)) or (
        cross["code"] == 200 and cross["end"] >= 0
    ):
        checks["outcome"] = "FAIL"
    elif (
        -5 < cross["started"] < -2 and any(t < 0 for t in cross.get("arrivals", ()))
        and cross.get("release", 0) >= 0.75 and 0 <= new["started"] <= 1
        and late["started"] >= 5 and not new.get("arrivals") and not late.get("arrivals")
        and all(400 <= row["code"] < 600 and not row["answered"] for row in data.values())
    ):
        checks["outcome"] = "PASS"
    return model


def isolate(lab, port, expired_model, checks):
    """An actual unexpose in the disposable provider, with an answer held upstream."""
    branch = lab.model_branch
    client = branch.magpies["b"]
    identity, current = connect(lab, port, "cut-off-answer")
    client.allow_absent(identity)
    if answered(client, current, uuid4().hex) != (200, True):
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
                     answered(client, expired_model, uuid4().hex), answered(client, current, uuid4().hex)]
    finally:
        branch.upstream.before_answer = None
    print("service withdrawn, in flight / retry / old / fresh", calls, flush=True)
    if any(code == 200 or matched for code, matched in calls):
        checks["recovery"] = "FAIL"
    elif not timed_out.is_set() and all(400 <= code < 600 for code, _ in calls):
        checks["recovery"] = "PASS"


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
        model = observe_deadline(lab, port, checks)
        if model is not None:
            isolate(lab, port, model, checks)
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
