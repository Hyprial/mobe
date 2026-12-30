"""The scripted model of the workflow scenarios acts only on what the Agent read, and once for each request."""

import json
from pathlib import Path
import sys

import pytest

from mobe.core.app.terminals.notices import NOTICE

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "contract/e2e"))
from _workflow_agents import FAIL_TASK, WorkingModel  # noqa: E402

AGENT = "agent:e2e:node:a.one"
TOOLS = [{"type": "function", "function": {"name": name}} for name in (
    "harness_read", "harness_read_body", "harness_reply", "workflow_complete", "workflow_fail")]


@pytest.fixture
def model():
    provider = WorkingModel()
    yield provider
    provider.server_close()


def step(request, task="Do it."):
    return {"messageId": f"m-{request}", "to": AGENT, "intent": "request", "body": (
        f"{task}\n\nComplete explicitly: call the workflow_complete tool with graphId g, nodeId work, "
        f"requestId {request} and reasonRef <evidence-reference>;")}


def read(*items):
    return [
        {"role": "user", "content": [{"type": "text", "text": NOTICE}]},
        {"role": "assistant", "tool_calls": [{"function": {"name": "harness_read", "arguments": "{}"}}]},
        {"role": "tool", "content": "Output:\n" + json.dumps({"ok": True, "items": list(items)})},
    ]


def called(call):
    return {"role": "assistant", "tool_calls": [{"function": {"name": call[0], "arguments": json.dumps(call[1])}}]}


def ask(model, messages, tools=TOOLS):
    return model.next_call({"messages": messages, "tools": tools})


def test_the_typed_line_only_makes_it_read(model):
    assert ask(model, read()[:1])[0] == "harness_read"
    assert ask(model, [{"role": "user", "content": step("r1")["body"]}]) is None


def test_it_completes_each_step_once(model):
    messages = read(step("r1"), step("r2"))
    for request in ("r1", "r2"):
        call = ask(model, messages)
        assert (call[0], call[1]["requestId"], call[1]["graphId"], call[1]["nodeId"]) == (
            "workflow_complete", request, "g", "work")
        messages += [called(call), {"role": "tool", "content": '{"ok":false}'}]
    assert ask(model, messages) is None


def test_a_later_line_makes_it_read_again(model):
    messages = read(step("r1"))
    messages += [called(ask(model, messages)), *read()[:1]]
    assert ask(model, messages)[0] == "harness_read"


def test_it_fails_the_task_that_asks_for_a_failure(model):
    call = ask(model, read(step("r1", FAIL_TASK)))
    assert call[0] == "workflow_fail" and call[1]["requestId"] == "r1"


def test_it_leaves_the_messages_of_a_named_agent_alone(model):
    model.left_alone.add(AGENT)
    assert ask(model, read()[:1])[0] == "harness_read"
    assert ask(model, read(step("r1"))) is None
    assert [item["messageId"] for item in model.received(AGENT)] == ["m-r1"] and not model.received("agent:e2e:node:a.two")


def test_it_replies_to_a_request_and_not_to_a_notice(model):
    plain = {"messageId": "m1", "to": AGENT, "intent": "request", "body": "hello"}
    call = ask(model, read(plain))
    assert call[:2] == ("harness_reply", {"messageId": "m1", "summary": "handled", "message": "handled"})
    assert ask(model, [*read(plain), called(call)]) is None
    assert ask(model, read({**plain, "intent": "notify"})) is None


def test_the_notice_before_a_repeated_step_gets_no_reply(model):
    notice = {"messageId": "m0", "to": AGENT, "intent": "request", "conversationId": "pac-g", "body": "Explicit rework"}
    assert ask(model, read(notice, step("r2")))[1]["requestId"] == "r2"
    assert ask(model, read(notice)) is None


def test_a_tool_the_program_does_not_offer_is_recorded(model):
    assert ask(model, read(step("r1")), tools=TOOLS[:1]) is None
    assert model.not_offered == ["workflow_complete"] and not model.calls
