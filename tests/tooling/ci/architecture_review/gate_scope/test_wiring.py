"""The review driver uses the structural gate.yml comparison and reads complete gate evidence."""

from __future__ import annotations

import base64

import pytest

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_actor as actor
from scripts.ci.gate_workflow_scope import compare

TRUSTED = (review.ROOT / review.GATE_WORKFLOW).read_text(encoding="utf-8")
MERGE, PARENT, HEAD = "c" * 40, "b" * 40, "a" * 40
NEW_JOB = "\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
WITH_JOB = TRUSTED.replace("\n  gate:\n", NEW_JOB + "\n  gate:\n", 1)
PROTECTED = TRUSTED.replace("shard: [1, 2, 3, 4]", "shard: [1, 2, 3]", 1)
SPECIAL = ("\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\r")


def serve(monkeypatch, *, parent: str, merge: str, tamper: bool = False):
    def api(path, **_):
        if path == "git/commits/" + MERGE:
            return {"parents": [{"sha": PARENT}, {"sha": HEAD}]}
        name, ref = path.removeprefix("contents/").split("?ref=")
        if name == review.GATE_WORKFLOW:
            blob = {PARENT: parent, MERGE: merge}[ref].encode()
        else:
            blob = (review.ROOT / name).read_bytes()
        return {"sha": "f" * 40 if tamper else review.blob_id(blob), "content": base64.b64encode(blob).decode()}

    monkeypatch.setattr(review, "api", api)


@pytest.mark.parametrize("inputs", [review.REPRODUCTION_INPUTS, actor.TRUSTED_INPUTS])
def test_a_new_independent_job_keeps_the_gate_trusted(monkeypatch, inputs):
    assert WITH_JOB != TRUSTED
    serve(monkeypatch, parent=TRUSTED, merge=WITH_JOB)
    assert review.changed_inputs(MERGE, inputs) == []


@pytest.mark.parametrize("inputs", [review.REPRODUCTION_INPUTS, actor.TRUSTED_INPUTS])
def test_a_protected_change_by_the_pr_needs_the_owner(monkeypatch, inputs):
    assert PROTECTED != TRUSTED
    serve(monkeypatch, parent=TRUSTED, merge=PROTECTED)
    with pytest.raises(actor.ProtectedGateChange) as caught:
        review.changed_inputs(MERGE, inputs)
    assert caught.value.reasons == ["pytest: protected job changed"]


def test_a_merge_over_an_older_dev_asks_for_a_rebase(monkeypatch):
    serve(monkeypatch, parent=PROTECTED, merge=PROTECTED)
    changed = review.changed_inputs(MERGE, actor.TRUSTED_INPUTS)
    assert changed == [review.GATE_WORKFLOW]
    assert actor.StaleInputs(changed, MERGE, PARENT).reason == actor.REBASE_HINT


def test_content_that_does_not_match_its_blob_id_fails_closed(monkeypatch):
    serve(monkeypatch, parent=TRUSTED, merge=WITH_JOB, tamper=True)
    with pytest.raises(actor.ProtectedGateChange, match="cannot read gate.yml"):
        review.changed_inputs(MERGE, [review.GATE_WORKFLOW])


@pytest.mark.parametrize("mark", SPECIAL, ids=[f"U+{ord(mark):04X}" for mark in SPECIAL])
def test_special_line_breaks_cannot_hide_a_required_result(mark):
    wanted = '          test "${STATIC}" = success\n'
    assert wanted in TRUSTED
    changed = TRUSTED.replace(wanted, f'          echo "x"{mark}{wanted}', 1)
    assert compare(TRUSTED, changed)


@pytest.mark.parametrize("escape", ["\\L", "\\P", "\\N", "\\r", "\\0"])
def test_escaped_special_characters_in_a_quoted_value_fail_closed(escape):
    changed = TRUSTED.replace("\n  gate:\n", NEW_JOB.replace("echo ok", f'"echo{escape}ok"') + "\n  gate:\n", 1)
    assert any("control or special line-break character" in reason for reason in compare(TRUSTED, changed))


@pytest.mark.parametrize(("value", "allowed"), [("read", True), ("none", True), ("write", False), ("READ", False)])
def test_a_new_job_may_ask_only_for_read_permissions(value, allowed):
    job = NEW_JOB.replace("    steps:", f"    permissions:\n      contents: {value}\n    steps:")
    assert (compare(TRUSTED, TRUSTED.replace("\n  gate:\n", job + "\n  gate:\n", 1)) == []) is allowed


def gate_text(second: str) -> str:
    return ("jobs:\n  gate:\n    needs: [one, two]\n    runs-on: x\n    steps:\n      - name: Result\n        env:\n"
            f"          ONE: ${{{{ needs.one.result }}}}\n          TWO: ${{{{ needs.{second}.result }}}}\n"
            '        run: |\n          test "${ONE}" = success\n          test "${TWO}" = success\n')


def test_every_added_need_must_have_its_own_result_tested():
    old = "jobs:\n  gate:\n    needs: []\n    runs-on: x\n    steps:\n      - name: Result\n        run: |\n"
    old += "          set -e\n"
    new = {second: gate_text(second).replace("run: |\n", "run: |\n          set -e\n") for second in ("one", "two")}
    assert compare(old, new["two"]) == []
    assert "gate: result inputs changed" in compare(old, new["one"])


def job(name, *steps):
    return {"name": name, "head_sha": HEAD, "steps": [{"name": step, "conclusion": result} for step, result in steps]}


def evidence(monkeypatch, *jobs, total=None):
    pull = {"head": {"sha": HEAD}, "base": {"sha": PARENT}}
    monkeypatch.setattr(review, "gate_run", lambda _: ({"id": 5}, MERGE))
    monkeypatch.setattr(review, "changed_inputs", lambda *_: [])
    monkeypatch.setattr(review, "api", lambda _: {"total_count": len(jobs) if total is None else total,
                                                 "jobs": list(jobs)})
    return pull


GENERATED = f"{review.GENERATED_STEP} ({MERGE})"
GUARD = f"{actor.GUARD_STEP} ({MERGE})"


@pytest.mark.parametrize(("jobs", "total", "verified"), [
    ([job("static", (GENERATED, "success"))], None, True),
    ([job("static", (GENERATED, "failure"))], None, False),
    ([job("static", (GENERATED, "success"))], 101, False),
    ([job("static", (GENERATED, "success")), job("Static", (GENERATED, "success"))], None, False),
    ([job("static", (GENERATED, "failure"), (GENERATED, "success"))], None, False),
    ([job("static", (GENERATED, "success"), (GENERATED.upper(), "success"))], None, False),
    ([job("STATIC", (GENERATED, "success"))], None, False),
])
def test_generated_evidence_needs_one_complete_unambiguous_answer(monkeypatch, jobs, total, verified):
    assert review.verified_generated(evidence(monkeypatch, *jobs, total=total)) is verified


def test_a_repeated_guard_step_fails_closed(monkeypatch):
    pull = evidence(monkeypatch, job("pytest (1)", (GUARD, "failure"), (GUARD, "success")))
    with pytest.raises(ValueError, match="duplicate gate step name"):
        review.actor_gate_steps(pull)


def with_job(body: str) -> str:
    return TRUSTED.replace("\n  gate:\n", body + "\n  gate:\n", 1)


NEW_STEP = "      - name: New check\n        run: python scripts/ci/new.py\n"


@pytest.mark.parametrize(("changed", "reason"), [
    (with_job(NEW_JOB.replace("    steps:", "    continue-on-error: true\n    steps:")), "extra: failures are ignored"),
    (with_job(NEW_JOB + "        continue-on-error: true\n"), "extra: failures are ignored"),
    (with_job(NEW_JOB + "        Uses: someone/thing@v1\n"), "extra: unsupported step key Uses"),
    (TRUSTED.replace("\n  pytest:\n", "\n" + NEW_STEP + "        continue-on-error: true\n\n  pytest:\n", 1),
     "static: failures are ignored"),
], ids=["job", "job-step", "job-step-key", "static-step"])
def test_new_checks_must_not_ignore_their_own_failures(changed, reason):
    assert changed != TRUSTED
    assert reason in compare(TRUSTED, changed)


def test_a_new_job_may_check_out_the_code_and_run_conditionally():
    job = NEW_JOB.replace("      - run: echo ok\n", "      - uses: actions/checkout@v4\n      - run: echo continue-on-error\n        if: always()\n")
    assert compare(TRUSTED, with_job(job)) == []
