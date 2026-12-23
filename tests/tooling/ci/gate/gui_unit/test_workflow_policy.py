"""The shape of the gui-unit job of the GitHub merge gate.

Only four of its steps always run. Every other step must carry the decision's
condition letter for letter, because a step added without it would run on
every pull request and one with a different condition would be skipped
without a word. Each rule is paired with a synthetic workflow that breaks
exactly that property: a reader that finds nothing proves only that it found
nothing.

What the job runs is asserted in test_github_gate_policy.py; when it runs is
asserted in test_scope.py of this directory.
"""

from __future__ import annotations

import copy

import pytest

import tests.support.ci_download.github_gate_policy as policy

CONDITION = "steps.scope.outputs.selected == 'true'"
CHECKOUT = "actions/checkout"
SETUP_UV = "astral-sh/setup-uv"
SETUP_NODE = "actions/setup-node"
DECISION = "Decide whether a gui-unit input changed"
PROOF = "Require the selection or an explicit non-selection"
ALWAYS = {CHECKOUT, SETUP_UV, DECISION, PROOF}
GATE_TEXT = policy.gate_path().read_text(encoding="utf-8")
GATE = policy.load(GATE_TEXT)


def named(step: dict) -> str:
    return step.get("name") or step.get("uses", "").partition("@")[0]


def steps(document: dict) -> list[dict]:
    return policy.jobs_of(document)["gui-unit"]["steps"]


def by_name(document: dict, name: str) -> dict:
    matches = [step for step in steps(document) if named(step) == name]
    assert len(matches) == 1, (name, len(matches))
    return matches[0]


def offenders(document: dict) -> list[str]:
    """Every step but the four that always run carries the decision's condition."""

    found: list[str] = []
    for index, step in enumerate(steps(document)):
        name = named(step)
        if name in ALWAYS:
            if "if" in step:
                found.append(f"gui-unit step[{index}] {name!r} must always run, but carries if {step['if']!r}")
        elif "if" not in step:
            found.append(f"gui-unit step[{index}] {name!r} carries no condition, so it runs on every pull request")
        elif step["if"] != CONDITION:
            found.append(f"gui-unit step[{index}] {name!r} condition is {step['if']!r}, not the scope decision")
    return found


def test_every_gui_unit_step_but_four_runs_only_when_selected():
    assert offenders(GATE) == []
    always = [named(step) for step in steps(GATE) if named(step) in ALWAYS]
    assert always == [CHECKOUT, SETUP_UV, DECISION, PROOF]
    assert len(steps(GATE)) == len(always) + sum(1 for step in steps(GATE) if step.get("if") == CONDITION)


@pytest.mark.parametrize(
    "case_id, mutate, fragment",
    [
        ("node-setup-loses-its-condition", lambda d: by_name(d, SETUP_NODE).pop("if"), "carries no condition, so it runs on every pull request"),
        ("unit-suite-loses-its-condition", lambda d: by_name(d, "Run the GUI unit suite").pop("if"), "'Run the GUI unit suite' carries no condition"),
        ("ran-step-loses-its-condition", lambda d: by_name(d, "").pop("if"), "carries no condition, so it runs on every pull request"),
        ("unit-suite-gets-another-condition", lambda d: by_name(d, "Run the GUI unit suite").update({"if": "always()"}), "condition is 'always()', not the scope decision"),
        ("a-condition-differs-by-one-character", lambda d: by_name(d, "Build the GUI").update({"if": CONDITION.replace("true", "True")}), "'Build the GUI' condition is"),
        ("a-new-step-without-a-condition", lambda d: steps(d).insert(4, {"name": "New check", "run": "node new.mjs"}), "'New check' carries no condition"),
        ("checkout-gets-a-condition", lambda d: by_name(d, CHECKOUT).update({"if": CONDITION}), "'actions/checkout' must always run"),
        ("decision-gets-a-condition", lambda d: by_name(d, DECISION).update({"if": "github.event_name == 'pull_request'"}), "'Decide whether a gui-unit input changed' must always run"),
        ("proof-gets-a-condition", lambda d: by_name(d, PROOF).update({"if": "always() && steps.scope.outputs.selected == 'true'"}), f"{PROOF!r} must always run"),
    ],
)
def test_a_gui_unit_step_whose_condition_is_wrong_is_reported(case_id, mutate, fragment):
    document = copy.deepcopy(GATE)
    mutate(document)
    assert document != GATE, case_id
    found = offenders(document)
    assert len(found) == 1 and fragment in found[0], (case_id, found)


def test_the_ran_step_is_the_last_conditional_step_and_feeds_the_proof():
    """The proof reads what the last step before it wrote. A step inserted
    between them, or a proof that reads another output, leaves a run that was
    cut short looking complete."""

    entries = steps(GATE)
    assert [named(step) for step in entries[-3:]] == ["Check sidebar popovers in Chrome", "", PROOF]
    assert entries[-2] == {"id": "ran", "if": CONDITION, "run": 'echo "passed=true" >> "${GITHUB_OUTPUT}"'}
    assert entries[-1]["env"] == {"PASSED": "${{ steps.ran.outputs.passed }}", "SELECTED": "${{ steps.scope.outputs.selected }}"}
    assert entries[0]["with"] == {"fetch-depth": 2, "persist-credentials": False}
