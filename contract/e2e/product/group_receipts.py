"""Independent root groups and daemon readback for #3177 G10 and G24."""

from __future__ import annotations

import json
import subprocess
import time

from mobe.kernel import RequestPortError

from group_members import Group, await_result, create_group, run_views, run_suite
from _org_network_membership_probes import ScenarioFailure, daemon_request

DEADLINE = time.monotonic() + 855
BROWSER_TIMEOUT = 280
PARTS = ("action", "outcome", "recovery")
SCENARIOS = {
    "G10": ("lost", "undelivered", "repeat", "concurrent"),
    "G24": ("stale", "lost-rejoined", "lost", "undelivered", "rejoined", "late"),
}
INTERRUPTED = {"lost", "undelivered", "rejoined", "lost-rejoined"}
REJOINED = {"stale", "rejoined", "lost-rejoined"}
BLOCKERS = (OSError, subprocess.SubprocessError, json.JSONDecodeError, RequestPortError, ScenarioFailure)


def _members(group, who=0):
    rows = group.request(who, "get")["members"]
    assert len({row["memberId"] for row in rows}) == len(rows)
    return {row["memberId"]: (row["manager"], row["joinedAtMs"]) for row in rows}


def _readback(group, before, joined, scenario, await_result):
    current = _members(group)
    expected = group.expected(joined)
    assert sorted(current) == expected
    for member in (group.actors[0], group.agent):
        assert current[member] == before[member]
    assert current[group.actors[0]][0] and not current[group.agent][0]
    if scenario == "undelivered":
        assert before == current
    if joined:
        target = group.actors[1]
        assert not current[target][0]
        if scenario in REJOINED:
            assert current[target][1] > before[target][1]
            await_result(lambda: _members(group, 1), lambda rows: rows == current)
        else:
            await_result(lambda: group.roster(1), lambda rows: rows == expected)
    else:
        await_result(group.hidden, bool)
    return current


def _verify_proof(group, proof, scenario, current):
    assert proof["scenario"] == scenario
    assert (proof.get("dropped") is True) == (scenario in INTERRUPTED)
    if scenario in REJOINED:
        assert proof["newJoin"] == current[group.actors[1]][1]
        assert proof["otherWrites"] == (1 if scenario == "lost-rejoined" else 2)
    if scenario == "stale":
        assert proof["attempts"] == 0 and proof["receipts"] == []
        assert proof["clicked"] is True and proof["invalidated"] is True and proof["reads"] == [proof["newJoin"]]
        return
    assert proof["attempts"] == (2 if scenario == "concurrent" else 1)
    records = proof["receipts"]
    keys = [row["key"] for row in records]
    assert all(isinstance(key, str) and key for key in keys)
    entries = [row["entryId"] for row in records]
    if scenario in INTERRUPTED:
        if scenario in {"lost", "lost-rejoined"}:
            assert len(entries) == 1 and entries[0]
        else:
            assert not entries
        target = current.get(group.actors[1])
        assert proof["reads"] == [target[1] if target else None] * 3
        return
    assert len(records) == 2
    if scenario == "concurrent":
        assert keys[0] != keys[1] and entries.count(None) == 1 and any(entries)
    else:
        assert keys[0] == keys[1] and entries[0] and entries[0] == entries[1]


def _first_arrival(group, proof, before, rejoined):
    if time.monotonic() >= DEADLINE:
        raise TimeoutError("late delivery budget exhausted")
    if not __debug__ or "result" in proof or "refusal" in proof:
        raise AssertionError("original request cannot be sent again")
    assert proof["scenario"] == "late" and proof["cancelled"] is True
    assert proof["attempts"] == proof["beforeRelease"] == 1
    assert proof["released"] == 0 and proof["otherWrites"] == 2 and not proof.get("daemonAttempts")
    target = group.actors[1]
    original = proof["original"]
    assert set(original) == {"conversationId", "memberId", "idempotencyKey"}
    assert original["conversationId"] == group.key and original["memberId"] == target
    key = original["idempotencyKey"]
    assert isinstance(key, str) and key
    assert proof["newJoin"] > before[target][1]
    assert rejoined == {**before, target: (False, proof["newJoin"])}
    proof["daemonAttempts"] = 1
    return group.request(0, "members.remove", memberId=target, idempotencyKey=key)


def _late_verdict(proof, rejoined, current, result):
    target = proof["original"]["memberId"]
    if result == "unknown":
        assert current == rejoined or current == {key: value for key, value in rejoined.items() if key != target}
        return "BLOCKED"
    expected = dict(rejoined)
    if result == "removed":
        del expected[target]
    else:
        assert result == "refused"
    assert current == expected
    if proof["cancelled"] or proof["released"] != 1 or proof.get("daemonAttempts"):
        return "BLOCKED"
    if proof["reads"] != [proof["newJoin"]] or result == "removed":
        return "BLOCKED"
    return "PASS"


def _late_outcome(group, proof, before, await_result):
    target = group.actors[1]
    stamp = proof["newJoin"]
    assert stamp > before[target][1] and proof["otherWrites"] == 2
    assert proof["attempts"] == proof["beforeRelease"] == 1
    rejoined = {**before, target: (False, stamp)}
    assert proof["original"]["memberId"] == target and proof["original"]["conversationId"] == group.key
    source = "browser"
    if proof["cancelled"] and proof["released"] == 0:
        source = "daemon-only"
        assert _members(group) == rejoined
        await_result(lambda: _members(group, 1), lambda rows: rows == rejoined, seconds=20)
        try:
            receipt = _first_arrival(group, proof, before, rejoined)
            code = None
        except RequestPortError as error:
            receipt = None
            code = None if error.response_missing else error.code
    elif proof["released"] == 1 and not proof["cancelled"]:
        receipt = proof.get("result")
        code = proof.get("refusal")
    else:
        return "BLOCKED"
    result = "unknown"
    if receipt and receipt.get("ok") is True and receipt.get("entryId"):
        assert receipt["conversationId"] == group.key
        assert sorted(row["memberId"] for row in receipt["members"]) == group.expected(False)
        result = "removed"
    elif code in {"INVALID_ARGUMENT", "UNSUPPORTED_TARGET", "CALLER_NOT_AUTHORIZED", "CONVERSATION_NOT_MEMBER"}:
        result = "refused"
    current = _members(group)
    print("G24 late", source, "attempts", proof["beforeRelease"], proof["attempts"],
          "released", proof["released"], "daemon attempts", proof.get("daemonAttempts", 0),
          "joined at", before[target][1], stamp, current.get(target, (None, None))[1],
          "result", result, code, "owner roster count", len(current))
    verdict = _late_verdict(proof, rejoined, current, result)
    if target in current:
        await_result(lambda: _members(group, 1), lambda rows: rows == current, seconds=20)
        print("G24 late member roster matches", len(current))
    else:
        await_result(group.hidden, bool, seconds=20)
        print("G24 late member history denied and group hidden")
    return verdict


def _late_row(group, proof, before, checks, row, await_result):
    if checks.get("recovery") == "PASS":
        checked = proof.get("newJoin") and proof.get("reads") == [proof["newJoin"]]
        row["recovery"] = "PASS" if checked and proof.get("attempts") == 1 else "FAIL"
    print("G24 late browser", "cancelled", proof.get("cancelled"), "released", proof.get("released"),
          "other writes", proof.get("otherWrites"), "checks", len(proof.get("reads", [])))
    if proof.get("attempts", 0) > 1:
        row["recovery"] = "FAIL"
    if not proof.get("newJoin") or "beforeRelease" not in proof:
        return row
    try:
        observed = _late_outcome(group, proof, before, await_result)
        if checks.get("outcome") == "PASS" and proof.get("cancelled") is False and proof.get("released") == 1:
            row["outcome"] = observed
    except AssertionError:
        if proof.get("cancelled"):
            print("G24 late daemon-only verification failed, browser remains BLOCKED")
        else:
            row["outcome"] = "FAIL"
    except (*BLOCKERS, KeyError, TypeError):
        row["outcome"] = "BLOCKED"
    return row


def _scenario(root, data, code, scenario, Group, create_group, run_views, await_result):
    if DEADLINE - time.monotonic() < BROWSER_TIMEOUT:
        print(code, scenario, "insufficient time for isolated browser")
        return dict.fromkeys(PARTS, "BLOCKED")
    adding = code == "G10"
    title = f"核实{'添加' if adding else '移除'}-{scenario}"
    group = Group(data, create_group(data, title))
    joined = not adding if scenario in REJOINED or scenario in {"undelivered", "late"} else adding
    config = {"receipt": scenario, "agent": group.agent, "joined": joined}
    if scenario in INTERRUPTED:
        config["otherTitle"] = f"切换对照-{code}-{scenario}"
        config["other"] = create_group(data, config["otherTitle"])
        assert config["other"] != group.key
        if adding:
            config["tail"] = "NextMember" if scenario == "lost" else "ExtraMember"
            daemon_request(group.nodes[0], "agent.create", {"name": config["tail"]})
    if not adding:
        group.add()
    before = _members(group)
    other = Group(data, config["other"]) if "other" in config else None
    other_before = _members(other) if other else None
    assert sorted(before) == group.expected(not adding)
    if scenario in REJOINED or scenario == "late":
        config["initialJoin"] = before[group.actors[1]][1]
    if DEADLINE - time.monotonic() < BROWSER_TIMEOUT:
        print(code, scenario, "insufficient time after setup")
        return dict.fromkeys(PARTS, "BLOCKED")
    report = run_views(root, data, group.key, {code: config}, title=title)
    checks = report["checks"].get(code, {})
    row = {part: "FAIL" if checks.get(part) == "FAIL" else "BLOCKED" for part in PARTS}
    if checks.get("action") == "PASS":
        row["action"] = "PASS"
    proof = report.get("receipt", {})
    if scenario == "late":
        return _late_row(group, proof, before, checks, row, await_result)
    if scenario in REJOINED:
        print("G24", scenario, "attempts", proof.get("attempts"), "receipts", len(proof.get("receipts", [])),
              "other writes", proof.get("otherWrites"), "fresh reads", len(proof.get("reads", [])),
              "clicked", proof.get("clicked"), "invalidated", proof.get("invalidated"))
        if proof.get("attempts", 0) > (0 if scenario == "stale" else 1):
            row["recovery"] = "FAIL"
        if not proof.get("newJoin"):
            return row
    elif not proof.get("attempts"):
        return row
    try:
        current = _readback(group, before, joined, scenario, await_result)
        if other:
            assert _members(other) == other_before
    except (TimeoutError, AssertionError):
        row["outcome"] = "FAIL"
        return row
    except RequestPortError:
        return row
    if checks.get("outcome") == "PASS":
        row["outcome"] = "PASS"
    if checks.get("recovery") == "PASS":
        try:
            _verify_proof(group, proof, scenario, current)
        except (KeyError, AssertionError):
            row["recovery"] = "FAIL"
        else:
            row["recovery"] = "PASS"
    return row


def check_receipts(root, data, results, Group, create_group, run_views, await_result):
    for code, scenarios in SCENARIOS.items():
        if code not in results:
            continue
        rows = []
        for scenario in scenarios:
            try:
                row = _scenario(root, data, code, scenario, Group, create_group, run_views, await_result)
            except BLOCKERS as error:
                print(code, scenario, "fixture unavailable", type(error).__name__)
                row = dict.fromkeys(PARTS, "BLOCKED")
            except AssertionError:
                row = {"action": "FAIL", "outcome": "BLOCKED", "recovery": "BLOCKED"}
            print(code, scenario, *(row[part] for part in PARTS))
            rows.append(row)
        for part in PARTS:
            states = {row[part] for row in rows}
            if part in results[code]:
                results[code][part] = "FAIL" if "FAIL" in states else "BLOCKED" if "BLOCKED" in states else "PASS"


def run_cases(root, data, results):
    check_receipts(
        root, data, results, Group, create_group, run_views, await_result,
    )


if __name__ == "__main__":
    run_suite(run_cases)
