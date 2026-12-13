"""Self-test of the static actor turn wait scan (KP-213 CI hard gate, audit section 4.1 table)."""

from __future__ import annotations

import pytest

from scripts.ci import actor_turn_waits_ast as scanner
from tests.tooling.ci.actor_turn_waits import fixture_tree as tree


@pytest.fixture(scope="module")
def scan():
    return scanner.scan(tree.SOURCES, tree.HELPER_PATTERNS, tree.WIRING)


def test_the_actor_entry_resolves_to_its_handler(scan):
    assert [(e.actor, [h.key for h in e.handlers]) for e in scan.entries] == [
        ("cell-*", ["mobe.fix.cell:Cell._receive"])]


def test_positive_waits_are_found_and_nothing_else(scan):
    assert set(scan.findings) == tree.EXPECTED
    assert scan.unresolved == [] and scan.errors == []


def test_direct_primitive_in_an_op_closure(scan):
    assert ("cell-*", "src/mobe/fix/cell.py", "Cell.direct.<locals>._op", "wait") in scan.findings


def test_helper_two_calls_below_the_layer_with_its_chain(scan):
    key = ("cell-*", "src/mobe/fix/helpers.py", "middle", "helper:_await_*")
    assert scan.chains[key] == ["mobe.fix.cell:Cell.two_helpers.<locals>._op", "mobe.fix.helpers:outer",
                                "mobe.fix.helpers:middle"]


def test_wait_injected_through_a_wiring_callback(scan):
    key = ("cell-*", "src/mobe/fix/wiring.py", "injected_wait", "helper:_await_*")
    assert scan.chains[key][-1] == "mobe.fix.wiring:injected_wait"


def test_state_call_self_loop(scan):
    assert ("cell-*", "src/mobe/fix/cell.py", "Cell.self_loop.<locals>._op", "helper:_state_call") in scan.findings


def test_decorator_wrapper_is_reached(scan):
    assert ("cell-*", "src/mobe/fix/helpers.py", "locked.<locals>.wrapper", "helper:_await_*") in scan.findings


def test_negative_cases_are_not_findings(scan):
    functions = {key[2] for key in scan.findings}
    assert not any(name.startswith(("Cell.nonblocking", "Cell.done_future", "Cell.plain", "EffectLane"))
                   for name in functions)
    assert not any("effects.py" in key[1] for key in scan.findings)


def test_a_project_method_named_join_is_not_a_primitive(scan):
    assert scan.findings[("cell-*", "src/mobe/fix/cell.py", "Cell.threads.<locals>._op", "join")] == 1


def test_wiring_row_with_a_wrong_qualname_fails_closed():
    wrong = [row if row["kind"] != "callback" else {**row, "target": "mobe.fix.wiring:injected"} for row in tree.WIRING]
    result = scanner.scan(tree.SOURCES, tree.HELPER_PATTERNS, wrong)
    assert result.unresolved == [
        "wiring[1] callback mobe.fix.cell self._inject -> mobe.fix.wiring:injected: qualname not in tree"]
    assert ("cell-*", "src/mobe/fix/wiring.py", "injected_wait", "helper:_await_*") not in result.findings


@pytest.mark.parametrize(("row", "message"), [
    ({"kind": "executor", "target": "mobe.fix.cell:Cell._run"}, "qualname not in tree"),
    ({"kind": "receiver", "module": "mobe.fix.cell", "spelling": "x", "target": "mobe.fix.helpers:Nope"},
     "class not in tree"),
    ({"kind": "receiver", "module": "mobe.fix.gone", "spelling": "x", "target": "mobe.fix.helpers:Store"},
     "module not in tree"),
    ({"kind": "receiver", "module": "mobe.fix.cell", "spelling": "x", "target": "mobe.nowhere.*"},
     "no module under package"),
    ({"kind": "tunnel", "target": "x"}, "unknown kind"),
])
def test_every_wiring_kind_must_resolve(row, message):
    result = scanner.scan(tree.SOURCES, tree.HELPER_PATTERNS, [*tree.WIRING, row])
    assert len(result.unresolved) == 1 and result.unresolved[0].endswith(message)


def test_helper_pattern_that_matches_no_call_fails_closed():
    result = scanner.scan(tree.SOURCES, [*tree.HELPER_PATTERNS, "_awiat_*"], tree.WIRING)
    assert result.unresolved == ["helper _awiat_*: matches no call in tree"]


def test_unresolvable_entry_is_a_finding():
    sources = dict(tree.SOURCES)
    sources["src/mobe/fix/opaque.py"] = (
        "from mobe.kernel import ActorSpec\n\n\ndef start(engine, make):\n"
        "    engine.spawn(ActorSpec(name='opaque', handler_factory=make))\n")
    result = scanner.scan(sources, tree.HELPER_PATTERNS, tree.WIRING)
    assert ("opaque", "src/mobe/fix/opaque.py", "start", "unresolved-entry") in result.findings


def test_parse_error_is_reported():
    result = scanner.scan({**tree.SOURCES, "src/mobe/fix/broken.py": "def (:\n"}, tree.HELPER_PATTERNS, tree.WIRING)
    assert result.errors and result.errors[0].startswith("src/mobe/fix/broken.py")
