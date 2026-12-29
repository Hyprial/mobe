"""The installed run keeps the ordinary journeys, device evidence and separate collaboration verdict distinct."""

import pytest

from scripts.ci.project_release import catalog, execute, paired
from tests.tooling.ci.project_release.devices.samples import metadata


def test_team_is_one_installed_journey_only_in_the_full_batch():
    all_cases = catalog.load("all")
    (team,) = (case for case in all_cases if case.code == "team")
    assert team.issue == 3114 and team.scope == "team"
    assert team.checks == (*catalog.DEFAULT_CHECKS, "section-2", "section-7")
    assert catalog.registered(team.test)
    assert sum(case.test == team.test for case in all_cases) == 1
    for issue, count in (("3180", 12), ("3181", 25)):
        current = [case for case in catalog.load(issue) if case.scope != "deferred"]
        assert team not in current and len(current) == count
        assert len({case.test for case in current}) == count
        assert all(catalog.registered(case.test) for case in current)


@pytest.mark.parametrize("code", ["F26.04", "F27.02"])
def test_missing_labs_never_erase_a_failed_single_device_check(code, tmp_path):
    (case,) = (case for case in catalog.load("3181") if case.code == code)
    assert catalog.registered(case.pair_test) and case.test != case.pair_test
    info = {**metadata(), "sha": "a" * 40, "batch": "b" * 64, "suite": "3181"}
    for role in paired.ROLES:
        job = paired.request(info, code, role)
        result = execute.run_file(case.pair_test, [case], info["sha"], info["batch"], tmp_path, pair=job)
        assert result == {code: {"status": "BLOCKED", "reason": "device"}}
    for single in ("PASS", "BLOCKED", "FAIL"):
        verdict = {"status": single}
        paired.combine(case, verdict, info, {})
        assert verdict["single"] == single
        assert verdict["status"] == ("FAIL" if single == "FAIL" else "BLOCKED")
