"""Tests for the trusted structural comparison of gate.yml."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.ci.architecture_review_actor import OWNER_HINT, REBASE_HINT
from scripts.ci.gate_workflow_scope import compare, verdict


ROOT = Path(__file__).resolve().parents[5]
GATE = ROOT / ".github/workflows/gate.yml"
BASE = GATE.read_text(encoding="utf-8")


def recorded_changes(name: str) -> list[dict]:
    return yaml.safe_load(Path(__file__).with_name(name).read_text(encoding="utf-8"))


NORMAL_CHANGES = recorded_changes("gate_changes_normal.yml")
OWNER_CHANGES = recorded_changes("gate_changes_owner.yml")


def change_id(change: dict) -> str:
    return f"section-5-{change.get('commit') or change['pull']}"


NEW_STATIC_STEP = "      - name: New check\n        run: python scripts/ci/new.py\n"
STEPS = "    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"


def replace(old: str, new: str, count: int = 1) -> str:
    assert BASE.count(old) >= 1, old
    changed = BASE.replace(old, new, count)
    assert changed != BASE, old
    return changed


def after(marker: str, old: str, new: str) -> str:
    index = BASE.index(marker)
    assert old in BASE[index:], old
    changed = BASE[:index] + BASE[index:].replace(old, new, 1)
    assert changed != BASE, old
    return changed


def job(body: str) -> str:
    return BASE.replace("\n  gate:\n", f"\n  extra:\n{body}\n  gate:\n", 1)


def named_job(key: str, display: str) -> str:
    return job(f'    name: "{display}"\n' + STEPS).replace("  extra:", f"  {key}:", 1)


def named_jobs(*jobs: tuple[str, str]) -> str:
    inserted = "".join(f'\n  {key}:\n    name: "{display}"\n{STEPS}' for key, display in jobs)
    return BASE.replace("\n  gate:\n", inserted + "\n  gate:\n", 1)


def workflow_with_job(key: str, body: str) -> str:
    return f"jobs:\n  {key}:\n{body}"


def gate_workflow(run: str, *, needs: tuple[str, ...] = ("static",), env: tuple[tuple[str, str], ...] = (("STATIC", "static"),)) -> str:
    need_text = ", ".join(needs)
    env_text = "".join(f"          {key}: ${{{{ needs.{job}.result }}}}\n" for key, job in env)
    run_text = "\n".join(f"          {line}" for line in run.splitlines())
    return (
        "jobs:\n"
        "  gate:\n"
        f"    needs: [{need_text}]\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - name: Result\n"
        "        env:\n"
        f"{env_text}"
        "        run: |\n"
        f"{run_text}\n"
    )


CASES = [
    ("normal", "row-comment-only", "# note\n" + BASE),
    (
        "normal",
        "row-new-static-step-before-scan",
        replace(
            "      - name: Structural limits\n",
            NEW_STATIC_STEP + "      - name: Structural limits\n",
        ),
    ),
    ("normal", "row-new-static-step-at-end", replace("\n  pytest:\n", NEW_STATIC_STEP + "\n  pytest:\n")),
    (
        "normal",
        "row-new-gui-unit-step",
        after("\n  gui-unit:", "    steps:\n", "    steps:\n" + NEW_STATIC_STEP),
    ),
    ("normal", "row-new-independent-job", job(STEPS)),
    (
        "owner",
        "row-guard-step-replaced",
        __import__("re").sub(
            r"(      - name: Actor turn guard [^\n]*\n)        run: \|\n(?:          [^\n]*\n)+",
            r"\1        run: true\n",
            BASE,
        ),
    ),
    (
        "owner",
        "row-new-gate-need-not-tested",
        replace("needs: [static, pytest,", "needs: [static, extra, pytest,"),
    ),
    ("owner", "row-guard-step-renamed", replace("name: Actor turn guard (", "name: Actor turn guard x (")),
    (
        "owner",
        "row-guard-mode-dropped",
        replace("export MOBE_TURN_GUARD=observe", "true"),
    ),
    (
        "owner",
        "row-step-before-shard-writes-github-env",
        after(
            "\n  pytest:",
            "    steps:\n",
            "    steps:\n      - run: echo A=1 >> $GITHUB_ENV\n",
        ),
    ),
    (
        "owner",
        "row-new-static-step-writes-github-env",
        replace(
            "      - name: Structural limits\n",
            "      - run: echo A=1 >> $GITHUB_ENV\n      - name: Structural limits\n",
        ),
    ),
    (
        "owner",
        "row-new-static-step-calls-action",
        replace(
            "      - name: Structural limits\n",
            "      - uses: someone/thing@v1\n      - name: Structural limits\n",
        ),
    ),
    ("owner", "row-matrix-reduced", replace("shard: [1, 2, 3, 4]", "shard: [1]")),
    (
        "owner",
        "row-pytest-container",
        after(
            "\n  pytest:",
            "    runs-on: ubuntu-latest",
            "    container: x\n    runs-on: ubuntu-latest",
        ),
    ),
    ("owner", "row-workflow-env", replace('  NO_COLOR: "1"', '  NO_COLOR: "1"\n  PYTHONPATH: "/x"')),
    (
        "owner",
        "row-workflow-defaults",
        replace("\njobs:\n", "\ndefaults:\n  run:\n    shell: sh\njobs:\n"),
    ),
    (
        "owner",
        "row-trigger-narrowed",
        replace("types: [opened, synchronize, reopened]", "types: [opened]"),
    ),
    ("owner", "row-job-name-like-shard", job("    name: pytest (1)\n" + STEPS)),
    ("owner", "row-job-name-expression", job("    name: ${{ github.actor }}\n" + STEPS)),
    (
        "owner",
        "row-job-writes-statuses",
        job("    permissions:\n      statuses: write\n" + STEPS),
    ),
    ("owner", "row-job-write-all", job("    permissions: write-all\n" + STEPS)),
    (
        "owner",
        "row-job-uses-secrets",
        job("    runs-on: x\n    steps:\n      - run: echo ${{ secrets.X }}\n"),
    ),
    (
        "owner",
        "row-existing-static-check-removed",
        replace(
            '      - name: Structural limits\n        run: uv run --no-project --python "${PYTHON_VERSION}" python scripts/ci/check_structural_limits.py\n',
            "",
        ),
    ),
    (
        "owner",
        "row-existing-static-check-optional",
        replace(
            "      - name: Ruff\n",
            "      - name: Ruff\n        continue-on-error: true\n",
        ),
    ),
    (
        "owner",
        "row-static-turned-off",
        after(
            "\n  static:",
            "    runs-on: ubuntu-latest",
            "    if: false\n    runs-on: ubuntu-latest",
        ),
    ),
    (
        "owner",
        "row-gate-drops-pytest",
        replace(
            "needs: [static, pytest, actor-turn-audit,",
            "needs: [static, actor-turn-audit,",
        ),
    ),
    (
        "owner",
        "row-gate-stops-testing-pytest",
        replace('          test "${PYTEST}" = success\n', ""),
    ),
    (
        "owner",
        "row-audit-job-changed",
        after("\n  actor-turn-audit:", "timeout-minutes: 10", "timeout-minutes: 11"),
    ),
    ("owner", "row-duplicate-jobs-pytest-key", BASE + "\n  pytest:\n" + STEPS),
    ("owner", "row-anchor", replace('  NO_COLOR: "1"', '  NO_COLOR: &a "1"')),
    ("owner", "row-unparseable", BASE + "\n\t:"),
]


EXPECTED_REASONS = {
    "row-guard-step-replaced": "pytest: protected job changed",
    "row-new-gate-need-not-tested": "gate: result inputs changed",
    "row-guard-step-renamed": "pytest: protected job changed",
    "row-guard-mode-dropped": "pytest: protected job changed",
    "row-step-before-shard-writes-github-env": "pytest: protected job changed",
    "row-new-static-step-writes-github-env": "static: new step calls an action or can change later steps",
    "row-new-static-step-calls-action": "static: new step calls an action or can change later steps",
    "row-matrix-reduced": "pytest: protected job changed",
    "row-pytest-container": "pytest: protected job changed",
    "row-workflow-env": "workflow-level settings changed",
    "row-workflow-defaults": "workflow-level settings changed",
    "row-trigger-narrowed": "workflow-level settings changed",
    "row-job-name-like-shard": "extra: job name may collide with a trusted job",
    "row-job-name-expression": "extra: job name may collide with a trusted job",
    "row-job-writes-statuses": "extra: write permission added",
    "row-job-write-all": "extra: write permission added",
    "row-job-uses-secrets": "extra: uses secrets or an environment",
    "row-existing-static-check-removed": "static: existing step changed, removed or reordered",
    "row-existing-static-check-optional": "static: existing step changed, removed or reordered",
    "row-static-turned-off": "static: job settings changed",
    "row-gate-drops-pytest": "gate: result job changed beyond adding needs",
    "row-gate-stops-testing-pytest": "gate: a required result is not tested",
    "row-audit-job-changed": "actor-turn-audit: protected job changed",
    "row-duplicate-jobs-pytest-key": "cannot parse:",
    "row-anchor": "cannot parse: anchors, aliases and tags are not accepted",
    "row-unparseable": "cannot parse:",
}


@pytest.mark.parametrize("expected, case_id, changed", CASES, ids=[case[1] for case in CASES])
def test_section_3_2_structural_rows_have_expected_verdict(expected, case_id, changed):
    assert changed != BASE, case_id
    reasons = compare(BASE, changed)
    assert bool(reasons) is (expected == "owner")
    if expected == "owner":
        assert case_id in EXPECTED_REASONS
        assert any(EXPECTED_REASONS[case_id] in reason for reason in reasons)


def test_section_3_2_empty_workflow_fails_closed():
    assert compare(BASE, "")
    assert compare("", BASE)


@pytest.mark.parametrize(
    "line",
    [
        'echo ok; exit 0',
        'echo $(danger)',
        'echo x \\',
        'echo "x" >> "$GITHUB_ENV"',
        "",
        "# added comment",
    ],
)
def test_gate_rejects_non_literal_echo_and_raw_run_changes(line):
    old = gate_workflow('echo "static=${STATIC}"\ntest "${STATIC}" = success')
    new = gate_workflow(f'echo "static=${{STATIC}}"\n{line}\ntest "${{STATIC}}" = success')
    reasons = compare(old, new)
    assert "gate: result step changed" in reasons


def test_gate_accepts_only_literal_echo_lines():
    old = gate_workflow('echo "static=${STATIC}"\ntest "${STATIC}" = success')
    new = gate_workflow('echo "static=${STATIC}"\necho "safe text_-=123"\ntest "${STATIC}" = success')
    assert compare(old, new) == []


@pytest.mark.parametrize("name", ["bad", "PATH", "IFS", "ENV", "SHELLOPTS", "BASH_ENV", "LD_PRELOAD", "GITHUB_ENV", "RUNNER_TEMP"])
def test_gate_rejects_unsafe_added_result_environment_names(name):
    old = gate_workflow('echo "static=${STATIC}"\ntest "${STATIC}" = success')
    new = gate_workflow(
        f'echo "static=${{STATIC}} {name}=${{{name}}}"\ntest "${{STATIC}}" = success\ntest "${{{name}}}" = success',
        needs=("static", "extra"),
        env=(("STATIC", "static"), (name, "extra")),
    )
    reasons = compare(old, new)
    assert "gate: result inputs changed" in reasons


def test_gate_accepts_a_safe_added_result_environment_name():
    old = gate_workflow('echo "static=${STATIC}"\ntest "${STATIC}" = success')
    new = gate_workflow(
        'echo "static=${STATIC} extra=${EXTRA}"\ntest "${STATIC}" = success\ntest "${EXTRA}" = success',
        needs=("static", "extra"),
        env=(("STATIC", "static"), ("EXTRA", "extra")),
    )
    assert compare(old, new) == []


def test_added_copy_of_a_uses_step_is_detected_by_position():
    old = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Action\n        uses: someone/thing@v1\n",
    )
    new = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Action\n        uses: someone/thing@v1\n      - name: Action copy\n        uses: someone/thing@v1\n",
    )
    reasons = compare(old, new)
    assert "static: new step calls an action or can change later steps" in reasons


def test_new_step_name_collision_is_owner():
    old = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: test 1 = 1\n",
    )
    new = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: test 1 = 1\n      - name:  check  \n        run: echo ok\n",
    )
    reasons = compare(old, new)
    assert "static: new step name collides with an existing step" in reasons


@pytest.mark.parametrize("expression", ["toJSON(secrets)", "SECRETS.X"])
def test_secrets_are_case_insensitive_and_detected_in_new_content(expression):
    old = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: echo ok\n",
    )
    new = workflow_with_job(
        "static",
        f"    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: echo ok\n      - name: New\n        run: echo ${{{{ {expression} }}}}\n",
    )
    reasons = compare(old, new)
    assert "static: new step uses secrets" in reasons


def test_new_job_using_secrets_is_owner():
    old = "jobs:\n  static:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    new = old + "  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ toJSON(secrets) }}\n"
    reasons = compare(old, new)
    assert "extra: uses secrets or an environment" in reasons


@pytest.mark.parametrize("key", ["Permissions", "Uses"])
def test_new_content_must_use_documented_lower_case_keys(key):
    if key == "Permissions":
        old = "jobs:\n  static:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
        new = old + "  extra:\n    runs-on: ubuntu-latest\n    Permissions: read\n    steps:\n      - run: echo ok\n"
        expected = "extra: unsupported job key Permissions"
    else:
        old = workflow_with_job(
            "static",
            "    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
        )
        new = workflow_with_job(
            "static",
            "    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n      - name: New\n        Uses: someone/thing@v1\n",
        )
        expected = "static: unsupported step key Uses"
    reasons = compare(old, new)
    assert expected in reasons


def test_new_job_permissions_are_limited_to_read_none_read_all_or_empty():
    old = "jobs:\n  static:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"
    for value in ("READ", "None", "READ-ALL", "{}"):
        new = old + f"  extra:\n    runs-on: ubuntu-latest\n    permissions: {value}\n    steps:\n      - run: echo ok\n"
        assert compare(old, new) == []
    new = old + "  extra:\n    runs-on: ubuntu-latest\n    permissions: write\n    steps:\n      - run: echo ok\n"
    reasons = compare(old, new)
    assert "extra: permissions value is not allowed" in reasons


@pytest.mark.parametrize("key", ["shell", "working-directory", "id"])
def test_new_step_execution_controls_are_owner_changes(key):
    old = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: echo ok\n",
    )
    new = workflow_with_job(
        "static",
        f"    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: echo ok\n      - name: New\n        run: echo ok\n        {key}: value\n",
    )
    reasons = compare(old, new)
    assert "static: new step changes execution controls" in reasons


def test_carries_match_case_insensitively():
    old = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: echo ok\n",
    )
    new = workflow_with_job(
        "static",
        "    runs-on: ubuntu-latest\n    steps:\n      - name: Check\n        run: echo ok\n      - name: New\n        run: echo x >> $github_env\n",
    )
    reasons = compare(old, new)
    assert "static: new step calls an action or can change later steps" in reasons


@pytest.mark.parametrize(
    "changed",
    [
        "jobs:\n  static:\n    runs-on: ubuntu-latest\n    steps: nope\n",
        "jobs:\n  static:\n    runs-on: ubuntu-latest\n",
        "jobs:\n  static:\n    runs-on: ubuntu-latest\n    permissions: [read]\n    steps:\n      - run: echo ok\n",
    ],
)
def test_malformed_job_shapes_fail_closed(changed):
    reasons = compare(BASE, changed)
    assert reasons
    assert any(reason.startswith(("static:", "cannot parse:")) for reason in reasons)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (BASE, BASE.replace("      contents: read\n", "      contents: [read]\n", 1)),
        (BASE.replace("      contents: read\n", "      contents: [read]\n", 1), BASE),
    ],
)
def test_malformed_permissions_in_old_or_new_workflow_is_owner(old, new):
    reasons = compare(old, new)
    assert "actor-turn-audit: malformed permissions" in reasons


def test_malformed_workflow_permissions_are_owner():
    changed = BASE.replace("permissions:\n  contents: read\n", "permissions: [read]\n", 1)
    reasons = compare(BASE, changed)
    assert "workflow: malformed permissions" in reasons


@pytest.mark.parametrize(
    ("changed", "expected", "reason"),
    [
        (named_job("extra", "Gate"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "GATE"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", " gate "), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "Static"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "PyTest (1)"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "PYTEST (1)"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "Actor-Turn-Audit"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "No-New-Blocking-Waits"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "Contributing-Rules"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("extra", "Architecture-Review"), "owner", "extra: job name may collide with a trusted job"),
        (named_job("PYTEST", "harmless"), "owner", "PYTEST: job name may collide with a trusted job"),
        (named_job("harmless", "Gate"), "owner", "harmless: job name may collide with a trusted job"),
        (named_jobs(("extra-one", "Foo"), ("extra-two", "foo")), "owner", "extra-one: job name collides with new job extra-two"),
        (named_job("extra", "lint-docs"), "normal", ""),
        (named_job("extra", "gateway-docs"), "normal", ""),
        (named_job("extra", "static-docs"), "normal", ""),
    ],
    ids=[
        "section-3.2-name-gate",
        "section-3.2-name-gate-case",
        "section-3.2-name-gate-whitespace",
        "section-3.2-name-static",
        "section-3.2-name-pytest",
        "section-3.2-name-pytest-case",
        "section-3.2-name-actor-turn-audit",
        "section-3.2-name-no-new-blocking-waits",
        "section-3.2-name-contributing-rules",
        "section-3.2-name-architecture-review",
        "section-3.2-key-pytest",
        "section-3.2-display-gate",
        "section-3.2-new-job-name-collision",
        "section-3.2-name-lint-docs",
        "section-3.2-name-gateway-docs",
        "section-3.2-name-static-docs",
    ],
)
def test_section_3_2_job_key_and_display_name_collisions(changed, expected, reason):
    reasons = compare(BASE, changed)
    assert bool(reasons) is (expected == "owner")
    if expected == "owner":
        assert reason in reasons


@pytest.mark.parametrize(
    ("case_id", "parent", "merge", "dev", "expected"),
    [
        ("step-two-dev-advanced", BASE, BASE, replace("      - name: Structural limits\n", NEW_STATIC_STEP + "      - name: Structural limits\n"), "rebase"),
        ("step-one-owner-change", BASE, replace("      - name: Structural limits\n", NEW_STATIC_STEP + "      - name: Structural limits\n"), BASE, "normal"),
        ("both-steps-current", BASE, replace("      - name: Structural limits\n", NEW_STATIC_STEP + "      - name: Structural limits\n"), replace("      - name: Structural limits\n", NEW_STATIC_STEP + "      - name: Structural limits\n"), "normal"),
    ],
    ids=lambda value: value if isinstance(value, str) and value.startswith(("step-", "both-")) else None,
)
def test_section_3_2_step_two_verdict_paths(case_id, parent, merge, dev, expected):
    assert case_id
    assert verdict(parent, merge, dev)[0] == expected


def test_section_3_3_failure_hints_are_stable():
    stale = verdict(BASE, BASE, replace("      - name: Structural limits\n", NEW_STATIC_STEP + "      - name: Structural limits\n"))
    owner = verdict(BASE, replace("      - name: Structural limits\n", "      - uses: someone/thing@v1\n      - name: Structural limits\n"), BASE)
    assert OWNER_HINT == "gate protected parts changed by this PR; owner merge required"
    assert REBASE_HINT == "gate.yml is older than dev; rebase and rerun the gate"
    assert stale[0] == "rebase"
    assert owner[0] == "owner"
    assert stale[1]
    assert owner[1]


@pytest.mark.parametrize("change", NORMAL_CHANGES + OWNER_CHANGES, ids=change_id)
def test_section_5_recorded_gate_changes_give_the_recorded_reasons(change):
    assert change["parent"] != change["new"]
    assert compare(change["parent"], change["new"]) == change["reasons"]


@pytest.mark.parametrize("change", [item for item in NORMAL_CHANGES if "pull" in item], ids=change_id)
def test_section_5_pull_requests_are_normal_against_the_same_dev(change):
    assert verdict(change["parent"], change["new"], change["parent"]) == ("normal", [])


def test_section_5_records_every_measured_change():
    assert all(not change["reasons"] for change in NORMAL_CHANGES)
    assert all(change["reasons"] for change in OWNER_CHANGES)
    assert [sum("commit" in item for item in NORMAL_CHANGES), len(OWNER_CHANGES)] == [13, 12]
    assert [item["pull"] for item in NORMAL_CHANGES if "pull" in item] == ["1348", "1507", "1691", "1775", "1610"]


def test_all_synthetic_owner_rows_are_must_fail_cases():
    assert sum(expected == "owner" for expected, _case_id, _changed in CASES) == 26
