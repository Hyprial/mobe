"""The public ACC-6 runner schedules each registered browser slice once."""

from subprocess import CompletedProcess

import pytest

from scripts.verify import gui_wiring_acceptance as matrix


def test_acc6_public_entry_points_match_checkout_registration():
    registered = {flow.ident for flow in matrix.FLOWS}
    aggregate = matrix.by_id("ACC-6")
    assert aggregate.state == ("RUNNABLE" if "ACC-6-feed" in registered else "BLOCKED")
    assert [part.ident for part in aggregate.parts] == ["ACC-6-feed", "ACC-6-remaining"]
    assert matrix.by_id("ACC-6-remaining").state == "RUNNABLE"
    assert "19 项" in aggregate.name
    assert "3 项" in aggregate.parts[0].name
    assert "16 项" in aggregate.parts[1].name
    assert [flow.ident for flow in matrix.top_level_flows()] == [f"ACC-{n}" for n in range(1, 7)]


@pytest.mark.parametrize(("feed_registered", "feed_present", "feed_output", "returncode", "expected"), [
    (False, False, "", 0, "BLOCKED"),
    (True, False, "", 0, "BLOCKED"),
    (True, True, "ℹ pass 1 ℹ skipped 0", 0, "BLOCKED"),
    (True, True, "3 declared-only IPC refusals", 1, "FAIL"),
    (True, True, "3 declared-only IPC refusals", 0, "PASS"),
])
def test_acc6_runs_available_parts_and_requires_both_observations(
    tmp_path, monkeypatch, feed_registered, feed_present, feed_output, returncode, expected,
):
    feed_path = tmp_path / matrix.ACCEPTANCE / "feed/feed-unavailable.acceptance.mjs"
    remaining_path = tmp_path / matrix.ACCEPTANCE / "shell/remaining-unavailable.acceptance.mjs"
    remaining_path.parent.mkdir(parents=True)
    remaining_path.touch()
    if feed_present:
        feed_path.parent.mkdir(parents=True)
        feed_path.touch()
    registered = ()
    if feed_registered:
        registered = (matrix.Flow("ACC-6-feed", "feed", "RUNNABLE", "", (
            ("node", "--test", "--test-concurrency=1", str(feed_path.relative_to(tmp_path))),
        )),)
    monkeypatch.setattr(matrix, "built", lambda: True)
    called = []

    def execute(command, **kwargs):
        assert kwargs["env"]["MOBE_ACCEPTANCE_DRIVERS"] == "daemon"
        called.append(command[-1])
        if command[-1] == str(feed_path.relative_to(tmp_path)):
            return CompletedProcess(command, returncode, feed_output, "")
        return CompletedProcess(command, 0, "PASS ACC-6 remaining: 16 declared-only", "")

    monkeypatch.setattr(matrix.subprocess, "run", execute)
    result = matrix.run_flow(matrix.unavailable_flow(tmp_path, registered))
    assert result["state"] == expected
    assert [command["command"][-1] for command in result["commands"]] == called
    assert len(called) == 1 + feed_present
    assert result["parts"][1]["state"] == "PASS"
    if not feed_present:
        assert "GUI14" in result["reason"]
