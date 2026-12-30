"""The model of the hosted start scenario acts only on what the Agent itself read from its inbox."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.terminals.notices import NOTICE

RUNNER = Path(__file__).resolve().parents[4] / "contract" / "e2e" / "run-hosted-start.py"
NOW, OLD = "AT03_" + "a" * 32, "AT03_" + "b" * 32
TYPED = {"role": "user", "content": NOTICE}


def _tool(value: object) -> dict[str, Any]:
    return {"role": "tool", "content": json.dumps(value)}


READ = _tool({"items": [{"messageId": "m-old", "body": OLD}, {"messageId": "m-other", "body": "hello"},
                        {"messageId": "m-now", "body": NOW}]})
WHO = _tool({"actor": "agent:me"})
DONE = _tool({"ok": True})


@pytest.fixture
def model() -> Any:
    spec = importlib.util.spec_from_file_location("hosted_start_under_test", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with module.RoundModel() as model:
        model.expected, model.driver, model.round_nonce = "agent:me", "agent:driver", NOW
        yield model


@pytest.mark.parametrize(("messages", "wanted"), [
    ([{"role": "user", "content": NOW}], None),
    ([TYPED], ("harness_read", {})),
    ([TYPED, _tool({"items": [{"messageId": "m-old", "body": OLD}]})], None),
    ([TYPED, READ], ("harness_whoami", {})),
    ([TYPED, READ, WHO], ("harness_send", {"to": "agent:driver", "summary": NOW, "message": NOW})),
    ([TYPED, READ, WHO, DONE], ("harness_ack", {"messageId": "m-old"})),
    ([TYPED, READ, WHO, DONE, DONE], ("harness_ack", {"messageId": "m-now"})),
    ([TYPED, READ, WHO, DONE, DONE, DONE], None),
    ([TYPED, READ, WHO, DONE, DONE, DONE, TYPED], ("harness_read", {})),
])
def test_each_step_follows_from_what_was_read(model: Any, messages: list[dict[str, Any]], wanted: object) -> None:
    decided = model._decide({"messages": messages})
    assert (decided and decided[:2]) == wanted
    assert model.problem is None


def test_another_identity_is_reported_and_nothing_is_sent(model: Any) -> None:
    assert model._decide({"messages": [TYPED, READ, _tool({"actor": "agent:someone"})]}) is None
    assert "agent:me" in model.problem and "agent:someone" in model.problem
