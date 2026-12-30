"""A step that a workflow's own Agent failed has one attempt, received under that Agent's official id."""

from pathlib import Path
import runpy
import sys

import pytest

GRAPH = "wf-fixture"
NAME = f"{GRAPH}-worker"
OWNER = f"agent:e2e:pac-test:{NAME}"
FAILED = {"owner": OWNER, "state": "failed", "reasonRef": "failed:work"}
RECEIVER = "agent:e2e:pac-test:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"


@pytest.fixture(scope="module")
def check_attempt():
    runner = Path(__file__).resolve().parents[4] / "contract/e2e/run-pac-workflow-unified.py"
    before = list(sys.path)
    yield runpy.run_path(str(runner))["assert_one_failed_attempt"]
    sys.path[:] = before


def call(tool="workflow_fail", graph=GRAPH, receiver=RECEIVER):
    return tool, {"graphId": graph, "nodeId": "work", "requestId": "r1"}, receiver


def test_one_reported_failure_is_accepted_beside_other_work(check_attempt):
    check_attempt(GRAPH, NAME, FAILED, [("harness_read", {}, ""), call("workflow_complete", "wf-other"), call()])


@pytest.mark.parametrize("calls", [[], [call(), call()], [call("workflow_complete"), call()], [call(graph="wf-other")]])
def test_a_missing_or_repeated_attempt_is_rejected(check_attempt, calls):
    with pytest.raises(AssertionError, match="exactly one attempt"):
        check_attempt(GRAPH, NAME, FAILED, calls)


@pytest.mark.parametrize("receiver", ["", OWNER])
def test_the_receiver_must_have_an_official_id(check_attempt, receiver):
    with pytest.raises(AssertionError, match="no official receiver"):
        check_attempt(GRAPH, NAME, FAILED, [call(receiver=receiver)])


@pytest.mark.parametrize("name, receiver", [
    ("other-worker", RECEIVER), (NAME, "agent:other:pac-test:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"),
])
def test_the_receiver_must_belong_to_the_step(check_attempt, name, receiver):
    with pytest.raises(AssertionError, match="does not belong"):
        check_attempt(GRAPH, name, FAILED, [call(receiver=receiver)])


@pytest.mark.parametrize("failure", [
    {"state": "failed", "reasonRef": "pac:deadline-expired"},
    {"state": "failed"},
    {"state": "requested", "reasonRef": "failed:work"},
])
def test_the_failure_must_come_from_the_agent(check_attempt, failure):
    with pytest.raises(AssertionError, match="that the Agent reported"):
        check_attempt(GRAPH, NAME, {**failure, "owner": OWNER}, [call()])
