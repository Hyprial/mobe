"""Design and discussion references in the live PR body, with GitHub responses stubbed."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
REPO = "org/project"
ISSUE = "Issue: #23\nCloses: #23"
URL = f"https://api.github.com/repos/{REPO}"
PARENT = f"{URL}/issues/22"
BOTH = f"Design-PR: #14\n{ISSUE}"
PRODUCT = [{"filename": "src/tool.py", "status": "modified"}]
DESIGN = {"filename": "docs/design/plan.md", "status": "added"}


@pytest.fixture
def gate():
    from scripts.ci import check_design_first

    return check_design_first


def pull(title="feat: new tool", body=BOTH, *, base="dev", head="intg/tool", repo=REPO):
    return {
        "title": title, "body": body, "changed_files": 1,
        "base": {"ref": base}, "head": {"ref": head, "repo": {"full_name": repo}},
    }


@pytest.fixture
def responses():
    return {
        "issues/23": {"number": 23, "state": "closed", "repository_url": URL, "parent_issue_url": PARENT,
                      "labels": [{"name": "impl"}], "sub_issues_summary": {"total": 0}},
        "pulls/14": {"number": 14, "merged": True, "base": {"ref": "dev"}, "changed_files": 2},
        "pulls/14/files?per_page=100": [[{"filename": "README.md"}], [DESIGN]],
    }


def test_dependency_pr_does_not_require_issue_or_close_anything(gate):
    pr = pull(body="", title="Bump Python dependencies")
    pr["user"] = {"login": "dependabot[bot]", "type": "Bot"}
    pr["base"]["repo"] = {"full_name": REPO}
    api = Mock()
    assert gate.check(pr, [{"filename": "uv.lock"}], REPO, api) is None
    api.assert_not_called()

    pr["user"]["login"] = "developer"
    with pytest.raises(ValueError, match="Issue"):
        gate.check(pr, [{"filename": "uv.lock"}], REPO, api)
    api.assert_not_called()


def test_parse_visible_standalone_lines(gate):
    body = (
        "<!--\nIssue: #1\n-->\n> Issue: #2\n"
        "````text\n```\nDesign-PR: #3\n````\n~~~\nIssue: #4\n~~~\n"
        "See Issue: #5\r\nIssue: #23  \r\nDesign-PR: #14\r\n"
    )
    assert gate.parse_trailers(body) == {"Issue": 23, "Design-PR": 14}


@pytest.mark.parametrize("line", [
    "Issue: 23", "Issue: #0", "Issue: #23x", "Issue: #23 extra", "Issue: org/project#23",
    "Issue:\n#23", "Issue: #23\nIssue: #24", "> Issue: #23", "    Issue: #23",
    "<!--\nIssue: #23\n-->", "```\nIssue: #23\n```",
])
def test_invalid_or_ambiguous_issue_never_reaches_api(gate, line):
    api = Mock()
    with pytest.raises(ValueError, match="Issue"):
        gate.check(pull(body=f"Design-PR: #14\n{line}"), PRODUCT, REPO, api)
    api.assert_not_called()


@pytest.mark.parametrize("title,path", [
    ("feat(scope)!: add", "scripts/tool.py"),
    ("refactor: split", "tools/build.sh"),
    ("design-implementation(gui): wire", "gui/vite.config.ts"),
    ("intg: node", "src/tool.py"), ("docs: mixed", "gui/src/page.ts"),
    ("perf: speed up", "sidecar/a.go"), ("client", "clients/native/code.rs"),
    ("build: wire", "contract/schema.json"),
])
def test_implementation_needs_both_references(gate, title, path):
    with pytest.raises(ValueError, match="Design-PR"):
        gate.check(pull(title, ISSUE), [{"filename": path}], REPO, Mock())


def test_rename_out_of_product_tree_still_requires_design(gate):
    files = [{"filename": "docs/tool.md", "previous_filename": "src/tool.py", "status": "renamed"}]
    with pytest.raises(ValueError, match="Design-PR"):
        gate.check(pull("docs: move", ISSUE), files, REPO, Mock())


@pytest.mark.parametrize("title,path", [
    ("fix(core): repair", "src/tool.py"), ("test: coverage", "tests/test_tool.py"),
    ("ci: check", "scripts/ci/check.py"), ("chore: tidy", "tools/build.sh"),
    ("feat: design", "docs/design/plan.md"), ("refactor: docs", "README.md"),
    ("docs: guide", "docs/guides/guide.md"), ("build: setup", "gui/src-extra/tool.ts"),
])
def test_issue_only_still_checks_issue(gate, responses, title, path):
    api = Mock(side_effect=responses.__getitem__)
    files = [{"filename": path}]
    if path.startswith("docs/design/"):
        responses["issues/23"]["labels"] = [{"name": "design"}]
    gate.check(pull(title, ISSUE), files, REPO, api)
    assert api.call_args_list == [call("issues/23")]
    with pytest.raises(ValueError, match="Issue"):
        gate.check(pull(title, None), files, REPO, api)


@pytest.mark.parametrize("pr", [pull(base="main"), pull(base="intg/tool"), pull(head="release/v1.2.3")])
def test_out_of_scope_or_release_requires_no_references(gate, pr):
    api = Mock()
    gate.check({**pr, "body": None}, PRODUCT, REPO, api)
    api.assert_not_called()


@pytest.mark.parametrize("pr", [pull(repo="fork/project", head="release/v1"), pull(head="release-notes/v1")])
def test_release_exemption_belongs_to_repository_release_branches(gate, pr):
    with pytest.raises(ValueError, match="Issue"):
        gate.check({**pr, "body": None}, PRODUCT, REPO, Mock())


@pytest.mark.parametrize("state", ["open", "closed"])
def test_merged_design_on_later_page_and_real_issue(gate, responses, state):
    responses["issues/23"]["state"] = state
    api = Mock(side_effect=responses.__getitem__)
    gate.check(pull(), PRODUCT, REPO, api)
    assert api.call_args_list == [call(key) for key in responses]


@pytest.mark.parametrize("change", [
    {"pull_request": {}}, {"number": 24}, {"repository_url": "https://api.github.com/repos/other/repo"},
])
def test_issue_must_be_the_requested_issue_in_this_repo(gate, responses, change):
    responses["issues/23"].update(change)
    with pytest.raises(ValueError, match="Issue"):
        gate.check(pull(), PRODUCT, REPO, responses.__getitem__)


@pytest.mark.parametrize("change", [
    {"merged": False, "state": "closed"}, {"base": {"ref": "main"}}, {"changed_files": 3},
])
def test_wrong_merge_or_incomplete_design_files_fail(gate, responses, change):
    responses["pulls/14"].update(change)
    with pytest.raises(ValueError, match="Design-PR"):
        gate.check(pull(), PRODUCT, REPO, responses.__getitem__)


@pytest.mark.parametrize("file", [
    {"filename": "docs/designs/a.md", "status": "added"}, {**DESIGN, "status": "removed"},
])
def test_design_must_add_or_update_a_document(gate, responses, file):
    responses["pulls/14/files?per_page=100"][1] = [file]
    with pytest.raises(ValueError, match="docs/design/"):
        gate.check(pull(), PRODUCT, REPO, responses.__getitem__)


@pytest.mark.parametrize("action", [
    "", "Part-of: #24", "Closes: #24", "Part-of: #23\nCloses: #23", "Closes: #23\nCloses: #23",
    "Part-of: #23\nPart-of: #23", "Closes: #0", "Closes: #23 trailing", "Closes: #23\nPart-of: bad",
    "<!-- Closes: #23 -->", "```\nPart-of: #23\n```", "> Closes: #23", "Part-of: #23\nFixes #22",
    "Part-of: #23\nCloses: #22 <!-- second -->", "Closes: #23\nPart-of #23",
    "Part-of: #23\nResolves https://github.com/org/project/issues/22",
])
def test_exactly_one_matching_action_before_lookup(gate, action):
    api = Mock()
    with pytest.raises(ValueError, match="Closes|Part-of"):
        gate.check(pull(body=f"Design-PR: #14\nIssue: #23\n{action}"), PRODUCT, REPO, api)
    api.assert_not_called()


@pytest.mark.parametrize("labels,parent,total", [
    ([], PARENT, 0), (["impl", "design"], PARENT, 0), (["design"], PARENT, 0),
    (["impl"], None, 0), ([], None, 0), (["impl"], PARENT.replace(REPO, "other/repo"), 0),
    (["impl"], PARENT, 1),
])
def test_implementation_requires_a_local_impl_leaf(gate, responses, labels, parent, total):
    responses["issues/23"].update(labels=[{"name": name} for name in labels], parent_issue_url=parent,
                                  sub_issues_summary={"total": total})
    with pytest.raises(ValueError, match="impl|子议题"):
        gate.check(pull(), PRODUCT, REPO, responses.__getitem__)


def test_design_is_classified_by_changed_files_not_title(gate, responses):
    files = [DESIGN, {"filename": "GLOSSARY.md"}]
    pr = {**pull("docs: plan", ISSUE), "changed_files": 2}
    with pytest.raises(ValueError, match="design"):
        gate.check(pr, files, REPO, responses.__getitem__)
    responses["issues/23"]["labels"] = [{"name": "design"}, {"name": "documentation"}]
    gate.check(pr, files, REPO, responses.__getitem__)
    with pytest.raises(ValueError, match="impl"):
        gate.check({**pr, "body": BOTH}, [DESIGN, *PRODUCT], REPO, responses.__getitem__)
    responses["issues/23"].update(labels=[], parent_issue_url=None)
    with pytest.raises(ValueError, match="design"):
        gate.check(pr, files, REPO, responses.__getitem__)


def test_only_exempt_work_may_use_a_plain_issue_not_a_parent(gate, responses):
    issue = responses["issues/23"]
    issue.pop("parent_issue_url")
    issue["labels"] = [{"name": "bug"}]
    pr = pull("fix: repair", "Issue: #23\nPart-of: #23\n<!--\nCloses: #23\n-->")
    gate.check(pr, PRODUCT, REPO, responses.__getitem__)
    with pytest.raises(ValueError, match="impl"):
        gate.check({**pr, "body": BOTH}, PRODUCT, REPO, responses.__getitem__)
    issue["sub_issues_summary"] = {"total": 2}
    with pytest.raises(ValueError, match="子议题"):
        gate.check(pr, PRODUCT, REPO, responses.__getitem__)


@pytest.mark.parametrize("body", ["Issue: #23", "Fixes #22\nIssue: #23", "Issue: #23\nCloses: #22", ISSUE])
@pytest.mark.parametrize("second,legacy", [(9, True), (10, True), (11, False)])
def test_only_prs_created_after_the_rule_merge_require_delivery(gate, responses, capsys, body, second, legacy):
    responses["pulls/1320"] = {"merged_at": "2026-12-19T14:00:10Z"}
    responses["issues/23"].update(parent_issue_url=None, labels=[])
    pr = {**pull("docs: plan", body), "created_at": f"2026-12-19T14:00:{second:02}Z",
          "updated_at": "2026-12-20T00:00:00Z"}
    if legacy:
        assert gate.check(pr, [DESIGN], REPO, responses.__getitem__) is None
        assert "::warning::" in capsys.readouterr().out
    else:
        with pytest.raises(ValueError, match="Closes|design"):
            gate.check(pr, [DESIGN], REPO, responses.__getitem__)
        assert "::warning::" not in capsys.readouterr().out


def test_transition_keeps_original_checks_and_does_not_guess_a_cutoff(gate, responses):
    pr = {**pull(body="Issue: #23"), "created_at": "2026-12-19T14:00:09Z"}
    responses["pulls/1320"] = {"merged_at": "2026-12-19T14:00:10Z"}
    with pytest.raises(ValueError, match="Design-PR"):
        gate.check(pr, PRODUCT, REPO, responses.__getitem__)
    pr["body"] = "Design-PR: #14\nIssue: #23"
    responses["pulls/14"]["merged"] = False
    with pytest.raises(ValueError, match="Design-PR"):
        gate.check(pr, PRODUCT, REPO, responses.__getitem__)
    responses["issues/23"]["pull_request"] = {}
    with pytest.raises(ValueError, match="Issue"):
        gate.check(pr, PRODUCT, REPO, responses.__getitem__)
    responses["pulls/1320"]["merged_at"] = None
    with pytest.raises(ValueError, match="Closes"):
        gate.check(pr, PRODUCT, REPO, responses.__getitem__)


def test_new_step_uses_checked_live_metadata_and_read_only_token():
    workflow = yaml.safe_load((ROOT / ".github/workflows/contributing-rules.yml").read_text())
    job = workflow["jobs"]["contributing-rules"]
    steps = job["steps"]
    (design,) = [step for step in steps if "check_design_first.py" in step.get("run", "")]
    architecture = next(step for step in steps if "architecture-section" in step.get("run", ""))
    assert steps.index(architecture) < steps.index(design)
    assert design["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "if" not in design and "continue-on-error" not in design
    assert 'uv run --no-project --python "${PYTHON_VERSION}" python scripts/ci/check_design_first.py' in design["run"]
    for filename in ("arch-pr.json", "arch-files.json"):
        assert f'"${{RUNNER_TEMP}}/{filename}"' in design["run"]


@pytest.mark.parametrize("fail_api", [False, True])
def test_cli_uses_read_only_gh_and_explains_lookup_failure(gate, responses, tmp_path, monkeypatch, capsys, fail_api):
    def gh(args, **kwargs):
        assert args[:2] == ["gh", "api"]
        assert args[-1].startswith(f"repos/{REPO}/")
        key = args[-1].removeprefix(f"repos/{REPO}/")
        assert args[2:-1] == (["--paginate", "--slurp"] if "/files?" in key else [])
        if fail_api:
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, 0, json.dumps(responses[key]))

    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(subprocess, "run", gh)
    pr, files = tmp_path / "pr", tmp_path / "files"
    pr.write_text(json.dumps(pull()))
    files.write_text(json.dumps(PRODUCT))
    result = gate.main([str(pr), str(files)])
    assert result == int(fail_api)
    if fail_api:
        error = capsys.readouterr().err
        assert "Issue" in error and "Design-PR: #" in error and "Issue: #" in error
