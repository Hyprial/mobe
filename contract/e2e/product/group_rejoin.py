"""Delay the member browser's original terminal receipt until the same account has rejoined."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from traceback import extract_tb
from urllib.parse import quote
from uuid import uuid4

from group_members import TITLE, Group, await_result, create_group, run_views, run_suite
from _org_network_membership_auth import ScenarioFailure
from mobe.kernel import RequestPortError, ipc_errors

DEADLINE = monotonic() + 815
BROWSER_BUDGET = 350
READBACK_RESERVE = 145


def _membership(group, phase, *, diagnose=False):
    items = group.request(1, "members.leave.status")["items"]
    if len(items) != 1 or items[0]["phase"] != phase:
        if diagnose:
            actual = items[0]["phase"] if len(items) == 1 else None
            print("G33 final membership", len(items), actual if actual in {"member", "removed", "left"} else "other")
        return None
    item = items[0]
    assert item["account"] == group.actors[1] and item["conversationId"] == group.key
    assert item["organization"] == group.org and item["joinId"] and item["version"]
    if item["available"] is not (phase in {"member", "rejoined"}):
        if diagnose:
            print("G33 final membership unavailable")
        return None
    return item


def _joined_at(group, people):
    assert sorted(row["memberId"] for row in people) == group.expected(True)
    return next(row["joinedAtMs"] for row in people if row["memberId"] == group.actors[1])


def _check_markers(rows, markers, expected, side):
    observed = [markers.index(text) + 1 for text in rows if text in markers]
    modified = [i for text in rows for i, marker in enumerate(markers, 1) if marker in text and marker != text]
    if observed != expected or modified:
        print("G33", side, "history marker positions", observed, "modified", modified, "expected", expected)
        raise AssertionError("group history mismatch")


def _wait_admission_post(group, markers, position, await_result):
    def complete(rows):
        present = markers[position - 1] in rows
        _check_markers(rows, markers, [position] if present else [], "member")
        return present

    try:
        await_result(lambda: group.history(1), complete, retry_refusals=False)
    except TimeoutError as error:
        raise AssertionError("missing post for the current admission") from error


def _check_member_history(group, markers, await_result):
    def complete(rows):
        if markers[4] in rows:
            _check_markers(rows, markers, [4, 5], "member")
            return True
        _check_markers(rows, markers, [4], "member")
        return False

    try:
        await_result(lambda: group.history(1), complete, retry_refusals=False)
    except TimeoutError as error:
        raise AssertionError("member did not receive the new post") from error


def _wait_marker(folder, name, stopped, seconds):
    deadline = monotonic() + seconds
    while not (folder / name).is_file():
        if monotonic() >= deadline or stopped.wait(0.05):
            raise TimeoutError(name)


def _transition(group, round_data, stopped, await_result):
    folder = Path(round_data["folder"])
    phase = round_data["phase"]
    markers = round_data["markers"]
    _wait_marker(folder, "observing", stopped, 100)
    group.depart("leave" if phase == "left" else "remove")
    ended = await_result(lambda: _membership(group, phase), bool)
    assert ended["joinId"] == round_data["joinId"] and ended["version"] == round_data["version"]
    group.post(0, markers[2])
    (folder / "terminal").touch(exist_ok=False)
    _wait_marker(folder, "held", stopped, 30)
    receipt = group.request(0, "members.add", member=f"org/{quote(group.org, safe='')}/{group.actors[1]}",
                            idempotencyKey=uuid4().hex)
    assert receipt["ok"] and receipt["conversationId"] == group.key
    assert receipt["entryId"] and receipt["entryId"] != ended["joinId"]
    at = _joined_at(group, receipt["members"])
    assert at > round_data["joinedAtMs"]
    group.post(0, markers[3])
    await_result(lambda: group.roster(1), lambda rows: rows == group.expected(True))
    joined = await_result(lambda: _membership(group, "rejoined"), bool)
    assert joined["joinId"] == receipt["entryId"] and joined["version"] != ended["version"]
    data = {"joinId": joined["joinId"], "version": joined["version"], "joinedAtMs": at}
    for who in (0, 1):
        assert _joined_at(group, group.request(who, "get")["members"]) == at
    _check_markers(group.history(0), markers[:4], [1, 2, 3, 4], "owner")
    _wait_admission_post(group, markers, 4, await_result)
    path = folder / "active.tmp"
    path.write_text(json.dumps(data), encoding="utf8")
    path.replace(folder / "active.json")
    return {**joined, "joinedAtMs": at}


def _round(root, data, group, phase, run_views, await_result):
    markers = [f"重入核对-{phase}-{i}-{group.key}" for i in range(1, 6)]
    group.post(0, markers[0])
    group.add()
    initial = await_result(lambda: _membership(group, "member"), bool)
    group.post(0, markers[1])
    _wait_admission_post(group, markers, 2, await_result)
    with TemporaryDirectory(dir=root, prefix="rejoin-") as folder, ThreadPoolExecutor(max_workers=1) as pool:
        round_data = {
            "phase": phase, "folder": folder, "markers": markers, "joinId": initial["joinId"],
            "version": initial["version"], "joinedAtMs": _joined_at(group, group.request(1, "get")["members"]),
        }
        stopped = Event()
        transition = pool.submit(_transition, group, round_data, stopped, await_result)
        try:
            report = run_views(root, data, group.key, {"G33": {}}, rejoin=round_data)
        finally:
            stopped.set()
        joined = transition.result()
    proof = report.get("rejoin", {})
    if proof.get("delivered") is not True or proof.get("phase") != phase:
        print("G33", phase, "original response not delivered", "cancelled", proof.get("cancelled") is True)
        return "BLOCKED", False
    if proof.get("regressed") is True:
        print("G33", phase, "membership regressed after the delayed response")
        return "FAIL", False
    if proof.get("observed") is not True:
        print("G33", phase, "missing post-receipt membership")
        return "BLOCKED", False
    if proof.get("joinId") != joined["joinId"] or proof.get("version") != joined["version"]:
        return "FAIL", False
    if any(proof.get(key) is not True for key in ("sent", "view", "messageExact", "verifiedAfterSend")):
        print("G33", phase, "post-receipt view", proof.get("view") is True,
              "exact post", proof.get("messageExact") is True, "after send", proof.get("verifiedAfterSend") is True)
        return "FAIL", False
    after = _membership(group, "rejoined", diagnose=True)
    if not after:
        return "FAIL", False
    if after["joinId"] != joined["joinId"] or after["version"] != joined["version"]:
        print("G33", phase, "same join", after["joinId"] == joined["joinId"], "same version", after["version"] == joined["version"])
        return "FAIL", False
    assert group.roster(0) == group.roster(1) == group.expected(True)
    _check_markers(group.history(0), markers, [1, 2, 3, 4, 5], "owner")
    _check_member_history(group, markers, await_result)
    prior = proof.get("beforeRelease") == joined["joinedAtMs"]
    print("G33", phase, "delivered after daemon rejoin", True, "client admission before release", prior)
    return "PASS", prior


def check_late_receipts(root, data, results, *, make_group, run_views, await_result):
    if "G33" not in results:
        return
    checks = results["G33"]
    prior = []
    for phase, part in (("left", "action"), ("removed", "outcome")):
        try:
            if DEADLINE - monotonic() < BROWSER_BUDGET:
                print('G33', phase, 'insufficient time for a new group')
                break
            checks[part], observed = _round(root, data, make_group(data), phase, run_views, await_result)
            prior.append(observed)
        except (AssertionError, OSError, RequestPortError, ScenarioFailure, subprocess.SubprocessError,
                ipc_errors.TransientDaemonError, json.JSONDecodeError, KeyError) as error:
            frame = next(frame for frame in reversed(extract_tb(error.__traceback__)) if frame.filename == __file__)
            print("G33", phase, type(error).__name__, frame.name, frame.lineno)
            if not isinstance(error, AssertionError):
                continue
            checks[part] = "FAIL"
    outcomes = {checks["action"], checks["outcome"]}
    if outcomes == {"PASS"} and prior == [True, True]:
        checks["recovery"] = "PASS"
    elif "FAIL" in outcomes:
        checks["recovery"] = "FAIL"
    else:
        checks["recovery"] = "BLOCKED"


def run_cases(root, data, results):
    check_late_receipts(
        root, data, results, make_group=lambda data: Group(data, create_group(data, TITLE)),
        run_views=partial(run_views, deadline=DEADLINE - READBACK_RESERVE), await_result=await_result,
    )


if __name__ == "__main__":
    run_suite(run_cases)
