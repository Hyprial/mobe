import base64
from pathlib import Path

import pytest

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_workflows as workflows

WORKFLOW = '.github/workflows/extra.yaml'
OLD = '.github/workflows/old.yml'
GOOD = 'jobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps: [{run: true}]\n'


def check(monkeypatch, tmp_path, source, *, old=None, status='added', filename=WORKFLOW, previous=None):
    if old is not None:
        path = tmp_path / (previous or filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(old)
    blob = source.encode()
    sha = review.blob_id(blob)

    def api(path, **_):
        assert path == f'git/blobs/{sha}'
        return {'sha': sha, 'encoding': 'base64', 'content': base64.b64encode(blob).decode()}

    monkeypatch.setattr(review, 'ROOT', tmp_path)
    monkeypatch.setattr(review, 'api', api)
    return review.workflow_findings([{'filename': filename, 'previous_filename': previous, 'status': status, 'sha': sha}])


@pytest.mark.parametrize('source', [
    GOOD.replace('lint:', 'Gate:'),
    GOOD.replace('    runs-on:', '    name: "  ＧＡＴＥ  "\n    runs-on:'),
    GOOD.replace('    runs-on:', '    name: " NO-NEW-BLOCKING-WAITS "\n    runs-on:'),
    GOOD.replace('    runs-on:', '    name: " contributing-rules "\n    runs-on:'),
    GOOD.replace('    runs-on:', '    name: ${{ matrix.label }}\n    strategy: {matrix: {label: [ordinary]}}\n    runs-on:'),
    'on: workflow_call\njobs:\n  gate:\n    uses: ./.github/workflows/other.yml\n',
    'permissions: write-all\n' + GOOD,
    'permissions: {checks: write}\n' + GOOD,
    GOOD.replace('    runs-on:', '    permissions: {statuses: write}\n    runs-on:'),
    GOOD + '  lint: {}\n',
    GOOD + '  other: *job\n',
    'jobs: [unclosed',
])
def test_added_workflow_with_reserved_or_unverifiable_metadata_fails(monkeypatch, tmp_path, source):
    errors = check(monkeypatch, tmp_path, source)
    assert errors and all(WORKFLOW in message for message in errors)


@pytest.mark.parametrize('status', ['modified', 'renamed'])
def test_modified_or_renamed_workflow_is_compared_to_dev(monkeypatch, tmp_path, status):
    source = GOOD.replace('    runs-on:', '    name: gate\n    runs-on:')
    assert check(monkeypatch, tmp_path, source, old=GOOD, status=status,
                 previous=OLD if status == 'renamed' else None)


@pytest.mark.parametrize('old', [
    GOOD.replace('    runs-on:', "    name: ${{ matrix.label }}\n    runs-on:"),
    GOOD.replace('    runs-on:', "    name: gate\n    runs-on:"),
    'permissions: {statuses: write}\n' + GOOD,
])
def test_existing_violation_stays_out_of_the_result_when_unchanged(monkeypatch, tmp_path, old):
    assert check(monkeypatch, tmp_path, old.replace('run: true', 'run: false'), old=old, status='modified') == []


def test_new_display_name_is_checked_when_the_job_id_already_collided(monkeypatch, tmp_path):
    old = GOOD.replace('lint:', 'gate:')
    source = old.replace('    runs-on:', '    name: Gate\n    runs-on:')
    errors = check(monkeypatch, tmp_path, source, old=old, status='modified')
    assert len(errors) == 1 and 'display name' in errors[0]


def test_contributing_rules_keeps_only_its_own_name(monkeypatch, tmp_path):
    owner = '.github/workflows/contributing-rules.yml'
    source = GOOD.replace('lint:', 'contributing-rules:')
    assert check(monkeypatch, tmp_path, source, filename=owner) == []
    assert check(monkeypatch, tmp_path, source + '  other: {name: contributing-rules}\n', filename=owner)


def test_renaming_the_contributing_rules_workflow_does_not_move_the_exemption(monkeypatch, tmp_path):
    source = GOOD.replace('lint:', 'contributing-rules:')
    assert check(monkeypatch, tmp_path, source, old=source, status='renamed',
                 previous='.github/workflows/contributing-rules.yml')


@pytest.mark.parametrize('filename', [WORKFLOW, review.GATE_WORKFLOW, '.github/workflows/contributing-rules.yml'])
def test_renamed_workflow_cannot_inherit_a_required_name(monkeypatch, tmp_path, filename):
    name = 'contributing-rules' if filename.endswith('/contributing-rules.yml') else 'gate'
    source = GOOD.replace('lint:', name + ':')
    assert check(monkeypatch, tmp_path, source, old=source, filename=filename, status='renamed', previous=OLD)
    assert workflows.problems(filename, OLD, source, source)


def test_matrix_change_rechecks_the_existing_display_name_expression(monkeypatch, tmp_path):
    old = GOOD.replace('    runs-on:', '    name: ${{ matrix.label }}\n    strategy: {matrix: {label: [ordinary]}}\n    runs-on:')
    source = old.replace('[ordinary]', '[gate]')
    assert any('display-name expression' in finding for finding in check(monkeypatch, tmp_path, source, old=old, status='modified'))


def test_ordinary_workflow_and_non_workflow_paths_pass(monkeypatch, tmp_path):
    assert check(monkeypatch, tmp_path, GOOD) == []
    for path in ['.github/workflows/nested/test.yaml', 'docs/.github/workflows/workflow.yml', review.GATE_WORKFLOW]:
        assert check(monkeypatch, tmp_path, 'unparseable', filename=path) == []


def test_no_untrusted_workflow_commands_are_logged(monkeypatch, tmp_path, capsys):
    summary = tmp_path / 'summary'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    review.note('a\n::error::message\n  ##[warning]message\r\x1b[0m')
    text = capsys.readouterr().out
    for output in (text, summary.read_text()):
        assert '::error::' not in output and '##[warning]' not in output and '\x1b' not in output
        assert 'message' in output


def test_review_fetches_yaml_objects_as_data(monkeypatch, tmp_path):
    assert check(monkeypatch, tmp_path, GOOD) == []
    monkeypatch.setattr(review, 'api', lambda *_: {'sha': 'a' * 40, 'encoding': 'base64', 'content': 'eA=='})
    errors = review.workflow_findings([{'filename': str(Path(WORKFLOW)), 'status': 'added', 'sha': 'a' * 40}])
    assert errors and 'cannot read' in errors[0]
