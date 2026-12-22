import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[4]
SPEC = importlib.util.spec_from_file_location('architecture_review', ROOT / 'scripts/ci/architecture_review.py')
assert SPEC and SPEC.loader
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)
SHA = 'a' * 40
REAL_ACTOR_TURN = review.actor_turn


@pytest.fixture(autouse=True)
def untouched_actor_turn(monkeypatch):
    monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())


@pytest.mark.parametrize('problems', [[], ['new wait']])
def test_wait_status_publishes_only_the_required_context_on_the_pr_head(monkeypatch, problems):
    pull = {'state': 'open', 'number': 7, 'head': {'sha': SHA}, 'base': {'sha': 'b' * 40, 'ref': 'dev'}}
    posted = []

    def api(path, *, data=None):
        if path == 'pulls/7':
            return pull
        assert path == 'statuses/' + SHA
        posted.append(data)

    verdict = review.actor_check.Verdict(touched=True, problems=problems, overrides=['row'])
    monkeypatch.setenv('GITHUB_REPOSITORY', 'org/repo')
    monkeypatch.setenv('GITHUB_RUN_ID', '42')
    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review.actor_check, 'check', lambda *args, **kwargs: verdict)
    assert REAL_ACTOR_TURN(pull, [], []) is verdict
    state, description = verdict.status()
    assert posted == [{
        'context': 'no-new-blocking-waits', 'state': state, 'description': description,
        'target_url': 'https://github.com/org/repo/actions/runs/42',
    }]


def test_explanation_is_from_author_for_reviewed_head_only():
    body = f'/architecture-review accept {SHA}\nThis PR must reuse the old format.'
    assert review.explanation(body, SHA, author=2, commenter=2, state='failure', awaiting=True)
    for changes in ({'author': 4}, {'state': 'error'}, {'awaiting': False}):
        inputs = dict(author=2, commenter=2, state='failure', awaiting=True) | changes
        with pytest.raises(ValueError):
            review.explanation(body, SHA, **inputs)
    for bad in (body.replace(SHA, 'b' * 40), body.splitlines()[0]):
        with pytest.raises(ValueError):
            review.explanation(bad, SHA, author=2, commenter=2, state='failure', awaiting=True)


def test_complete_patch_required():
    file = dict(filename='src/a.py', status='modified', additions=1, deletions=1, patch='@@ -1 +1 @@\n-old\n+new')
    assert '+new' in review.checked_patch(file)
    for bad in (file | {'additions': 2}, file | {'patch': None}):
        with pytest.raises(ValueError):
            review.checked_patch(bad)


EMPTY_BLOB = 'e69de29bb2d1d6434b8b29ae775ad8c2e48c5391'


@pytest.mark.parametrize('status', ['added', 'removed'])
def test_empty_added_or_removed_file_is_an_empty_diff(status):
    import json

    empty = dict(filename='tests/a/__init__.py', status=status, additions=0, deletions=0, sha=EMPTY_BLOB)
    assert json.loads(review.checked_patch(empty)) == [None, 'tests/a/__init__.py', status, '']
    for bad in (empty | {'sha': 'c' * 40}, empty | {'additions': 1}, empty | {'status': 'modified'},
                {key: value for key, value in empty.items() if key != 'sha'}):
        with pytest.raises(ValueError, match='diff: tests/a/__init__.py'):
            review.checked_patch(bad)


@pytest.mark.parametrize('status', ['added', 'removed', 'modified'])
def test_truncated_file_with_zero_counts_is_incomplete(status):
    truncated = dict(filename='tests/a/test_b.py', status=status, additions=0, deletions=0, sha='c' * 40)
    with pytest.raises(review.IncompletePatch, match='Missing text diff: tests/a/test_b.py'):
        review.checked_patch(truncated)


RENAMED = dict(filename='src/mobe/new.py', previous_filename='src/mobe/old.py', status='renamed',
               additions=0, deletions=0, sha='c' * 40)


@pytest.mark.parametrize(('base_blob', 'base', 'pure'), [('c' * 40, 'b' * 40, True), ('d' * 40, 'b' * 40, False),
                                                         (None, 'b' * 40, False), ('c' * 40, None, False)])
def test_patchless_rename_is_pure_only_when_the_base_blob_matches(monkeypatch, base_blob, base, pure):
    import json
    import subprocess

    lookups = []

    def api(path):
        lookups.append(path)
        if base_blob is None:
            raise subprocess.CalledProcessError(1, ['gh', 'api'])
        return {'sha': base_blob}

    monkeypatch.setattr(review, 'api', api)
    if pure:
        assert json.loads(review.checked_patch(RENAMED, base)) == ['src/mobe/old.py', 'src/mobe/new.py', 'renamed', '']
    else:
        with pytest.raises(review.IncompletePatch, match='Missing text diff: src/mobe/new.py'):
            review.checked_patch(RENAMED, base)
    assert lookups == ([] if base is None else ['contents/src/mobe/old.py?ref=' + base])


def test_truncated_rename_with_edits_is_incomplete(monkeypatch):
    pull = {'base': {'sha': 'b' * 40}, 'title': 'Move module', 'body': ''}

    def api(path, **_):
        assert path == 'contents/src/mobe/old.py?ref=' + 'b' * 40
        return {'sha': 'd' * 40}

    def no_model(*_):
        pytest.fail('An unverified rename must not reach the model')

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'ask', no_model)
    report = review.report_for(pull, [RENAMED])
    assert report['status'] == 'incomplete'
    assert report['findings'] == ['Missing text diff: src/mobe/new.py']


def test_pr_adding_an_empty_package_marker_reaches_the_model(monkeypatch):
    import json

    pull = {'base': {'sha': 'b' * 40}, 'title': 'Add package', 'body': ''}
    marker = dict(filename='src/mobe/core/app/pkg/__init__.py', status='added', additions=0, deletions=0,
                  sha=EMPTY_BLOB)
    module = dict(filename='src/mobe/core/app/pkg/a.py', status='added', additions=1, deletions=0,
                  patch='@@ -0,0 +1 @@\n+VALUE = 1', sha='d' * 40)
    aligned = {'status': 'aligned', 'summary': 'New package.', 'findings': []}

    def ask(_policy, content):
        changes = [json.loads(change) for change in json.loads(content)['changes']]
        assert [None, marker['filename'], 'added', ''] in changes
        return aligned

    monkeypatch.setattr(review, 'api', lambda *_, **__: 'policy')
    monkeypatch.setattr(review, 'ask', ask)
    assert review.report_for(pull, [marker, module]) == aligned


def test_model_cannot_pass_truncated_or_inconsistent_output():
    valid = {'status': 'aligned', 'summary': 'Local refactor.', 'findings': []}
    assert review.validate(valid, 'stop') == valid
    for data, finish in ((valid, 'length'), (valid | {'status': 'new-decision'}, 'stop'),
                         (valid | {'findings': ['hidden dependency']}, 'stop')):
        with pytest.raises(ValueError):
            review.validate(data, finish)


def test_workflow_never_executes_the_pr_or_uses_its_workflow_artifacts():
    import yaml

    workflow = yaml.safe_load((ROOT / '.github/workflows/architecture-review.yml').read_text())
    events = workflow.get('on', workflow.get(True))
    assert set(events) == {'workflow_run', 'issue_comment', 'workflow_dispatch'}
    assert events['workflow_run'] == {'workflows': ['gate'], 'types': ['completed']}
    job = workflow['jobs']['evaluate']
    assert job['permissions'] == {'actions': 'read', 'contents': 'read', 'pull-requests': 'read', 'statuses': 'write'}
    checkout, setup, execute = job['steps']
    assert checkout['with'] == {'ref': '${{ github.sha }}', 'persist-credentials': False}
    assert setup['with']['enable-cache'] is False
    assert execute['env']['DEEPSEEK_API_KEY'] == (
        "${{ github.event_name != 'issue_comment' && "
        "secrets[format('{0}_DEEPSEEK_API_KEY', github.repository_owner)] || '' }}"
    )
    assert execute['run'] == 'uv run --project scripts/refactor --locked --no-dev --python 3.12 python -I scripts/ci/architecture_review.py'


@pytest.mark.parametrize(('status', 'expected'), [('aligned', 'success'), ('new-decision', 'failure'), ('split-required', 'failure'), ('unavailable', 'error')])
def test_review_publishes_to_head_and_only_architecture_findings_are_waivable(monkeypatch, tmp_path, capsys, status, expected):
    import json

    pull = {'state': 'open', 'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': SHA}, 'number': 1}
    event = tmp_path / 'event'
    event.write_text(json.dumps({'inputs': {'pr': '1'}}))
    for key, value in {'GITHUB_EVENT_PATH': str(event), 'GITHUB_STEP_SUMMARY': str(tmp_path / 'summary'),
                       'GITHUB_REPOSITORY': 'example/demo', 'GITHUB_RUN_ID': '123'}.items():
        monkeypatch.setenv(key, value)
    posted = []

    def api(path, **kwargs):
        if path == 'pulls/1':
            return pull
        assert path == 'statuses/' + SHA
        posted.append(kwargs['data'])

    def report(_, __):
        if status == 'unavailable':
            raise ValueError('unavailable')
        return {'status': status, 'summary': 'example', 'findings': [] if status == 'aligned' else ['src/a.py:1 example']}

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'changed_files', lambda _: [{'filename': 'src/mobe/core/app/a.py'}])
    monkeypatch.setattr(review, 'report_for', report)
    if status == 'unavailable':
        with pytest.raises(ValueError):
            review.main()
    else:
        assert review.main() == int(status != 'aligned')
    assert [p['state'] for p in posted] == ['pending', expected]
    assert posted[-1]['description'].endswith('explanation requested') == (status == 'new-decision')
    if status != 'unavailable':
        logged = capsys.readouterr().out
        assert (tmp_path / 'summary').read_text() in logged
        assert ('src/a.py:1 example' in logged) == (status != 'aligned')


@pytest.mark.parametrize(('paths', 'expected'), [
    (['docs/x.md', 'tests/a/test_b.py', '.github/workflows/gate.yml'], False),
    (['scripts/ci/x.py', 'src/mobe/core/app/a.py'], True),
    ([('src/mobe/old.py', 'src/elsewhere.py')], True),
])
def test_only_product_source_changes_need_review(paths, expected):
    files = [{'filename': p} if isinstance(p, str) else {'previous_filename': p[0], 'filename': p[1]} for p in paths]
    assert review.touches_product(files) is expected


def test_pr_without_product_change_passes_without_calling_the_model(monkeypatch, tmp_path):
    import json

    pull = {'state': 'open', 'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': SHA}, 'number': 1}
    event = tmp_path / 'event'
    event.write_text(json.dumps({'inputs': {'pr': '1'}}))
    for key, value in {'GITHUB_EVENT_PATH': str(event), 'GITHUB_STEP_SUMMARY': str(tmp_path / 'summary'),
                       'GITHUB_REPOSITORY': 'example/demo', 'GITHUB_RUN_ID': '123'}.items():
        monkeypatch.setenv(key, value)
    posted = []

    def api(path, **kwargs):
        if path == 'pulls/1':
            return pull
        assert path == 'statuses/' + SHA
        posted.append(kwargs['data'])

    def no_model(*_):
        raise AssertionError('model must not be called')

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'changed_files', lambda _: [dict(filename='tests/a/test_b.py', status='modified',
                                                                 additions=1, deletions=0, patch='+new')])
    monkeypatch.setattr(review, 'ask', no_model)
    assert review.main() == 0
    assert [p['state'] for p in posted] == ['success']
    assert 'review not needed' in posted[0]['description']


ARCHITECTURE = '\n'.join(f'- {key}：无' for key in ('模块与公共面', '边界账本', '生成物', '契约影响', 'actor turn 等待'))
SECTION_BODY = f'Submitted-by: agent:claude-code\n\n## 动机\n说明\n\n## Architecture\n{ARCHITECTURE}\n\n## 验证\n命令\n'


def run_main(monkeypatch, tmp_path, files, ask, body=''):
    import json

    pull = {'state': 'open', 'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': SHA},
            'number': 1, 'changed_files': len(files), 'title': 'example', 'body': body}
    event = tmp_path / 'event'
    event.write_text(json.dumps({'inputs': {'pr': '1'}}))
    for key, value in {'GITHUB_EVENT_PATH': str(event), 'GITHUB_STEP_SUMMARY': str(tmp_path / 'summary'),
                       'GITHUB_REPOSITORY': 'example/demo', 'GITHUB_RUN_ID': '123'}.items():
        monkeypatch.setenv(key, value)
    posted = []

    def api(path, **kwargs):
        if path == 'pulls/1':
            return pull
        if path == 'pulls/1/files?per_page=100':
            return files
        if kwargs.get('raw'):
            return 'trusted policy'
        assert path == 'statuses/' + SHA
        posted.append(kwargs['data'])

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'ask', ask)
    return review.main(), posted


def test_incomplete_diff_publishes_an_actionable_unwaivable_result(monkeypatch, tmp_path, capsys):
    import json

    product = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=1)
    contract = product | {'filename': 'contract/identity/a.md'}
    patch = '@@ -1 +1 @@\n-old\n+' + 'x' * 160
    files = [product, contract | {'patch': None},
             contract | {'filename': 'gui/types.ts', 'additions': 2, 'patch': patch}]

    def no_model(*_):
        pytest.fail('Incomplete input must not reach the model')

    result, posted = run_main(monkeypatch, tmp_path, files, no_model)
    assert result == 1
    assert [entry['state'] for entry in posted] == ['pending', 'failure']
    assert posted[-1]['description'] == 'incomplete'
    summary = (tmp_path / 'summary').read_text()
    assert summary in capsys.readouterr().out
    report = json.loads('\n'.join(line[4:] for line in summary.splitlines() if line.startswith('    ')))
    assert report['status'] == 'incomplete'
    assert report['findings'] == [
        'Missing text diff: src/mobe/core/app/a.py',
        'Missing text diff: contract/identity/a.md',
        'Incomplete diff: gui/types.ts',
    ]
    assert 'manual review' in report['summary']
    assert 'retry' not in summary.lower()
    assert '/architecture-review accept' not in summary


@pytest.mark.parametrize('problem', ['oversized-file', 'oversized-total'])
def test_over_budget_diff_is_reviewed_against_the_declared_section(monkeypatch, tmp_path, problem):
    import json

    product = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=1)
    patch = '@@ -1 +1 @@\n-old\n+' + 'x' * 160
    files = [product | {'patch': patch}, product | {'filename': 'contract/identity/a.md', 'patch': patch}]
    monkeypatch.setattr(review, 'LIMIT', 150 if problem == 'oversized-file' else 340)
    aligned = {'status': 'aligned', 'summary': 'Reviewed against the declaration.', 'findings': []}
    seen = []

    def ask(policy, content):
        seen.append(json.loads(content))
        return aligned

    result, posted = run_main(monkeypatch, tmp_path, files, ask, SECTION_BODY)
    assert result == 0
    assert [entry['state'] for entry in posted] == ['pending', 'success']
    assert posted[-1]['description'] == 'aligned'
    [content] = seen
    assert 'changes' not in content
    assert content['architecture'] == ARCHITECTURE
    assert content['review'] == '按声明审查'
    sizes = [len(json.dumps(review.checked_patch(file), ensure_ascii=False)) for file in files]
    assert all((size > review.LIMIT) == (problem == 'oversized-file') for size in sizes)
    assert content['files'] == [{'path': file['filename'], 'status': 'modified', 'additions': 1, 'deletions': 1,
                                 'patch_size': size} for file, size in zip(files, sizes, strict=True)]
    assert '按声明审查' in review.PROMPT


def test_within_budget_the_model_gets_the_full_changes_and_the_section(monkeypatch, tmp_path):
    import json

    file = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=1,
                patch='@@ -1 +1 @@\n-old\n+new')
    seen = []

    def ask(policy, content):
        seen.append(json.loads(content))
        return {'status': 'aligned', 'summary': 'Reviewed.', 'findings': []}

    result, _posted = run_main(monkeypatch, tmp_path, [file], ask, SECTION_BODY)
    assert result == 0
    [content] = seen
    assert content['changes'] == [review.checked_patch(file)]
    assert content['architecture'] == ARCHITECTURE
    assert 'review' not in content and 'files' not in content


def test_the_section_survives_a_long_body(monkeypatch, tmp_path):
    import json

    file = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=0, patch='+new')
    body = 'Submitted-by: agent:claude-code\n\n## 动机\n' + 'x' * 5000 + f'\n\n## Architecture\n{ARCHITECTURE}\n'
    seen = []

    def ask(policy, content):
        seen.append(json.loads(content))
        return {'status': 'aligned', 'summary': 'Reviewed.', 'findings': []}

    assert run_main(monkeypatch, tmp_path, [file], ask, body)[0] == 0
    assert '## Architecture' not in seen[0]['body']
    assert seen[0]['architecture'] == ARCHITECTURE


def test_complete_diff_at_budget_reaches_the_model(monkeypatch):
    import json

    base = 'b' * 40
    pull = {'base': {'sha': base}, 'title': '重命名', 'body': ''}
    file = RENAMED
    change = json.dumps(['src/mobe/old.py', 'src/mobe/new.py', 'renamed', ''])
    expected = json.dumps({'title': pull['title'], 'body': '', 'architecture': '', 'changes': [change]}, ensure_ascii=False)
    aligned = {'status': 'aligned', 'summary': 'Pure rename.', 'findings': []}

    def api(path, *, raw=False):
        if not raw:
            assert path == f'contents/src/mobe/old.py?ref={base}'
            return {'sha': file['sha']}
        assert path in {f'contents/{doc}?ref={base}' for doc in review.DOCS}
        return 'trusted policy'

    def ask(policy, content):
        assert policy == '\n'.join(f'{doc}\ntrusted policy' for doc in review.DOCS)
        assert content == expected
        return aligned

    monkeypatch.setattr(review, 'LIMIT', len(json.dumps([change], ensure_ascii=False)))
    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'ask', ask)
    assert review.report_for(pull, [file]) == aligned


@pytest.mark.parametrize('verified', [True, False])
def test_declared_generated_patch_uses_reproduction_evidence(monkeypatch, verified):
    import json

    base = 'b' * 40
    pull = {'base': {'ref': 'dev', 'sha': base}, 'head': {'sha': SHA}, 'number': 1,
            'title': 'Contract change', 'body': ''}
    source = dict(filename='src/mobe/core/edge/api/request_catalog/example.py', status='modified',
                  additions=1, deletions=0, patch='@@ -0,0 +1 @@\n+new')
    generated = dict(filename='contract/daemon-request/openapi.json', status='modified', additions=1000, deletions=500)
    aligned = {'status': 'aligned', 'summary': 'Source reviewed.', 'findings': []}

    def model(_policy, content, **_):
        assert verified
        assert [json.loads(change)[1] for change in json.loads(content)['changes']] == [source['filename']]
        return aligned

    monkeypatch.setattr(review, 'LIMIT', 200)
    monkeypatch.setattr(review, 'verified_generated', lambda _: verified, raising=False)
    monkeypatch.setattr(review, 'api', lambda *_, **__: 'policy')
    monkeypatch.setattr(review, 'ask', model)
    report = review.report_for(pull, [source, generated])
    if verified:
        assert report == aligned
    else:
        assert report['status'] == 'incomplete'
        assert any(generated['filename'] in finding for finding in report['findings'])
        assert 'reproduc' in report['summary'].lower()


@pytest.mark.parametrize('matches', [True, False])
def test_gate_regenerates_and_compares_output_bytes(monkeypatch, tmp_path, matches):
    output = tmp_path / 'generated.json'
    output.write_bytes(b'{"candidate": 1}\n')
    registry = {'openapi': {'outputs': [output.name], 'sources': ['source.py']}}

    def regenerate(command, *, cwd, check):
        assert command == review.REGENERATE['openapi'] and cwd == tmp_path and check
        assert not output.exists()
        output.write_bytes(b'{"candidate": 1}\n' if matches else b'{"candidate": 1}\r\n')

    monkeypatch.setattr(review, 'ROOT', tmp_path)
    monkeypatch.setattr(review, 'generated_registry', lambda: registry)
    def git_output(command, *, cwd):
        assert cwd == tmp_path
        if command[1] == 'cat-file':
            assert command == ['git', 'cat-file', 'blob', 'HEAD:generated.json']
            return b'{"candidate": 1}\n'
        return b'generated.json\0source.py\0'

    monkeypatch.setattr(review.subprocess, 'check_output', git_output)
    monkeypatch.setattr(review.subprocess, 'run', regenerate)
    if matches:
        assert review.verify_generated_worktree(SHA) == 0
    else:
        with pytest.raises(ValueError, match='Generated files do not reproduce: generated.json'):
            review.verify_generated_worktree(SHA)


@pytest.mark.parametrize('problem', [None, 'different-base', 'different-merge', 'untrusted-check', 'skipped-step'])
def test_generated_gate_evidence_is_bound_to_the_reviewed_pair(monkeypatch, problem):
    base, merge = 'b' * 40, 'c' * 40
    pull = {'number': 8, 'base': {'ref': 'feat/stack-1', 'sha': base}, 'head': {'sha': SHA}, 'merge_commit_sha': merge}
    associated = pull if problem != 'different-base' else pull | {'base': pull['base'] | {'sha': 'd' * 40}}
    gate = {'id': 55, 'event': 'pull_request', 'head_sha': SHA, 'pull_requests': [associated]}
    checked_merge = 'e' * 40 if problem == 'different-merge' else merge
    step = {'name': f'Verify generated architecture review inputs ({checked_merge})',
            'conclusion': 'skipped' if problem == 'skipped-step' else 'success'}

    def api(path):
        if path.startswith('actions/workflows/gate.yml/runs?'):
            return {'workflow_runs': [gate]}
        if path == 'git/commits/' + merge:
            return {'parents': [{'sha': base}, {'sha': SHA}]}
        assert path == 'actions/runs/55/jobs?per_page=100'
        return {'total_count': 1, 'jobs': [{'name': 'static', 'head_sha': SHA, 'steps': [step]}]}

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'changed_reproduction_inputs',
                        lambda candidate: [review.GATE_WORKFLOW] if candidate != merge or problem == 'untrusted-check' else [])
    if problem == 'untrusted-check':
        with pytest.raises(review.StaleReproductionInputs):
            review.verified_generated(pull)
    else:
        assert review.verified_generated(pull) is (problem is None)


STALE_BASE, FIRST_PARENT, BASE_TIP, MOVED_MERGE = '1' * 40, '2' * 40, '3' * 40, '4' * 40
MOVED_PULL = {'number': 475, 'base': {'ref': 'feat/stack-1', 'sha': STALE_BASE}, 'head': {'sha': SHA},
              'merge_commit_sha': MOVED_MERGE}
AHEAD = {'status': 'ahead', 'ahead_by': 15, 'behind_by': 0}


def moved_base_api(monkeypatch, *, parents, compare=AHEAD, failing=None, step_merge=MOVED_MERGE):
    import subprocess

    gate = {'id': 55, 'event': 'pull_request', 'head_sha': SHA, 'pull_requests': [MOVED_PULL]}
    answers = {
        'git/commits/' + MOVED_MERGE: {'parents': [{'sha': sha} for sha in parents]},
        'git/ref/heads/feat/stack-1': {'ref': 'refs/heads/feat/stack-1', 'object': {'type': 'commit', 'sha': BASE_TIP}},
        f'compare/{parents[0]}...{BASE_TIP}': compare,
        'actions/runs/55/jobs?per_page=100': {'total_count': 1, 'jobs': [{'name': 'static', 'head_sha': SHA, 'steps': [
            {'name': f'{review.GENERATED_STEP} ({step_merge})', 'conclusion': 'success'}]}]},
    }
    calls = []

    def api(path, **_):
        calls.append(path)
        if path.startswith('actions/workflows/gate.yml/runs?'):
            return {'workflow_runs': [gate]}
        if failing and path.startswith(failing):
            raise subprocess.CalledProcessError(1, ['gh', 'api', path])
        assert path in answers, path
        return answers[path]

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'changed_reproduction_inputs', lambda _: [])
    return gate, calls


MOVED_BASE_CASES = {
    'first parent in the moved base history': ((FIRST_PARENT, SHA), AHEAD, None, True),
    'first parent is the base tip': ((FIRST_PARENT, SHA), {'status': 'identical', 'ahead_by': 0, 'behind_by': 0}, None, True),
    'first parent diverged from the base tip': ((FIRST_PARENT, SHA), {'status': 'diverged', 'ahead_by': 3, 'behind_by': 2},
                                               None, False),
    'first parent ahead of the base tip': ((FIRST_PARENT, SHA), {'status': 'behind', 'ahead_by': 0, 'behind_by': 3},
                                          None, False),
    'ahead status with commits behind': ((FIRST_PARENT, SHA), {'status': 'ahead', 'ahead_by': 1, 'behind_by': 1}, None, False),
    'compare without a status': ((FIRST_PARENT, SHA), {'behind_by': 0}, None, False),
    'second parent is not the head': ((FIRST_PARENT, 'e' * 40), AHEAD, None, False),
    'single parent': ((STALE_BASE,), AHEAD, None, False),
    'three parents': ((STALE_BASE, SHA, FIRST_PARENT), AHEAD, None, False),
    'base ref lookup fails': ((FIRST_PARENT, SHA), AHEAD, 'git/ref/', False),
    'compare fails': ((FIRST_PARENT, SHA), AHEAD, 'compare/', False),
}


@pytest.mark.parametrize('case', list(MOVED_BASE_CASES))
def test_gate_run_accepts_a_merge_whose_base_branch_moved_only_through_its_history(monkeypatch, case):
    parents, compare, failing, found = MOVED_BASE_CASES[case]
    gate, calls = moved_base_api(monkeypatch, parents=parents, compare=compare, failing=failing)
    assert review.gate_run(MOVED_PULL) == ((gate, MOVED_MERGE) if found else None)
    if len(parents) != 2 or parents[1] != SHA:
        assert not [call for call in calls if call.startswith(('git/ref/', 'compare/'))]


def test_gate_run_on_the_exact_base_needs_no_history_lookup(monkeypatch):
    gate, calls = moved_base_api(monkeypatch, parents=(STALE_BASE, SHA), failing='compare/')
    assert review.gate_run(MOVED_PULL) == (gate, MOVED_MERGE)
    assert not [call for call in calls if call.startswith(('git/ref/', 'compare/'))]


@pytest.mark.parametrize(('step_merge', 'verified'), [(MOVED_MERGE, True), (STALE_BASE, False), (FIRST_PARENT, False)])
def test_generated_evidence_after_a_base_move_stays_bound_to_the_current_merge(monkeypatch, step_merge, verified):
    moved_base_api(monkeypatch, parents=(FIRST_PARENT, SHA), step_merge=step_merge)
    assert review.verified_generated(MOVED_PULL) is verified


def test_changed_reproduction_inputs_lists_every_changed_input(monkeypatch):
    import hashlib

    merge = 'c' * 40
    changed = [review.GENERATED_REGISTRY, 'scripts/ci/architecture_review.py']

    def api(path):
        name, ref = path.removeprefix('contents/').split('?ref=')
        assert ref == merge
        data = (ROOT / name).read_bytes()
        blob = hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()
        return {'sha': 'f' * 40 if name in changed else blob}

    monkeypatch.setattr(review, 'api', api)
    assert review.changed_reproduction_inputs(merge) == changed


def test_changed_reproduction_inputs_get_their_own_finding(monkeypatch):
    base, merge = 'b' * 40, 'c' * 40
    pull = {'number': 8, 'base': {'ref': 'dev', 'sha': base}, 'head': {'sha': SHA}, 'merge_commit_sha': merge,
            'title': 'Contract change', 'body': ''}
    source = dict(filename='src/mobe/core/edge/api/request_catalog/example.py', status='modified',
                  additions=1, deletions=0, patch='@@ -0,0 +1 @@\n+new')
    generated = dict(filename='contract/daemon-request/openapi.json', status='modified', additions=1000, deletions=500)
    gate = {'id': 55, 'event': 'pull_request', 'head_sha': SHA, 'pull_requests': [pull]}

    def api(path, **_):
        if path.startswith('actions/workflows/gate.yml/runs?'):
            return {'workflow_runs': [gate]}
        assert path == 'git/commits/' + merge
        return {'parents': [{'sha': base}, {'sha': SHA}]}

    changed = [review.GATE_WORKFLOW, 'scripts/ci/architecture_review.py']
    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'changed_reproduction_inputs', lambda candidate: changed if candidate == merge else [])
    report = review.report_for(pull, [source, generated])
    assert report['status'] == 'incomplete'
    [finding] = report['findings']
    assert all(part in finding for part in [*changed, merge, base, 'rebase onto current dev'])
    assert 'reproduction not verified' not in finding


def test_an_unreadable_reproduction_input_reports_the_rebase_finding(monkeypatch):
    import hashlib

    base, merge = 'b' * 40, 'c' * 40
    pull = {'number': 8, 'base': {'ref': 'dev', 'sha': base}, 'head': {'sha': SHA}, 'merge_commit_sha': merge,
            'title': 'Contract change', 'body': ''}
    source = dict(filename='src/mobe/core/edge/api/request_catalog/example.py', status='modified',
                  additions=1, deletions=0, patch='@@ -0,0 +1 @@\n+new')
    generated = dict(filename='contract/daemon-request/openapi.json', status='modified', additions=1000, deletions=500)
    gate = {'id': 55, 'event': 'pull_request', 'head_sha': SHA, 'pull_requests': [pull]}
    absent = 'scripts/ci/absent_reproduction_input.py'

    def api(path, **_):
        if path.startswith('actions/workflows/gate.yml/runs?'):
            return {'workflow_runs': [gate]}
        if path.startswith('contents/'):
            data = (ROOT / path.removeprefix('contents/').split('?ref=')[0]).read_bytes()
            return {'sha': hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()}
        assert path == 'git/commits/' + merge
        return {'parents': [{'sha': base}, {'sha': SHA}]}

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'REPRODUCTION_INPUTS', (*review.REPRODUCTION_INPUTS, absent))
    report = review.report_for(pull, [source, generated])
    assert report['status'] == 'incomplete'
    [finding] = report['findings']
    assert all(part in finding for part in [absent, merge, base, 'rebase onto current dev'])


def test_stack_review_uses_current_pr_base_and_refuses_retarget(monkeypatch):
    pull = {'number': 1, 'state': 'open', 'base': {'ref': 'feat/stack-1', 'sha': 'b' * 40},
            'head': {'sha': SHA, 'repo': {'id': 9}}}
    current = pull
    posted = []

    def api(path, **kwargs):
        if path == 'pulls/1':
            return current
        if path.startswith('pulls?'):
            assert 'base=dev' not in path
            return [current]
        assert path == 'statuses/' + SHA
        posted.append(kwargs['data'])

    monkeypatch.setattr(review, 'api', api)
    run = {'event': 'pull_request', 'head_repository': {'id': 9, 'owner': {'login': 'example'}},
           'head_branch': 'feat/stack-2', 'head_sha': SHA}
    assert review.resolve({'workflow_run': run}) == pull
    assert review.resolve({'inputs': {'pr': '1'}}) == pull
    review.publish(pull, 'success', 'aligned', 'https://example.invalid')
    assert len(posted) == 1
    current = pull | {'base': pull['base'] | {'ref': 'feat/retargeted'}}
    with pytest.raises(ValueError, match='PR changed'):
        review.publish(pull, 'success', 'aligned', 'https://example.invalid')
    assert len(posted) == 1


def test_documentation_diff_does_not_reach_the_model_at_any_size(monkeypatch):
    pull = {'title': 'Docs', 'body': 'description' * 30}
    file = dict(filename='docs/a.md', status='modified', additions=1, deletions=0, patch='+small')
    monkeypatch.setattr(review, 'LIMIT', 100)
    assert review.report_for(pull, [file]) is None
    assert review.report_for(pull, [file | {'patch': '+' + 'x' * 100}]) is None


def test_stack_policy_is_from_the_trusted_checkout(monkeypatch):
    pull = {'title': 'Upper layer', 'body': '', 'base': {'ref': 'feat/stack-1', 'sha': 'b' * 40}}
    file = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=0, patch='+new')
    aligned = {'status': 'aligned', 'summary': 'Reviewed.', 'findings': []}

    def ask(policy, _content):
        assert policy == '\n'.join(path + '\n' + (ROOT / path).read_text(encoding='utf-8') for path in review.DOCS)
        return aligned

    monkeypatch.setattr(review, 'ask', ask)
    monkeypatch.setattr(review, 'api', lambda *_args, **_kwargs: pytest.fail('Stack policy must come from trusted checkout'))
    assert review.report_for(pull, [file]) == aligned


def test_missing_key_reports_the_workflow_environment_variable(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    with pytest.raises(ValueError, match=r'^DEEPSEEK_API_KEY is unavailable to this repository$'):
        review.ask('', '')


def _choice(content, finish='stop'):
    return {'finish_reason': finish, 'message': {'content': content}}


def test_empty_or_unfinished_model_output_is_reported_precisely():
    import json

    valid = {'status': 'aligned', 'summary': 'Local refactor.', 'findings': []}
    assert review.parse(_choice(json.dumps(valid))) == valid
    for content in ('', '   ', None):
        with pytest.raises(review.EmptyOutput):
            review.parse(_choice(content))
    with pytest.raises(ValueError, match="finish_reason='length'"):
        review.parse(_choice('{"status"', 'length'))
    with pytest.raises(ValueError, match='not JSON'):
        review.parse(_choice('```json\n{}\n```'))


def test_empty_output_is_retried_once_then_fails(monkeypatch):
    import io
    import json

    valid = {'status': 'aligned', 'summary': 'Local refactor.', 'findings': []}
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'k')
    for replies, expected in (([_choice(''), _choice(json.dumps(valid))], valid), ([_choice(''), _choice('')], None)):
        calls = iter(replies)

        def fake_urlopen(_req, timeout):
            return io.BytesIO(json.dumps({'choices': [next(calls)]}).encode())

        monkeypatch.setattr(review, 'urlopen', fake_urlopen)
        if expected is None:
            with pytest.raises(review.EmptyOutput):
                review.ask('policy', 'content')
        else:
            assert review.ask('policy', 'content') == expected


def test_request_leaves_room_for_reasoning_within_the_job_timeout(monkeypatch):
    import io
    import json
    import re
    from pathlib import Path

    sent = {}
    valid = {'status': 'aligned', 'summary': 'Local refactor.', 'findings': []}
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'k')

    def fake_urlopen(req, timeout):
        sent['payload'] = json.loads(req.data)
        sent['timeout'] = timeout
        return io.BytesIO(json.dumps({'choices': [_choice(json.dumps(valid))]}).encode())

    monkeypatch.setattr(review, 'urlopen', fake_urlopen)
    review.ask('policy', 'content')
    payload = sent['payload']
    assert payload['thinking'] == {'type': 'enabled'}
    assert payload['max_tokens'] >= 64_000
    workflow = Path(__file__).resolve().parents[4] / '.github/workflows/architecture-review.yml'
    minutes = int(re.search(r'timeout-minutes:\s*(\d+)', workflow.read_text()).group(1))
    assert sent['timeout'] * review.ATTEMPTS < minutes * 60 - 60
