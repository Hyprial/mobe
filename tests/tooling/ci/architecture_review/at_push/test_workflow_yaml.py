import json

import pytest
import yaml

from scripts.ci import architecture_review_workflows as workflows
from scripts.ci import gate_workflow_scope as gate_scope
from tests.tooling.ci.architecture_review.at_push.test_workflow_names import GOOD, WORKFLOW, check, review


WORKFLOWS = sorted(path for path in (review.ROOT / '.github/workflows').iterdir() if path.suffix in {'.yml', '.yaml'})


@pytest.mark.parametrize('path', WORKFLOWS, ids=lambda path: path.name)
def test_existing_workflow_can_be_edited_without_policy_findings(path):
    relative = path.relative_to(review.ROOT).as_posix()
    text = path.read_text(encoding='utf-8')
    assert workflows.problems(relative, relative, text, text) == []
    assert workflows.problems(relative, relative, text, text + '\n# ordinary workflow edit\n') == []


@pytest.mark.parametrize(('prefix', 'job', 'reason'), [
    ('env: {DISPLAY: &label gate}\n', 'name: *label', 'required check name gate'),
    ('env: {LEVEL: &grant write-all}\npermissions: *grant\n', '', 'new workflow status or check write permission'),
    ('env: {LEVEL: &grant write-all}\n', 'permissions: *grant', 'adds a status or check write permission'),
    ('env: &grant {statuses: write}\npermissions: *grant\n', '', 'new workflow status or check write permission'),
    ('env: &grant {statuses: write}\n', 'permissions: *grant', 'adds a status or check write permission'),
    ('env: {LEVEL: &level write}\n', 'permissions: {statuses: *level}', 'adds a status or check write permission'),
])
def test_aliases_resolve_to_policy_values(monkeypatch, tmp_path, prefix, job, reason):
    text = prefix + GOOD
    if job:
        text = text.replace('    runs-on:', f'    {job}\n    runs-on:')
    assert any(reason in finding for finding in check(monkeypatch, tmp_path, text))


def test_aliased_job_cannot_inherit_the_required_name_of_an_existing_job():
    old = GOOD.replace('lint:', 'lint: &ordinary\n    name: gate')
    findings = workflows.problems(WORKFLOW, WORKFLOW, old, old + '  another: *ordinary\n')
    assert any("job 'another' uses required check name gate" in finding for finding in findings)


def test_expression_name_sees_changes_through_an_aliased_strategy():
    old = ('jobs:\n  seed:\n    strategy: &platforms {matrix: {label: [normal]}}\n'
           '  matrix_job:\n    name: ${{ matrix.label }}\n    strategy: *platforms\n')
    new = old.replace('[normal]', '[gate]')
    assert any("job 'matrix_job' has a new or changed display-name expression" in finding
               for finding in workflows.problems(WORKFLOW, WORKFLOW, old, new))


@pytest.mark.parametrize(('source', 'reason'), [
    ('env: &setting {X: one}\njobs: {lint: {<<: *setting}}\n', 'merge key'),
    ('jobs: {lint: {name: !!str normal}}\n', 'explicit tag'),
    (GOOD + '  lint: {}\n', 'duplicate key'),
    (GOOD + '---\n' + GOOD, 'multiple YAML documents'),
    ('jobs: {lint: {strategy: &cycle [*cycle]}}\n', 'recursive alias'),
    (GOOD + '  extra: *missing\n', 'undefined alias'),
    ('env: {A: &twice one, B: &twice two}\n' + GOOD, 'duplicate anchor'),
])
def test_unsafe_yaml_reports_why_and_how_to_proceed(source, reason):
    [finding] = workflows.problems(WORKFLOW, WORKFLOW, None, source)
    assert reason in finding
    assert 'write it plainly' in finding and 'ask the owner to merge' in finding


def test_alias_expansion_has_a_document_node_budget(monkeypatch):
    monkeypatch.setattr(workflows, 'MAX_NODES', 160)
    definitions = ['  a0: &a0 [leaf]']
    definitions.extend(f'  a{i}: &a{i} [*a{i - 1}, *a{i - 1}]' for i in range(1, 8))
    source = 'jobs: {lint: {}}\nunused:\n' + '\n'.join(definitions) + '\n'
    [finding] = workflows.problems(WORKFLOW, WORKFLOW, None, source)
    assert 'too large' in finding and '160' in finding


@pytest.mark.parametrize(('limit', 'maximum', 'source', 'reason'), [
    ('MAX_TOKENS', 10, GOOD, '10 tokens'),
    ('MAX_TEXT', 20, GOOD, '20 characters'),
    ('MAX_TEXT', 80, 'jobs: {lint: {}}\nx: &a twenty-charactersxxx\nr: [*a, *a, *a, *a]\n', '80 expanded characters'),
])
def test_reader_reports_size_limits(monkeypatch, limit, maximum, source, reason):
    monkeypatch.setattr(workflows, limit, maximum)
    [finding] = workflows.problems(WORKFLOW, WORKFLOW, None, source)
    assert 'too large' in finding and reason in finding
    assert 'write it plainly' in finding and 'ask the owner to merge' in finding


def test_scanning_stops_at_the_depth_limit_before_composing(monkeypatch):
    scan = yaml.scan
    visited = []

    def count(*args, **kwargs):
        for token in scan(*args, **kwargs):
            visited.append(token)
            if len(visited) > 112:
                pytest.fail('scanner exceeded the permitted token work')
            yield token

    monkeypatch.setattr(yaml, 'scan', count)
    monkeypatch.setattr(yaml, 'compose', lambda *_args, **_kwargs: pytest.fail('compose was reached'))
    [finding] = workflows.problems(WORKFLOW, WORKFLOW, None, 'jobs: {lint: {strategy: ' + '[' * 200 + ']' * 200 + '}}')
    assert 'too deep' in finding and '100' in finding
    assert 100 < len(visited) <= 112


@pytest.mark.parametrize('name', ['普通构建', 'Ga\\u200bte', 'Build\\u2060Job', 'Build\\u00adJob'])
def test_display_name_reports_unicode_format_characters(name):
    source = f'jobs: {{lint: {{name: "{name}"}}}}'
    findings = workflows.problems(WORKFLOW, WORKFLOW, None, source)
    if name == '普通构建':
        assert not findings
    else:
        assert any('Unicode format character' in finding for finding in findings)


@pytest.mark.parametrize('key', ['permissions ', 'permissions\\t', 'permissions\\u200b', 'Permissions', 'permissions\\u00a0'])
def test_a_lookalike_policy_key_is_refused_at_both_levels(key):
    grant = f'"{key}": {{statuses: write}}'
    for source in (f'{grant}\n{GOOD}', GOOD.replace('    runs-on:', f'    {grant}\n    runs-on:')):
        [finding] = workflows.problems(WORKFLOW, WORKFLOW, None, source)
        assert 'noncanonical workflow key' in finding


@pytest.mark.parametrize('grant', ['"statuses ": write', '"statuses\\u200b": write', 'checks: "write "'])
def test_a_lookalike_write_permission_counts_as_a_grant(grant):
    [finding] = workflows.problems(WORKFLOW, WORKFLOW, None, f'permissions: {{{grant}}}\n{GOOD}')
    assert 'new workflow status or check write permission' in finding


def test_gate_reader_still_refuses_anchors():
    with pytest.raises(ValueError, match='anchors, aliases and tags'):
        gate_scope.load('jobs: {lint: &job {}, other: *job}')


def test_every_ruleset_required_context_is_reserved():
    contexts = {check['context'] for path in (review.ROOT / '.github/rulesets').glob('*.json')
                for rule in json.loads(path.read_text(encoding='utf-8'))['rules']
                if rule['type'] == 'required_status_checks' for check in rule['parameters']['required_status_checks']}
    assert contexts
    assert contexts <= workflows.REQUIRED_NAMES
