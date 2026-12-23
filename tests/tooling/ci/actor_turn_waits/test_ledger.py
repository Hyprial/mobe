"""Self-test of the ledger rules and the dev push audit (KP-213 CI hard gate, audit sections 4.2 and 4.4)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess

import pytest

from scripts.ci import actor_turn_audit as audit
from scripts.ci import actor_turn_waits as rules
from tests.tooling.ci.actor_turn_waits import fixture_tree as tree

BEFORE, AFTER, HEAD = "1" * 40, "2" * 40, "3" * 40
OWNER = "the-owner"
OLD = ("cell-*", "src/mobe/fix/cell.py", "Cell.direct.<locals>._op", "wait")
NEW = ("cell-*", "src/mobe/fix/cell.py", "Cell.threads.<locals>._op", "join")
REVIEW_RUN = 77


def encoded(ledger: dict) -> bytes:
    return json.dumps(ledger).encode()


def github(*, status="success", creator="github-actions[bot]", path=audit.REVIEW_WORKFLOW,
           merged_by="someone", parents=(BEFORE,), pulls=1):
    statuses = [] if status is None else [
        {"context": "other", "state": "success", "creator": {"login": creator}, "target_url": ""},
        {"context": audit.CONTEXT, "state": status, "creator": {"login": creator},
         "target_url": f"https://github.com/example/demo/actions/runs/{REVIEW_RUN}"},
    ]
    pull = {"number": 9, "merged_at": "2026-12-07T00:00:00Z", "merge_commit_sha": AFTER,
            "head": {"sha": HEAD}, "merged_by": {"login": merged_by}}
    answers = {
        f"commits/{AFTER}": {"parents": [{"sha": sha} for sha in parents]},
        f"commits/{AFTER}/pulls": [pull] * pulls,
        f"commits/{HEAD}/statuses?per_page=100": statuses,
        f"actions/runs/{REVIEW_RUN}": {"path": path, "head_branch": "dev", "event": "workflow_run",
                                      "status": "in_progress", "conclusion": None},
        "pulls/9/commits?per_page=100&page=1": [{"sha": HEAD}],
    }

    def api(route):
        return answers[route]
    return api


def run(before_ledger, after_ledger, **kwargs):
    ledgers = {BEFORE: before_ledger, AFTER: after_ledger}
    owner = kwargs.pop("owner", OWNER)
    return audit.audit(BEFORE, AFTER, api=github(**kwargs), owner=owner,
                       ledger_at=lambda sha: None if ledgers[sha] is None else encoded(ledgers[sha]))


def owner_override(row_key):
    return tree.ast_row(row_key, override={"pr": 9, "head": HEAD, "reason": "owner accepted this wait",
                                           "approvedBy": "owner"})


BASE = tree.ledger([tree.ast_row(OLD)])
GROWN = tree.ledger([tree.ast_row(OLD), tree.ast_row(NEW)])


def test_unchanged_or_shrinking_ledger_needs_nothing():
    assert run(BASE, BASE, status=None) == []
    assert run(GROWN, BASE, status=None) == []


def test_a_merge_that_leaves_the_committed_ledger_alone_never_asks_github():
    seed = (rules.ROOT / rules.LEDGER).read_bytes()

    def no_api(route):
        raise AssertionError(f"the audit asked GitHub for {route}")
    assert audit.audit(BEFORE, AFTER, api=no_api, owner=None, ledger_at=lambda _: seed) == []


def test_growth_with_the_reviews_success_status_passes():
    assert run(BASE, GROWN) == []


def test_audit_accepts_only_the_current_wait_status():
    api = github()
    statuses = api(f"commits/{HEAD}/statuses?per_page=100")
    statuses[1]["context"] = "actor-turn-waits"
    assert not audit.reviewed(api, HEAD)
    statuses[1]["context"] = "no-new-blocking-waits"
    assert audit.reviewed(api, HEAD)


@pytest.mark.parametrize("problem", [{"status": None}, {"status": "failure"}, {"status": "pending"},
                                     {"creator": "someone-with-a-pat"}, {"path": ".github/workflows/gate.yml"}])
def test_growth_without_a_trusted_review_success_fails_closed(problem):
    problems = run(BASE, GROWN, **problem)
    assert any("ledger row added" in line for line in problems)
    assert any("no trusted no-new-blocking-waits success" in line for line in problems)


def test_growth_with_owner_forced_merge_and_override_row_passes():
    grown = tree.ledger([tree.ast_row(OLD), owner_override(NEW)])
    assert run(BASE, grown, status="failure", merged_by=OWNER) == []


@pytest.mark.parametrize("case", ["not-owner", "no-override", "wrong-head", "owner-unset"])
def test_forced_merge_needs_the_owner_and_a_matching_override(case):
    row = owner_override(NEW)
    if case == "no-override":
        row = tree.ast_row(NEW)
    if case == "wrong-head":
        row["override"]["head"] = "4" * 40
    grown = tree.ledger([tree.ast_row(OLD), row])
    merged_by = "someone" if case == "not-owner" else OWNER
    owner = None if case == "owner-unset" else OWNER
    assert run(BASE, grown, status=None, merged_by=merged_by, owner=owner) != []


def test_removed_helper_or_wiring_fails_without_review_even_for_the_owner():
    fewer_helpers = tree.ledger([tree.ast_row(OLD)], helpers=["_await_*"])
    fewer_wiring = tree.ledger([tree.ast_row(OLD)], wiring=tree.WIRING[:1])
    assert any("helper removed" in line for line in run(BASE, fewer_helpers, status=None, merged_by=OWNER))
    assert any("wiring row removed" in line for line in run(BASE, fewer_wiring, status=None, merged_by=OWNER))
    assert run(BASE, fewer_helpers) == []


def test_count_growth_counts_as_growth():
    assert run(BASE, tree.ledger([tree.ast_row(OLD, count=2)]), status=None) != []


@pytest.mark.parametrize("shape", [{"parents": ("5" * 40,)}, {"pulls": 0}, {"pulls": 2}])
def test_growth_in_a_push_that_is_not_one_merged_pr_fails_closed(shape):
    assert run(BASE, GROWN, **shape) != []


def test_deleted_ledger_fails_and_missing_on_both_sides_passes():
    assert run(BASE, None, status=None) != []
    assert run(None, None, status=None) == []


def git_in(repo, *args):
    env = {"PATH": os.environ["PATH"], "HOME": str(repo), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    done = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit_all(repo, message):
    git_in(repo, "add", "-A")
    git_in(repo, "commit", "-qm", message)
    return git_in(repo, "rev-parse", "HEAD")


def self_referencing_pull(tmp_path, override_head):
    """A real merged PR: the earlier commit leaves the ledger alone, the head commit adds the row."""

    repo = tmp_path / "repo"
    ledger_file = repo / rules.LEDGER
    ledger_file.parent.mkdir(parents=True)
    git_in(repo, "init", "-q", "-b", "dev")
    ledger_file.write_bytes(encoded(BASE))
    before = commit_all(repo, "base")
    git_in(repo, "checkout", "-qb", "fix")
    (repo / "notes.md").write_text("where the new row comes from\n", encoding="utf-8")
    early = commit_all(repo, "record the source")
    target = {"early": early, "before": before}.get(override_head, override_head)
    row = tree.ast_row(NEW, override={"pr": 9, "head": target, "reason": "owner accepted this wait",
                                      "approvedBy": "owner"})
    ledger_file.write_bytes(encoded(tree.ledger([tree.ast_row(OLD), row])))
    head = commit_all(repo, "add the row")
    git_in(repo, "checkout", "-q", "dev")
    git_in(repo, "merge", "-q", "--no-ff", "fix", "-m", "merge")
    return repo, before, early, head, git_in(repo, "rev-parse", "HEAD")


def merged_pull_api(before, after, head, commits, asked):
    pull = {"number": 9, "merged_at": "2026-12-08T00:00:00Z", "merge_commit_sha": after,
            "head": {"sha": head}, "merged_by": {"login": OWNER}}
    answers = {f"commits/{after}": {"parents": [{"sha": before}, {"sha": head}]},
               f"commits/{after}/pulls": [pull], f"commits/{head}/statuses?per_page=100": []}
    for page in range(1, 4):
        answers[f"pulls/9/commits?per_page=100&page={page}"] = [
            {"sha": sha} for sha in commits[(page - 1) * 100:page * 100]]

    def api(route):
        asked.append(route)
        return answers[route]
    return api


@pytest.mark.parametrize("filler", [0, 248])
def test_forced_merge_accepts_an_override_naming_an_earlier_commit_of_the_same_pull(tmp_path, monkeypatch,
                                                                                     filler):
    repo, before, early, head, after = self_referencing_pull(tmp_path, "early")
    monkeypatch.setattr(rules, "ROOT", repo)
    commits = [hashlib.sha1(str(n).encode()).hexdigest() for n in range(filler)] + [early, head]
    asked = []
    api = merged_pull_api(before, after, head, commits, asked)
    assert audit.audit(before, after, api=api, owner=OWNER, ledger_at=audit.git_ledger) == []
    assert sum(route.startswith("pulls/9/commits") for route in asked) == 1 + filler // 100


@pytest.mark.parametrize("override_head", ["before", "4" * 40])
def test_forced_merge_refuses_an_override_head_outside_the_pulls_commits(tmp_path, monkeypatch, override_head):
    repo, before, early, head, after = self_referencing_pull(tmp_path, override_head)
    monkeypatch.setattr(rules, "ROOT", repo)
    api = merged_pull_api(before, after, head, [early, head], [])
    problems = audit.audit(before, after, api=api, owner=OWNER, ledger_at=audit.git_ledger)
    assert any("no override for PR #9" in line for line in problems)


def test_bad_shas_fail_closed():
    assert audit.audit("0" * 40, AFTER, api=github(), owner=OWNER, ledger_at=lambda _: None)
    assert audit.audit(BEFORE, "abc", api=github(), owner=OWNER, ledger_at=lambda _: None)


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
