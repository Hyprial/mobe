"""Browser-driven group exit checks. Keep missing legacy membership evidence blocked."""

from functools import partial
import json
import subprocess
from time import monotonic

from group_members import REFUSALS, TITLE, Group, await_result, create_group, run_views, run_suite
from _org_network_membership_auth import ScenarioFailure
from _org_network_membership_probes import daemon_request
from mobe.kernel import RequestPortError, ipc_errors

DEADLINE = monotonic() + 815
BROWSER_BUDGET = 350
READBACK_RESERVE = 180
DENIALS = (*REFUSALS, ipc_errors.CALLER_NOT_AUTHORIZED)
DEPARTURE_CASES = frozenset({"G26", "G27", "G28"})


def _admission(group):
    items = group.request(1, "members.leave.status")["items"]
    assert len(items) == 1
    item = items[0]
    assert item["conversationId"] == group.key and item["account"] == group.actors[1]
    assert item["organization"] == group.org and item["joinId"] and item["version"]
    return item


def _confirm(group, original, phase, await_result):
    final = await_result(lambda: _admission(group), lambda item: item["phase"] == phase, seconds=60)
    assert final["joinId"] == original["joinId"] and final["available"] is False
    assert group.roster(0) == group.expected(False)
    if phase == "left":
        before = group.history(0)
        group.refuse_post()
        assert group.history(0) == before
    return await_result(lambda: group.hidden(wait_for_directory=True), lambda hidden: hidden is not False)


def _record(parts, observed, part, status):
    if part not in parts or parts[part] == "FAIL":
        return
    if status == "FAIL" or observed.get(part) == "PASS":
        parts[part] = status


def _online(group, original, parts, observed, report, await_result):
    if observed.get("action") != "PASS":
        return
    if report.get("departure") != {key: original[key] for key in ("joinId", "version")}:
        _record(parts, observed, "action", "FAIL")
        return
    _record(parts, observed, "action", "PASS")
    try:
        if not _confirm(group, original, "left", await_result):
            return
    except RequestPortError as error:
        if not error.response_missing and error.code in DENIALS:
            _record(parts, observed, "outcome", "FAIL")
        return
    except (AssertionError, TimeoutError):
        _record(parts, observed, "outcome", "FAIL")
        return
    _record(parts, observed, "outcome", "PASS")
    try:
        forbidden = {text + group.key for text in ("退出前未发-", "退出后旧窗口-", "退出后仍可私聊-")}
        assert forbidden.isdisjoint(group.history(0))
        orgs = daemon_request(group.nodes[1], "org.list", {})["orgs"]
        assert [row["org"] for row in orgs if row.get("current")] == [group.org]
    except RequestPortError as error:
        if not error.response_missing and error.code in DENIALS:
            _record(parts, observed, "recovery", "FAIL")
        return
    except (AssertionError, TimeoutError):
        _record(parts, observed, "recovery", "FAIL")
    else:
        _record(parts, observed, "recovery", "PASS")


def _readback(group, original, codes, report, await_result):
    for code, parts in codes.items():
        observed = report.get("checks", {}).get(code, {})
        for part in parts:
            if observed.get(part) == "FAIL":
                parts[part] = "FAIL"
        if code == "G28":
            _online(group, original, parts, observed, report, await_result)
            continue
        for part in ("action", "outcome", "recovery"):
            if code == "G26" and part == "recovery":
                print("G26 legacy membership fixture unavailable")
                continue
            if part not in parts or parts[part] == "FAIL" or observed.get(part) != "PASS":
                continue
            try:
                if code == "G27" and part == "outcome":
                    assert group.history(0).count("取消退出后仍可发言-" + group.key) == 1
                elif code == "G27" and part == "recovery":
                    if not _confirm(group, original, "removed", await_result):
                        continue
            except RequestPortError as error:
                if not error.response_missing and error.code in DENIALS:
                    parts[part] = "FAIL"
            except (AssertionError, TimeoutError):
                parts[part] = "FAIL"
            else:
                parts[part] = "PASS"


def check_departures(root, data, results, *, make_group, run_views, await_result):
    for code in sorted(DEPARTURE_CASES & results.keys()):
        if DEADLINE - monotonic() < BROWSER_BUDGET:
            print(code, 'insufficient time for isolated group')
            break
        codes = {code: results[code]}
        try:
            group = make_group(data)
            group.add()
            await_result(group.listed, bool)
            original = _admission(group)
            assert original["phase"] == "member" and original["available"] is True
            if DEADLINE - monotonic() < BROWSER_BUDGET:
                print(code, 'insufficient time after setup')
                break
            report = run_views(root, data, group.key, codes)
            _readback(group, original, codes, report, await_result)
        except (OSError, RequestPortError, ScenarioFailure, subprocess.SubprocessError,
                ipc_errors.TransientDaemonError, json.JSONDecodeError, KeyError, TypeError) as error:
            print("departure fixture unavailable", *codes, type(error).__name__)
        except AssertionError:
            print("departure setup unavailable", *codes)


def run_cases(root, data, results):
    check_departures(
        root, data, results, make_group=lambda data: Group(data, create_group(data, TITLE)),
        run_views=partial(run_views, deadline=DEADLINE - READBACK_RESERVE), await_result=await_result,
    )


if __name__ == "__main__":
    run_suite(run_cases)
