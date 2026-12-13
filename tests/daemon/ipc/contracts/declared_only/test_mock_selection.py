"""Every declared-only example can be chosen by the Contract Mock from its own params.

Decision notes (GUI rework C, review of PR 482, 2026-12-08):

- The GUI meets a declared-only method only through the Contract Mock.  The
  mock answers a request with the first example of the scenario whose params
  agree with it, else the first whose selector params agree
  (``selectCase`` in gui/contract-mock/contract.ts).  A key the request
  leaves out agrees with anything, so an example is reachable by params
  only if every earlier example of its scenario names one of its keys with
  another value.
- ``_select`` states both passes on the table the mock loads
  (gui/src/dev/contract-mock/contract.generated.json); the JavaScript
  conformance test pins the rule itself against the real selection.
- ``BY_NAME_ONLY`` lists the examples that params cannot reach, each with the
  reason; the GUI reaches them by case name or preset.  An entry that params
  can reach after all fails, so the list only shrinks.
- Decision update (2026-12-08): among the agreeing examples the mock prefers
  the one that matches the most keys the request supplies; ties keep the
  declared order.  So a GUI filter that sends one key (``{tag}`` or
  ``{conversationId}`` to ``feed.list``) gets the example naming that key,
  not the first example that omits it.  ``_select`` states the same rule, and
  its choice was compared with the JavaScript ``selectCase`` on every case.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.daemon.ipc.contracts.declared_only.test_declared_only import EXPECTED

TABLE = Path(__file__).resolve().parents[5] / "gui" / "src" / "dev" / "contract-mock" / "contract.generated.json"
SCENARIO_OF_KIND = {
    "success": "success",
    "empty": "empty",
    "unconfigured": "unconfigured",
    "domain-error": "error",
    "semantic-param-error": "error",
}
BY_NAME_ONLY: dict[tuple[str, str], str] = {
    ("daemon.restart", "replayed"): "a replay repeats the first call's idempotencyKey, so its params "
    "are those of accepted",
    ("user.device.list", "only-this-device"): "the method takes no params, so params cannot tell "
    "the two device lists apart",
}


def _table() -> dict[str, Any]:
    return json.loads(TABLE.read_text(encoding="utf-8"))["methods"]


def _same(left: Any, right: Any) -> bool:
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _agrees(example: dict[str, Any], params: dict[str, Any], selectors: list[str] | None) -> bool:
    return all(
        key not in params or _same(params[key], value) or (selectors is not None and key not in selectors)
        for key, value in example["params"].items()
    )


def _matched(example: dict[str, Any], params: dict[str, Any]) -> int:
    return sum(1 for key, value in example["params"].items() if key in params and _same(params[key], value))


def _select(entry: dict[str, Any], scenario: str, params: dict[str, Any]) -> str | None:
    candidates = [case for case in entry["examples"] if SCENARIO_OF_KIND.get(case["kind"]) == scenario]
    for selectors in (None, entry["selectors"]):
        agreeing = [case for case in candidates if _agrees(case, params, selectors)]
        if agreeing:
            return max(agreeing, key=lambda case: _matched(case, params))["name"]
    return None


def _cases() -> list[tuple[str, str, str]]:
    methods = _table()
    return [
        (name, case["name"], SCENARIO_OF_KIND[case["kind"]])
        for name in sorted(EXPECTED)
        for case in methods[name]["examples"]
        if case["kind"] in SCENARIO_OF_KIND
    ]


@pytest.mark.parametrize(("method", "case", "scenario"), _cases())
def test_each_example_is_chosen_by_its_own_params(method: str, case: str, scenario: str) -> None:
    entry = _table()[method]
    params = next(example["params"] for example in entry["examples"] if example["name"] == case)
    chosen = _select(entry, scenario, params)
    if (method, case) in BY_NAME_ONLY:
        assert chosen != case, f"{method} {case} is reachable by params; drop it from BY_NAME_ONLY"
    else:
        assert chosen == case, f"{method}: params of {case} choose {chosen}"


def _params_of(method: str, case: str) -> dict[str, Any]:
    return next(example["params"] for example in _table()[method]["examples"] if example["name"] == case)


@pytest.mark.parametrize(
    ("request_key", "case"),
    [("tag", "by-tag"), ("conversationId", "by-conversation"), ("list", "liked")],
)
def test_one_supplied_key_chooses_the_example_that_names_it(request_key: str, case: str) -> None:
    request = {request_key: _params_of("feed.blocks.list", case)[request_key]}
    assert _select(_table()["feed.blocks.list"], "success", request) == case


def test_a_batch_read_with_any_subject_list_gets_the_fixed_examples() -> None:
    entry = _table()["avatar.list"]
    assert "subjects" not in entry["selectors"]
    for subjects in (["user:someone-else"], ["g.bbbbbbbbbbbbbbbbbbbbbbbbbb", "user:alice"]):
        assert _select(entry, "success", {"subjects": subjects}) == "three-subjects"
        assert _select(entry, "empty", {"subjects": subjects}) == "never-set"


def test_by_name_only_names_declared_examples() -> None:
    methods = _table()
    for method, case in BY_NAME_ONLY:
        assert method in EXPECTED
        assert case in {example["name"] for example in methods[method]["examples"]}
