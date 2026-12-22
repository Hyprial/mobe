"""Self-test of the architecture-review side: exact trees, trigger, gate results and owner marks (audit 4.5)."""

from __future__ import annotations

import difflib
import hashlib
import json
import subprocess

import pytest

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_actor as actor
from tests.tooling.ci.actor_turn_waits import fixture_tree as tree

BASE, HEAD, MERGE = "b" * 40, "c" * 40, "d" * 40
DIRECT = ("cell-*", "src/mobe/fix/cell.py", "Cell.direct.<locals>._op", "wait")
JOIN = ("cell-*", "src/mobe/fix/cell.py", "Cell.threads.<locals>._op", "join")
GUARD = {f"{actor.GUARD_STEP} ({MERGE})": "success"}
GREEN = {"static": {f"Actor turn waits ({MERGE})": "success"}, "pytest (1)": GUARD, "pytest (2)": GUARD}


class FakeObjects:
    def __init__(self, trees: dict[str, tuple[dict, dict | None]]) -> None:
        self.trees, self.fetched = trees, []

    def fetch(self, shas):
        self.fetched.append(list(shas))
        missing = [sha for sha in shas if sha not in self.trees]
        if missing:
            raise ValueError(f"fetched commit does not match {missing[0]}")

    def sources(self, sha):
        return dict(self.trees[sha][0])

    def ledger(self, sha):
        ledger = self.trees[sha][1]
        return None if ledger is None else json.dumps(ledger).encode()


def change(path: str, old: str, new: str, status: str = "modified") -> dict:
    patch = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), n=0))
    return {"filename": path, "status": status, "patch": patch.split("\n", 2)[2] if patch else ""}


def pull(base_ref: str = "dev") -> dict:
    return {"number": 9, "base": {"ref": base_ref, "sha": BASE}, "head": {"sha": HEAD}, "merge_commit_sha": MERGE}


def run(objects, files, *, base_ref="dev", steps=GREEN, root=None, include_merge=True):
    if include_merge and MERGE not in objects.trees:
        objects.trees[MERGE] = (tree.SOURCES, FULL_LEDGER)
    return actor.check(pull(base_ref), files, [], objects=objects, root=root, steps=lambda _: steps)


LEDGER = tree.ledger([tree.ast_row(DIRECT)])
FULL_LEDGER = tree.ledger([tree.ast_row(row) for row in tree.EXPECTED])
TOUCHED_HELPERS = tree.HELPERS.replace("    return middle()\n", "    value = middle()\n    return value\n")
TOUCH = change("src/mobe/fix/helpers.py", tree.HELPERS, TOUCHED_HELPERS)


def test_untouched_pr_passes_with_the_untouched_line():
    objects = FakeObjects({BASE: (tree.SOURCES, LEDGER), HEAD: (tree.SOURCES, LEDGER)})
    verdict = run(objects, [{"filename": "docs/a.md", "status": "modified", "patch": "+x"}], steps=None)
    assert verdict.problems == [] and not verdict.touched
    assert verdict.line() == "actor turn：未触及" and verdict.status() == ("success", "未触及")


def test_a_change_to_a_reached_helper_is_touched_and_needs_the_gate_steps():
    objects = FakeObjects({BASE: (tree.SOURCES, LEDGER),
                           HEAD: ({**tree.SOURCES, "src/mobe/fix/helpers.py": TOUCHED_HELPERS}, LEDGER)})
    assert run(objects, [TOUCH]).touched
    assert run(objects, [TOUCH]).problems == []
    missing = run(objects, [TOUCH], steps=None)
    assert missing.problems == ["no completed gate run for this exact head and merge commit; rerun the gate"]
    skipped = run(objects, [TOUCH], steps={**GREEN, "pytest (2)": {f"{actor.GUARD_STEP} ({MERGE})": "skipped"}})
    assert skipped.problems == [f"gate step {actor.GUARD_STEP} ({MERGE}) in pytest (2): skipped"]
    unguarded = run(objects, [TOUCH], steps={**GREEN, "pytest (2)": {"Run the shard": "success"}})
    assert unguarded.problems == [f"gate step {actor.GUARD_STEP} ({MERGE}) in pytest (2): missing"]
    no_shards = run(objects, [TOUCH], steps={"static": GREEN["static"]})
    assert no_shards.problems == [f"gate step {actor.GUARD_STEP} ({MERGE}) in pytest (*): missing"]


def test_merge_scan_rejects_an_unledgered_wait_even_when_static_succeeds():
    objects = FakeObjects({BASE: (tree.SOURCES, FULL_LEDGER), HEAD: (tree.SOURCES, FULL_LEDGER),
                           MERGE: (tree.SOURCES, LEDGER)})
    verdict = run(objects, [TOUCH], steps=GREEN)
    assert any(problem.startswith("merge:") for problem in verdict.problems)
    assert any(note.startswith("merge actor turn scan: ") for note in verdict.notes)
    assert objects.fetched == [[BASE, HEAD], [MERGE]]


def test_clean_merge_tree_passes_without_a_static_step():
    objects = FakeObjects({BASE: (tree.SOURCES, FULL_LEDGER), HEAD: (tree.SOURCES, FULL_LEDGER),
                           MERGE: (tree.SOURCES, FULL_LEDGER)})
    verdict = run(objects, [TOUCH], steps={"pytest (1)": GUARD})
    assert verdict.problems == []


def test_merge_commit_that_cannot_be_fetched_fails_closed():
    objects = FakeObjects({BASE: (tree.SOURCES, FULL_LEDGER), HEAD: (tree.SOURCES, FULL_LEDGER)})
    verdict = run(objects, [TOUCH], steps=GREEN, include_merge=False)
    assert verdict.problems == [f"fail closed: fetched commit does not match {MERGE}"]


HELPERS_PATH, MOVED = "src/mobe/fix/helpers.py", "src/mobe/fix/helpers_moved.py"
EXTRA = "src/mobe/fix/extra.py"
EXTRA_TEXT = "import threading\n\n\ndef _await_more():\n    threading.Event().wait(1.0)\n"
WITHOUT_HELPERS = {path: text for path, text in tree.SOURCES.items() if path != HELPERS_PATH}
PATCHLESS = {
    "modified": (tree.SOURCES, {**tree.SOURCES, HELPERS_PATH: TOUCHED_HELPERS},
                 {"filename": HELPERS_PATH, "status": "modified"}),
    "renamed with edits": (tree.SOURCES, {**WITHOUT_HELPERS, MOVED: TOUCHED_HELPERS},
                           {"filename": MOVED, "previous_filename": HELPERS_PATH, "status": "renamed"}),
    "pure rename": (tree.SOURCES, {**WITHOUT_HELPERS, MOVED: tree.HELPERS},
                    {"filename": MOVED, "previous_filename": HELPERS_PATH, "status": "renamed"}),
    "renamed out of the product": (tree.SOURCES, WITHOUT_HELPERS,
                                   {"filename": "tools/helpers.py", "previous_filename": HELPERS_PATH,
                                    "status": "renamed"}),
    "added": (tree.SOURCES, {**tree.SOURCES, EXTRA: EXTRA_TEXT}, {"filename": EXTRA, "status": "added"}),
    "removed": ({**tree.SOURCES, EXTRA: EXTRA_TEXT}, tree.SOURCES, {"filename": EXTRA, "status": "removed"}),
}


@pytest.mark.parametrize("case", list(PATCHLESS))
def test_a_product_file_without_a_patch_counts_as_changed_in_full(case):
    base, head, file = PATCHLESS[case]
    verdict = run(FakeObjects({BASE: (base, LEDGER), HEAD: (head, LEDGER)}), [file])
    assert verdict.touched, verdict.notes
    assert not [line for line in verdict.problems if line.startswith("fail closed")]
    assert verdict.status()[1] != "未触及"


@pytest.mark.parametrize(("status", "side"), [("modified", "head"), ("modified", "base"),
                                              ("added", "head"), ("removed", "base")])
def test_a_product_file_missing_from_the_tree_it_is_read_from_fails_closed(status, side):
    trees = {"base": dict(tree.SOURCES), "head": dict(tree.SOURCES)}
    del trees[side][HELPERS_PATH]
    verdict = run(FakeObjects({BASE: (trees["base"], LEDGER), HEAD: (trees["head"], LEDGER)}),
                  [{"filename": HELPERS_PATH, "status": status}])
    assert f"fail closed: {HELPERS_PATH} is missing from the {side} tree" in verdict.problems
    assert verdict.status()[0] == "failure"


def test_stacked_pr_is_judged_on_its_exact_base_not_on_dev(tmp_path):
    stacked_base = tree.ledger([tree.ast_row(DIRECT), tree.ast_row(JOIN)])
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/actor-turn-waits-baseline.json").write_text(json.dumps(LEDGER))
    objects = FakeObjects({BASE: (tree.SOURCES, stacked_base), HEAD: (tree.SOURCES, stacked_base)})
    verdict = run(objects, [TOUCH], base_ref="feat/stack-1", root=tmp_path)
    assert objects.fetched == [[BASE, HEAD], [MERGE]]
    assert verdict.problems == []


def test_growth_against_the_exact_base_fails():
    grown = tree.ledger([tree.ast_row(DIRECT), tree.ast_row(JOIN)])
    objects = FakeObjects({BASE: (tree.SOURCES, LEDGER), HEAD: (tree.SOURCES, grown)})
    assert any("ledger row added" in line for line in run(objects, [TOUCH]).problems)


def test_a_commit_that_cannot_be_fetched_fails_closed():
    objects = FakeObjects({BASE: (tree.SOURCES, LEDGER)})
    verdict = run(objects, [TOUCH])
    assert verdict.problems == [f"fail closed: fetched commit does not match {HEAD}"]


def test_head_side_unresolved_fails_and_base_side_is_new_in_this_pr():
    extra = {"kind": "executor", "target": "mobe.fix.cell:Cell._run_new"}
    head_sources = {**tree.SOURCES, "src/mobe/fix/cell.py": tree.CELL.replace(
        "    def _state_call(", "    def _run_new(self, op):\n        return op()\n\n    def _state_call(")}
    added = tree.ledger([tree.ast_row(DIRECT)], wiring=[*tree.WIRING, extra])
    ok = run(FakeObjects({BASE: (tree.SOURCES, LEDGER), HEAD: (head_sources, added)}), [TOUCH])
    assert ok.problems == []
    assert any(note.startswith("base: new in this PR: wiring[4] executor") for note in ok.notes)
    bad = run(FakeObjects({BASE: (tree.SOURCES, LEDGER), HEAD: (tree.SOURCES, added)}), [TOUCH])
    assert any(line.startswith("head: wiring[4] executor") for line in bad.problems)


def test_a_new_override_row_is_marked_for_the_owner_in_report_and_status():
    override = {"pr": 9, "head": HEAD, "reason": "owner accepted this wait", "approvedBy": "owner"}
    grown = tree.ledger([tree.ast_row(DIRECT), tree.ast_row(JOIN, override=override)])
    verdict = run(FakeObjects({BASE: (tree.SOURCES, LEDGER), HEAD: (tree.SOURCES, grown)}), [TOUCH])
    report = verdict.report()
    assert report["summary"].startswith(actor.OWNER_CONFIRM)
    assert report["findings"][0].startswith(actor.OWNER_CONFIRM)
    assert verdict.line().startswith(actor.OWNER_CONFIRM)
    state, description = verdict.status()
    assert state == "failure" and description.startswith(actor.OWNER_CONFIRM)
    kept = run(FakeObjects({BASE: (tree.SOURCES, grown), HEAD: (tree.SOURCES, grown)}), [TOUCH])
    assert kept.overrides == [] and not kept.status()[1].startswith(actor.OWNER_CONFIRM)


NEWER_DEV, DEV_TIP = "1" * 40, "2" * 40


def gate_checked(monkeypatch, *, runs: bool, changed=(), parents=(BASE, HEAD), compare=None, duplicate=False, hidden=0):
    gate = {"id": 55, "event": "pull_request", "head_sha": HEAD, "pull_requests": [pull()]}

    def api(path, **_):
        if path.startswith("actions/workflows/gate.yml/runs?"):
            return {"workflow_runs": [gate] if runs else []}
        if path == "git/commits/" + MERGE:
            return {"parents": [{"sha": sha} for sha in parents]}
        if path == "git/ref/heads/dev":
            return {"ref": "refs/heads/dev", "object": {"type": "commit", "sha": DEV_TIP}}
        if path == f"compare/{parents[0]}...{DEV_TIP}":
            if compare is None:
                raise subprocess.CalledProcessError(1, ["gh", "api", path])
            return compare
        if path.startswith("contents/"):
            name, ref = path.removeprefix("contents/").split("?ref=")
            assert ref == MERGE
            data = (review.ROOT / name).read_bytes()
            return {"sha": "f" * 40 if name in changed else hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()}
        assert path == "actions/runs/55/jobs?per_page=100"
        rows = [{"name": job, "head_sha": HEAD, "steps": [{"name": step, "conclusion": result}
                                                               for step, result in job_steps.items()]}
                for job, job_steps in GREEN.items()]
        if duplicate:
            rows.append({**rows[1], "name": "Pytest (1)"})
        return {"total_count": len(rows) + hidden, "jobs": rows}

    monkeypatch.setattr(review, "api", api)
    objects = FakeObjects({BASE: (tree.SOURCES, LEDGER),
                           HEAD: ({**tree.SOURCES, HELPERS_PATH: TOUCHED_HELPERS}, LEDGER),
                           MERGE: (tree.SOURCES, FULL_LEDGER)})
    return actor.check(pull(), [TOUCH], [], objects=objects, root=None, steps=review.actor_gate_steps)


def test_stale_trusted_inputs_fail_with_the_changed_paths_and_a_rebase_hint(monkeypatch):
    assert gate_checked(monkeypatch, runs=True).problems == []
    changed = [actor.TRUSTED_INPUTS[1], actor.TRUSTED_INPUTS[4]]
    verdict = gate_checked(monkeypatch, runs=True, changed=changed)
    state, description = verdict.status()
    assert state == "failure" and verdict.report()["status"] == actor.CONTEXT
    finding = verdict.report()["findings"][0]
    assert all(part in finding for part in [*changed, MERGE, BASE, "rebase onto current dev and rerun the gate"])
    assert "rebase onto current dev and rerun the gate" in description
    assert not any(path in description for path in changed)


def test_no_gate_run_for_the_exact_pair_fails_with_its_own_hint(monkeypatch):
    verdict = gate_checked(monkeypatch, runs=False)
    state, description = verdict.status()
    assert state == "failure" and verdict.report()["status"] == actor.CONTEXT
    assert verdict.problems == ["no completed gate run for this exact head and merge commit; rerun the gate"]
    assert "rerun the gate" in description and "rebase" not in description


def test_duplicate_shard_job_name_fails_closed(monkeypatch):
    verdict = gate_checked(monkeypatch, runs=True, duplicate=True)
    assert any("duplicate gate job name" in problem for problem in verdict.problems)


def test_an_incomplete_job_list_fails_closed(monkeypatch):
    verdict = gate_checked(monkeypatch, runs=True, hidden=1)
    assert any("gate job list is incomplete" in problem for problem in verdict.problems)


def test_only_a_case_variant_of_pytest_does_not_count_as_a_shard():
    assert actor.gate_results({"Pytest (1)": GUARD}, MERGE) == [
        f"gate step {actor.GUARD_STEP} ({MERGE}) in pytest (*): missing"]


def test_a_gate_run_on_a_merge_over_a_newer_dev_still_gives_its_steps(monkeypatch):
    ahead = {"status": "ahead", "ahead_by": 15, "behind_by": 0}
    assert gate_checked(monkeypatch, runs=True, parents=(NEWER_DEV, HEAD), compare=ahead).problems == []
    assert set(review.actor_gate_steps(pull())) == set(GREEN) - {"static"}


@pytest.mark.parametrize("compare", [None, {"status": "diverged", "ahead_by": 3, "behind_by": 2},
                                     {"status": "behind", "ahead_by": 0, "behind_by": 3}])
def test_a_merge_parent_outside_the_dev_history_leaves_the_gate_missing(monkeypatch, compare):
    verdict = gate_checked(monkeypatch, runs=True, parents=(NEWER_DEV, HEAD), compare=compare)
    assert verdict.problems == [actor.GATE_MISSING]
    assert review.actor_gate_steps(pull()) is None


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def remote(tmp_path):
    origin = tmp_path / "origin"
    (origin / "src/mobe/fix").mkdir(parents=True)
    for path, text in tree.SOURCES.items():
        (origin / path).write_text(text)
    git(origin, "init", "-q", "-b", "dev")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "fixture")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git(checkout, "init", "-q")
    return origin, checkout, git(origin, "rev-parse", "HEAD")


def test_objects_fetch_exact_commits_and_read_their_trees(remote):
    origin, checkout, sha = remote
    objects = actor.Objects(checkout, str(origin))
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    objects.fetch([sha])
    assert objects.sources(sha) == tree.SOURCES
    assert objects.ledger(sha) is None


@pytest.mark.parametrize("sha", ["e" * 40, "0" * 40, "abc"])
def test_objects_fail_closed_on_a_sha_the_remote_does_not_give(remote, sha):
    origin, checkout, _ = remote
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    with pytest.raises(ValueError):
        actor.Objects(checkout, str(origin)).fetch([sha])
