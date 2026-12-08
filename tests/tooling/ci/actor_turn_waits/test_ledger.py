"""Self-test of the ledger rules (KP-213 CI hard gate, audit section 4.2)."""

from __future__ import annotations

import hashlib
import json

import pytest

from scripts.ci import actor_turn_waits as rules
from tests.tooling.ci.actor_turn_waits import fixture_tree as tree

HEAD = "3" * 40
OLD = ("cell-*", "src/mobe/fix/cell.py", "Cell.direct.<locals>._op", "wait")
NEW = ("cell-*", "src/mobe/fix/cell.py", "Cell.threads.<locals>._op", "join")


def encoded(ledger: dict) -> bytes:
    return json.dumps(ledger).encode()


def owner_override(row_key):
    return tree.ast_row(row_key, override={"pr": 9, "head": HEAD, "reason": "owner accepted this wait",
                                           "approvedBy": "owner"})


BASE = tree.ledger([tree.ast_row(OLD)])


def test_ledger_comparison_translates_a_verified_move():
    moved = {"from": "mobe.fix.cell.Cell", "to": "mobe.fix.cells.Cell"}
    head_row = tree.ast_row(OLD)
    head_row["path"] = "src/mobe/fix/cells.py"
    wiring = [{**row, "target": row["target"].replace("mobe.fix.cell:", "mobe.fix.cells:"),
               **({"module": "mobe.fix.cells"} if row.get("module") == "mobe.fix.cell" else {})}
              for row in tree.WIRING]
    head = tree.ledger([head_row], wiring=wiring)
    assert rules.compare_ledgers(BASE, head) != []
    resolve = rules.module_path_resolver({"src/mobe/fix/cells.py"})
    assert rules.compare_ledgers(rules.translate(BASE, [moved], resolve), head) == []


@pytest.mark.parametrize("mappings", [[], [{"from": "mobe.fix.cell.Cell", "to": "mobe.fix.cells.Cell"}]])
def test_translation_keeps_a_target_that_names_no_symbol(mappings):
    wide = {"kind": "receiver", "module": "mobe.fix.cell", "spelling": "app", "target": "mobe.fix.app.*",
            "reason": "app is the application, spread over mixins"}
    ledger = tree.ledger([tree.ast_row(OLD)], wiring=[*tree.WIRING, wide])
    resolve = rules.module_path_resolver({"src/mobe/fix/cells.py"})
    translated = rules.translate(ledger, mappings, resolve)
    assert translated["wiring"][-1]["target"] == "mobe.fix.app.*"
    assert mappings or rules.compare_ledgers(translated, ledger) == []


def test_the_committed_ledger_compares_clean_with_itself():
    ledger = rules.load(rules.ROOT / rules.LEDGER)
    assert rules.compare_ledgers(rules.translate(ledger, [], lambda _: None), ledger) == []


def test_override_row_still_fails_the_ledger_comparison():
    grown = tree.ledger([tree.ast_row(OLD), owner_override(NEW)])
    assert any("override PR #9" in line for line in rules.compare_ledgers(BASE, grown))


@pytest.mark.parametrize(("allowed", "branch", "pinned", "ok"), [
    (True, "dev", True, True), (False, "dev", True, False), (True, "feat/x", True, False), (True, "dev", False, False)])
def test_first_seed_conditions(monkeypatch, allowed, branch, pinned, ok):
    seed = encoded(BASE)
    monkeypatch.setattr(rules, "FIRST_SEED_SHA256", hashlib.sha256(seed).hexdigest() if pinned else "f" * 64)
    assert (rules.first_seed(seed, allowed=allowed, base_branch=branch) == []) is ok


@pytest.mark.parametrize("ref", ["", "abc", "0" * 40, "G" * 40])
def test_base_ref_must_be_a_full_sha(ref):
    with pytest.raises(rules.LedgerError):
        rules.base_ledger(ref)


@pytest.mark.parametrize("mutate", [
    lambda ledger: ledger["sites"][0].update(reason="short"),
    lambda ledger: ledger["sites"][0].update(override={"pr": 1}),
    lambda ledger: ledger.update(extra=1),
    lambda ledger: ledger["sites"][0].update(source="guess"),
])
def test_schema_violations_fail_closed(mutate):
    ledger = tree.ledger([tree.ast_row(OLD)])
    mutate(ledger)
    with pytest.raises(rules.LedgerError):
        rules.validate(ledger)
