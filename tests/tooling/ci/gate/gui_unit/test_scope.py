"""The gui-unit job selects its heavy steps and proves that the last one ran.

The counter-examples are the point. A pull request that changed only
documentation must not spend ten minutes on the GUI suite, and a run that was
selected must not go green because its steps were skipped. Only a verified
pull request diff without a gui-unit input reports GUI_UNIT_NOT_SELECTED,
which means "did not run" and is not a test PASS.

The diff tests build real two-parent merges in a temporary repository, because
the reader checks the shape of the checked-out commit and a mock cannot prove
that git reports what the tests claim.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[5]
GATE = ROOT / ".github/workflows/gate.yml"
Merge = Callable[..., tuple[Path, dict[str, object]]]


def load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SCOPE = load("gui_unit_scope", "scripts/ci/gui_unit_scope.py")


def job() -> dict:
    document = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    entry = document["jobs"]["gui-unit"]
    assert "if" not in entry and "needs" not in entry
    return entry


@pytest.fixture
def merge(tmp_path) -> Merge:
    """Build a two-parent pull request merge that changes the given paths.

    Every call gets its own repository, so one test can build several merges.
    ``change`` creates or rewrites a path, ``remove`` deletes a tracked one and
    ``mutate`` hands the topic branch to the caller before it is committed, for
    a change that is not a plain write such as a rename.
    """

    counter = itertools.count()

    def build(
        *paths: str,
        action: str = "change",
        seed: tuple[str, ...] = ("seed",),
        mutate: Callable[[Callable[..., str], Path], None] | None = None,
    ) -> tuple[Path, dict[str, object]]:
        repo = tmp_path / f"repo{next(counter)}"
        repo.mkdir()

        def git(*args: str) -> str:
            identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")
            return subprocess.run(
                ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()

        git("init", "-q", "-b", "dev")
        for path in seed:
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("seed", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "seed")
        git("switch", "-qc", "topic")
        if mutate is not None:
            mutate(git, repo)
        for path in paths:
            target = repo / path
            if action == "remove":
                assert target.is_file(), path
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("changed", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "topic", "--allow-empty")
        head = git("rev-parse", "HEAD")
        git("switch", "-q", "dev")
        git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        return repo, {"pull_request": {"base": {"ref": "dev"}, "head": {"sha": head}}}

    return build


def select(merge: Merge, *paths: str, **options) -> tuple[bool, str]:
    """Decide for a merge that changed ``paths``."""

    repo, event = merge(*paths, **options)
    return SCOPE.select(repo, event, "pull_request")


@pytest.mark.parametrize(
    "paths",
    [
        ("docs/design/a.md", "docs/reference/b.md"),
        ("tests/tooling/ci/gate/test_x.py", "tests/kernel/actors/y.py", "tests/fixtures/other/seed.sql"),
        ("sidecar/x/main.go",),
        ("clients/native/src-tauri/src/main.rs", "clients/native/package.json"),
        ("CONTRIBUTING.md", "GLOSSARY.md", "README.md"),
        ("scripts/build/build-wheel.sh", "scripts/verify/check_x.py", "scripts/rename/README.md"),
    ],
    ids=["docs", "tests", "sidecar", "other-native-shell", "root-docs", "other-scripts"],
)
def test_unrelated_paths_do_not_select_the_run(merge, paths):
    selected, reason = select(merge, *paths)
    assert not selected and f"none of {len(paths)} changed path(s) is a gui-unit input" in reason


@pytest.mark.parametrize(
    "path",
    [
        "gui/src/main.tsx",
        "gui/package-lock.json",
        "contract/daemon-request/openapi.json",
        "src/mobe/gui/backend/source.py",
        "src/mobe/core/edge/api/request_catalog/mobile/admission.py",
        "crates/mobe-core/src/lib.rs",
        "scripts/build/build_native_engine.sh",
        "scripts/build/native-engine.epoch",
        "pyproject.toml",
        "uv.lock",
        "scripts/ci/gui-webview-floor.json",
        "scripts/git_environment.py",
        "tests/fixtures/user_cell/uc01/owner-agent.sql",
        "clients/native/src-tauri/ui/index.html",
        "clients/native/src-tauri/src/external-links.js",
        ".github/workflows/gate.yml",
    ],
)
def test_a_gui_unit_input_selects_the_run(merge, path):
    selected, reason = select(merge, path)
    assert selected and path in reason


def test_any_file_under_tests_support_selects_the_run(merge):
    """tests/support is a prefix: the popover test runs modules from it, and
    a file added there later must not need a change to the trigger list."""

    for path in ("tests/support/gui_home/prepare.py", "tests/support/tailnet_daemon.py", "tests/support/added_later.py"):
        selected, reason = select(merge, path)
        assert selected and path in reason, path


def test_a_similar_name_is_not_an_input(merge):
    """A prefix ends at a slash: gui/, not gui-other; tests/support, not tests."""

    paths = (
        "gui-other/src/main.tsx",
        "crates-old/lib.rs",
        "src/mobed/x.py",
        "scripts/ci-old/check.mjs",
        "contract-x/openapi.json",
        "tests/supported/x.py",
        "tests/gui_home/x.py",
    )
    assert not select(merge, *paths)[0]


def test_documentation_mixed_with_a_gui_change_selects_the_run(merge):
    selected, reason = select(merge, "docs/design/a.md", "gui/src/main.tsx")
    assert selected and "gui/src/main.tsx" in reason


def test_the_reason_names_the_changed_inputs_and_not_the_rest(merge):
    selected, reason = select(merge, "docs/a.md", "gui/src/b.tsx", "uv.lock")
    assert selected
    assert "2 of 3 changed path(s) are gui-unit inputs" in reason
    for path in ("gui/src/b.tsx", "uv.lock"):
        assert path in reason
    assert "docs/a.md" not in reason


def test_the_reason_lists_at_most_twenty_inputs_and_counts_the_rest(merge):
    """A wide change must not flood the log, but the count must stay honest."""

    paths = [f"gui/src/file{index:02d}.tsx" for index in range(25)]
    selected, reason = select(merge, *paths)
    assert selected
    assert "25 of 25 changed path(s) are gui-unit inputs" in reason and " and 5 more" in reason
    assert "gui/src/file19.tsx" in reason and "gui/src/file20.tsx" not in reason
    assert reason.split(": ", 1)[1].split(" and 5 more")[0].split(", ") == sorted(paths)[:SCOPE.MAX_LISTED_INPUTS]


def test_pushes_and_unknown_events_select_the_run(merge):
    repo, event = merge("docs/a.md")
    for name in ("push", "workflow_dispatch", "schedule", ""):
        selected, reason = SCOPE.select(repo, event, name)
        assert selected and f"event {name or 'unknown'} always runs" == reason


def test_a_missing_or_unreadable_event_selects_the_run(merge):
    """No event, a string, a list and a number each say why they cannot be read."""

    repo, _ = merge("docs/a.md")
    for event in (None, "not an object", [], 7):
        selected, reason = SCOPE.select(repo, event, "pull_request")
        assert selected and "pull request comparison unavailable: ValueError" == reason, event


def test_an_unverifiable_comparison_selects_the_run(merge):
    """Any doubt selects: a head that is not the checked-out merge, a malformed
    or missing ref, and a checkout that is not a repository at all."""

    def event_of(mutate: Callable[[dict], None]) -> tuple[Path, dict]:
        repo, event = merge("docs/a.md")
        mutate(event["pull_request"])
        return repo, event

    def set_head(sha: object) -> Callable[[dict], None]:
        return lambda pull: pull["head"].__setitem__("sha", sha)

    cases = [
        event_of(set_head("a" * 40)),
        event_of(set_head("0" * 40)),
        event_of(set_head("abc")),
        event_of(set_head(None)),
        event_of(set_head("A" * 40)),
        event_of(lambda pull: pull.pop("head")),
        event_of(lambda pull: pull.pop("base")),
        event_of(lambda pull: pull["base"].__setitem__("ref", "")),
        event_of(lambda pull: pull["base"].__setitem__("ref", None)),
    ]
    for repo, event in cases:
        selected, reason = SCOPE.select(repo, event, "pull_request")
        assert selected and "pull request comparison unavailable: ValueError" == reason, event
    assert SCOPE.select(cases[0][0].parent / "nowhere", cases[0][1], "pull_request")[0]


def test_a_single_parent_commit_is_not_a_pull_request_merge(merge):
    """A push-style checkout has one parent; the reader must refuse it."""

    repo, event = merge("docs/a.md")
    subprocess.run(["git", "switch", "-q", "--detach", event["pull_request"]["head"]["sha"]], cwd=repo, check=True)
    assert SCOPE.select(repo, event, "pull_request")[0]


def test_an_unchanged_pull_request_still_selects_the_run(merge):
    """An empty change list is refused by the reader, and the suite runs."""

    assert select(merge)[0]


def test_a_failing_diff_command_selects_the_run(merge, monkeypatch):
    """git itself failing is not a reason to skip the suite."""

    repo, event = merge("docs/a.md")
    assert not SCOPE.select(repo, event, "pull_request")[0]

    def failing(error: BaseException):
        def _git(*_args, **_kwargs):
            raise error

        return _git

    for error, kind in ((OSError("no git"), "OSError"), (subprocess.TimeoutExpired("git", 60), "TimeoutExpired")):
        monkeypatch.setattr(SCOPE.docs_only, "_git", failing(error))
        selected, reason = SCOPE.select(repo, event, "pull_request")
        assert selected and f"pull request comparison unavailable: {kind}" == reason
    monkeypatch.setattr(SCOPE.docs_only, "_git", failing(RuntimeError("not a listed error")))
    with pytest.raises(RuntimeError, match="not a listed error"):
        SCOPE.select(repo, event, "pull_request")


def test_a_malformed_diff_selects_the_run(merge, monkeypatch):
    """The reader validates the diff it gets; a broken one is never "nothing changed"."""

    repo, event = merge("docs/a.md")
    replies = ("", "M\0docs/a.md", "M\0docs/a.md\0D\0", "M\0/absolute/path", "M\0docs/../escape", "M\0", "M\0docs/a.md\n")
    for reply in replies:
        monkeypatch.setattr(SCOPE.docs_only, "_git", lambda *_args, reply=reply, **_kwargs: reply)
        assert SCOPE.select(repo, event, "pull_request")[0], reply


def test_a_deleted_gui_file_selects_the_run(merge):
    """A deleted input still changes what the job reads, so it still selects."""

    selected, reason = select(merge, "gui/src/old.tsx", seed=("gui/src/old.tsx", "gui/src/kept.tsx"), action="remove")
    assert selected and "gui/src/old.tsx" in reason


def test_a_renamed_gui_file_selects_the_run_by_both_paths(merge):
    """The reader asks git for no rename detection, so both ends of a rename
    are changed paths. A rename into gui/ is an input even when its old name is
    not one, and one out of gui/ is still an input."""

    def renamed(old: str, new: str) -> tuple[bool, str]:
        def move(git: Callable[..., str], repo: Path) -> None:
            (repo / new).parent.mkdir(parents=True, exist_ok=True)
            git("mv", old, new)

        return select(merge, seed=(old,), mutate=move)

    selected, reason = renamed("gui/src/old.tsx", "gui/src/new.tsx")
    assert selected and "gui/src/old.tsx" in reason and "gui/src/new.tsx" in reason
    selected, reason = renamed("docs/old.md", "gui/src/fresh.tsx")
    assert selected and "gui/src/fresh.tsx" in reason
    selected, reason = renamed("gui/src/old.tsx", "docs/moved.md")
    assert selected and "gui/src/old.tsx" in reason
    assert not renamed("docs/old.md", "docs/new.md")[0]


def test_every_declared_input_exists():
    """A path that was moved or deleted would stop triggering without a word."""

    assert [path for path in SCOPE.INPUT_FILES if not (ROOT / path).is_file()] == []
    assert [path for path in SCOPE.INPUT_PREFIXES if not (ROOT / path).is_dir()] == []


def test_the_scope_command_writes_the_step_output(tmp_path):
    output = tmp_path / "output"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci/gui_unit_scope.py"), "scope"],
        env={"GITHUB_EVENT_NAME": "push", "GITHUB_OUTPUT": str(output)},
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding="utf-8") == "selected=true\n"
    assert result.stdout == "gui-unit selected=true: event push always runs\n"


def test_the_scope_command_reads_an_unreadable_event_as_a_run(tmp_path, capsys, monkeypatch):
    (tmp_path / "event.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    assert SCOPE.scope() == 0
    assert capsys.readouterr().out == "gui-unit selected=true: pull request comparison unavailable: ValueError\n"


def test_the_scope_command_reads_a_verified_diff_and_writes_the_output(tmp_path, merge, monkeypatch, capsys):
    """End to end on a real checkout: the event file, the environment and the
    output file, for the two decisions."""

    repo, event = merge("docs/a.md")
    (tmp_path / "event.json").write_text(json.dumps(event), encoding="utf-8")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(SCOPE, "ROOT", repo)
    assert SCOPE.scope() == 0
    assert capsys.readouterr().out == "gui-unit selected=false: none of 1 changed path(s) is a gui-unit input\n"
    assert output.read_text(encoding="utf-8") == "selected=false\n"

    repo, event = merge("docs/a.md", "gui/src/main.tsx")
    (tmp_path / "event.json").write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(SCOPE, "ROOT", repo)
    assert SCOPE.scope() == 0
    assert capsys.readouterr().out == (
        "gui-unit selected=true: 1 of 2 changed path(s) are gui-unit inputs: gui/src/main.tsx\n"
    )
    assert output.read_text(encoding="utf-8") == "selected=false\nselected=true\n"


@pytest.mark.parametrize(
    "selected, passed, code",
    [
        ("false", "", 0),
        ("true", "true", 0),
        ("false", "true", 1),
        ("true", "", 1),
        ("true", "false", 1),
        ("", "", 1),
        ("", "true", 1),
        ("True", "true", 1),
        (" true", "true", 1),
    ],
)
def test_verify_accepts_only_two_pairs_of_decision_and_outcome(capsys, selected, passed, code):
    """Not selected and nothing ran, or selected and the last step reached its
    end. Every other pair means a step condition and the decision disagree, or
    the decision is unreadable; both fail."""

    assert SCOPE.verify(selected, passed) == code
    output = capsys.readouterr().out
    if code == 0:
        assert output == (
            f"{SCOPE.PASSED}\n" if selected == "true" else f"{SCOPE.NOT_SELECTED}: the GUI unit suite did not run; this is not a test PASS\n"
        )
    else:
        assert output.startswith("::error::") and SCOPE.PASSED not in output and SCOPE.NOT_SELECTED not in output


def test_the_verify_command_reads_both_arguments(tmp_path):
    """As the workflow calls it: two values from two step outputs."""

    command = [sys.executable, str(ROOT / "scripts/ci/gui_unit_scope.py"), "verify"]
    done = subprocess.run([*command, "--selected", "true", "--passed", "true"], check=False, capture_output=True, text=True)
    assert done.returncode == 0 and f"{SCOPE.PASSED}\n" in done.stdout, done.stdout + done.stderr
    done = subprocess.run([*command, "--selected", "true", "--passed", ""], check=False, capture_output=True, text=True)
    assert done.returncode == 1 and SCOPE.PASSED not in done.stdout, done.stdout + done.stderr
    done = subprocess.run([*command, "--selected", "false", "--passed", "true"], check=False, capture_output=True, text=True)
    assert done.returncode == 1 and "::error::" in done.stdout, done.stdout + done.stderr


def steps() -> list[dict]:
    return job()["steps"]


def test_the_job_decides_after_setup_uv_and_proves_last():
    """The decision runs a Python script, so setup-uv precedes it. The proof
    has no condition: one that read a missing output would be false, and a job
    whose every step was skipped would be green."""

    entries = steps()
    decision, proof = entries[2], entries[-1]
    assert decision["id"] == "scope" and decision["run"] == 'uv run --no-project --python "${PYTHON_VERSION}" python scripts/ci/gui_unit_scope.py scope'
    assert "id" not in proof
    assert proof["env"] == {
        "SELECTED": "${{ steps.scope.outputs.selected }}",
        "PASSED": "${{ steps.ran.outputs.passed }}",
    }
    assert proof["run"].splitlines() == [
        'uv run --no-project --python "${PYTHON_VERSION}" python scripts/ci/gui_unit_scope.py verify \\',
        '  --selected "${SELECTED}" \\',
        '  --passed "${PASSED}"',
    ]


def test_the_workflow_header_records_the_scope():
    """gate.yml's decisions live in its header comment; this change is one."""

    header = GATE.read_text(encoding="utf-8").split("\nname: gate\n")[0]
    for fragment in ("scripts/ci/gui_unit_scope.py", SCOPE.NOT_SELECTED, "is not a test PASS"):
        assert fragment in header, fragment
