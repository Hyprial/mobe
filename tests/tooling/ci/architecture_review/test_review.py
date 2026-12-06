import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[4]
SPEC = importlib.util.spec_from_file_location('architecture_review', ROOT / 'scripts/ci/architecture_review.py')
assert SPEC and SPEC.loader
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)
SHA = 'a' * 40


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
    assert events['workflow_run'] == {'workflows': ['gate'], 'types': ['requested']}
    job = workflow['jobs']['evaluate']
    assert job['permissions'] == {'contents': 'read', 'pull-requests': 'read', 'statuses': 'write'}
    checkout, setup, execute = job['steps']
    assert checkout['with'] == {'ref': '${{ github.sha }}', 'persist-credentials': False}
    assert setup['with']['enable-cache'] is False
    assert execute['env']['DEEPSEEK_API_KEY'] == (
        "${{ github.event_name != 'issue_comment' && "
        "secrets[format('{0}_DEEPSEEK_API_KEY', github.repository_owner)] || '' }}"
    )
    assert execute['run'] == 'uv run --no-project --python 3.12 python -I scripts/ci/architecture_review.py'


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
    monkeypatch.setattr(review, 'changed_files', lambda _: [{'filename': 'tests/a/test_b.py'}])
    monkeypatch.setattr(review, 'report_for', no_model)
    assert review.main() == 0
    assert [p['state'] for p in posted] == ['success']
    assert 'review not needed' in posted[0]['description']


@pytest.mark.parametrize('problem', ['missing', 'oversized-file', 'oversized-total'])
def test_incomplete_diff_publishes_an_actionable_unwaivable_result(monkeypatch, tmp_path, capsys, problem):
    import json

    product = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=1)
    generated = product | {'filename': 'contract/daemon-request/openapi.json'}
    patch = '@@ -1 +1 @@\n-old\n+' + 'x' * 160
    if problem == 'missing':
        files = [product, generated | {'patch': None},
                 generated | {'filename': 'gui/types.ts', 'additions': 2, 'patch': patch}]
    else:
        files = [product | {'patch': patch}, generated | {'patch': patch}]
        monkeypatch.setattr(review, 'LIMIT', 150 if problem == 'oversized-file' else 340)
    pull = {'state': 'open', 'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': SHA},
            'number': 1, 'changed_files': len(files), 'title': 'example', 'body': ''}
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
        assert path == 'statuses/' + SHA
        posted.append(kwargs['data'])

    def no_model(*_):
        pytest.fail('Incomplete input must not reach the model')

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'ask', no_model)

    assert review.main() == 1
    assert [entry['state'] for entry in posted] == ['pending', 'failure']
    assert posted[-1]['description'] == 'incomplete'
    summary = (tmp_path / 'summary').read_text()
    assert summary in capsys.readouterr().out
    report = json.loads('\n'.join(line[4:] for line in summary.splitlines() if line.startswith('    ')))
    assert report['status'] == 'incomplete'
    if problem == 'missing':
        assert report['findings'] == [
            'Missing text diff: src/mobe/core/app/a.py',
            'Missing text diff: contract/daemon-request/openapi.json',
            'Incomplete diff: gui/types.ts',
        ]
        assert 'manual review' in report['summary']
    else:
        assert 'split the PR' in report['summary']
        assert str(review.LIMIT) in report['summary']
        label = 'Patch exceeds budget' if problem == 'oversized-file' else 'Patch contribution'
        assert len(report['findings']) == len(files)
        for file, finding in zip(files, report['findings'], strict=True):
            size = len(json.dumps(review.checked_patch(file), ensure_ascii=False))
            assert (size > review.LIMIT) == (problem == 'oversized-file')
            assert finding == f'{label}: {file["filename"]} ({size} serialized characters)'
    assert 'retry' not in summary.lower()
    assert '/architecture-review accept' not in summary


def test_complete_diff_at_budget_reaches_the_model(monkeypatch):
    import json

    base = 'b' * 40
    pull = {'base': {'sha': base}, 'title': '重命名', 'body': ''}
    file = dict(filename='src/mobe/new.py', previous_filename='src/mobe/old.py', status='renamed', additions=0, deletions=0)
    change = json.dumps(['src/mobe/old.py', 'src/mobe/new.py', 'renamed', ''])
    expected = json.dumps({'title': pull['title'], 'body': '', 'changes': [change]}, ensure_ascii=False)
    aligned = {'status': 'aligned', 'summary': 'Pure rename.', 'findings': []}

    def api(path, *, raw):
        assert raw and path in {f'contents/{doc}?ref={base}' for doc in review.DOCS}
        return 'trusted policy'

    def ask(policy, content):
        assert policy == '\n'.join(f'{doc}\ntrusted policy' for doc in review.DOCS)
        assert content == expected
        return aligned

    monkeypatch.setattr(review, 'LIMIT', len(expected))
    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'ask', ask)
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
