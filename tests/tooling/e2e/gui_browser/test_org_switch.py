"""E2E-032 needs the selected organisation and independent, successful reads."""

from pathlib import Path

import pytest


@pytest.fixture
def scenario(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "contract" / "e2e"))
    from _org_switch import phases

    return phases


def observed(phase, method, **fields):
    return {"phase": phase, "method": method, "status": 200, "ok": True, **fields}


@pytest.fixture
def trace():
    return {
        "facts": {
            "handoffConsumed": True,
            "selectorOptions": ["group-b", "group-a"],
            "viewedBefore": "group-a",
            "titleBefore": "First",
            "pageBefore": "chat",
            "pageAfterSelection": "chat",
            "target": "group-b",
            "targetLabel": "Second",
            "viewedInMembers": "group-b",
            "titleAfter": "Second",
            "ownerVisible": True,
            "topLevelMachinesTab": 1,
            "machinesEnabled": True,
            "machinesSelected": True,
            "machinesPanelVisible": True,
            "viewedAfterRefresh": "group-b",
            "titleAfterRefresh": "Second",
        },
        "requests": [
            observed("open", "org.list"),
            observed("open", "org.network", org="group-a"),
            observed("switch", "org.network", org="group-b"),
            observed("switch", "orgfs.members", summary={"spaceIds": ["b"]}),
            observed("refresh", "org.list"),
            observed("refresh", "org.network", org="group-b"),
        ],
        "boundary": {"crossOrigin": False, "hasAuthorization": False, "hasGrantInUrl": False},
    }


def outcome(scenario, trace):
    world = {
        "orgIds": ["group-a", "group-b"],
        "listRows": [
            {"org": "group-a", "name": "First", "spaceId": "a"},
            {"org": "group-b", "name": "Second", "spaceId": "b"},
        ],
    }
    report = scenario.Report()
    report.record("OS-00", scenario.PASS)
    scenario.assertions(report, world, trace)
    return report


def test_sidebar_selection_and_machine_tab_refresh(scenario, trace):
    assert outcome(scenario, trace).verdict() == ("PASS", 0)


@pytest.mark.parametrize(("field", "wrong", "step"), [
    ("selectorOptions", ["group-b", "group-b"], "OS-01"),
    ("viewedBefore", "group-b", "OS-01"),
    ("titleBefore", "Second", "OS-01"),
    ("pageBefore", None, "OS-03"),
    ("pageAfterSelection", "org", "OS-03"),
    ("targetLabel", "First", "OS-04"),
    ("titleAfter", "First", "OS-04"),
    ("viewedInMembers", "group-a", "OS-04"),
    ("ownerVisible", False, "OS-04"),
    ("topLevelMachinesTab", 0, "OS-05"),
    ("machinesEnabled", False, "OS-05"),
    ("machinesSelected", False, "OS-05"),
    ("machinesPanelVisible", False, "OS-05"),
    ("viewedAfterRefresh", "group-a", "OS-05"),
    ("titleAfterRefresh", "First", "OS-05"),
])
def test_stale_or_missing_view_fails(scenario, trace, field, wrong, step):
    trace["facts"][field] = wrong
    assert outcome(scenario, trace).outcomes[step][0] == "FAIL"


@pytest.mark.parametrize(("index", "invalid", "step"), [
    (1, {"ok": False}, "OS-02"),
    (2, {"org": "group-a"}, "OS-02"),
    (2, {"status": "failed"}, "OS-02"),
    (3, {"ok": False}, "OS-02"),
    (3, {"summary": {"spaceIds": ["b", "a"]}}, "OS-02"),
    (4, {"status": 500}, "OS-05"),
    (5, {"ok": False}, "OS-05"),
    (5, {"org": "group-a"}, "OS-05"),
    (5, {"phase": "switch"}, "OS-05"),
])
def test_reads_must_match_phase_and_scope(scenario, trace, index, invalid, step):
    trace["requests"][index].update(invalid)
    assert outcome(scenario, trace).outcomes[step][0] == "FAIL"


@pytest.mark.parametrize(("extra", "step"), [
    (observed("open", "org.network", org="other"), "OS-02"),
    (observed("switch", "org.network", org="group-a"), "OS-02"),
    (observed("switch", "org.list"), "OS-03"),
    (observed("refresh", "org.network", org="group-a"), "OS-05"),
    (observed("refresh", "orgfs.members", summary={"spaceIds": ["a"]}), "OS-05"),
    (observed("open", "org.fetch"), "OS-06"),
    (observed("switch", "org.use"), "OS-06"),
])
def test_unexpected_request_fails(scenario, trace, extra, step):
    trace["requests"].append(extra)
    assert outcome(scenario, trace).outcomes[step][0] == "FAIL"


@pytest.mark.parametrize("flag", ["crossOrigin", "hasAuthorization", "hasGrantInUrl"])
def test_boundary_violation_fails(scenario, trace, flag):
    trace["boundary"][flag] = True
    assert outcome(scenario, trace).outcomes["OS-06"][0] == "FAIL"
