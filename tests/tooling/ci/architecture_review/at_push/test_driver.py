import base64
import copy
import json
import subprocess

import pytest
import yaml

from scripts.ci import architecture_review as review

HEAD, BASE, MERGE = 'a' * 40, 'b' * 40, 'c' * 40
WAIT = 'no-new-blocking-waits'
ARCH = 'architecture-review'
RUN = 'https://github.com/example/demo/actions/runs/42'
BODY = '## Architecture\n' + '\n'.join(f'{key}：无' for key in review.architecture_section.KEYS)
DOC = {'filename': 'docs/a.md', 'status': 'modified', 'additions': 1, 'deletions': 0, 'patch': '+text'}
PRODUCT = DOC | {'filename': 'src/mobe/sample.py'}


@pytest.fixture
def driver(monkeypatch, tmp_path):
    pull = {'state': 'open', 'number': 7, 'head': {'sha': HEAD, 'repo': {'id': 4}},
            'base': {'ref': 'dev', 'sha': BASE}, 'mergeable': True, 'merge_commit_sha': MERGE,
            'changed_files': 1, 'title': 'Example', 'body': BODY, 'user': {'id': 3}}
    event = tmp_path / 'event.json'
    summary = tmp_path / 'summary'
    for key, value in {'GITHUB_EVENT_PATH': event, 'GITHUB_STEP_SUMMARY': summary,
                       'GITHUB_REPOSITORY': 'example/demo', 'GITHUB_RUN_ID': '42'}.items():
        monkeypatch.setenv(key, str(value))
    event.write_text(json.dumps({'inputs': {'pr': '7'}}))
    state = {'pull': pull, 'files': [DOC], 'posted': [], 'requests': [], 'event': event, 'summary': summary}

    def api(path, *, data=None, **_):
        state['requests'].append(path)
        if path.startswith('pulls?'):
            return copy.deepcopy(state.get('pulls', [state['pull']]))
        if path.startswith('git/commits/'):
            if lookup := state.get('lookup'):
                return lookup(path.rsplit('/', 1)[1])
            return {'parents': [{'sha': BASE}, {'sha': HEAD}]}
        if path == 'pulls/7':
            return copy.deepcopy(state['pull'])
        if path == 'pulls/7/files?per_page=100':
            assert [row['state'] for row in state['posted']][:2] == ['pending', 'pending']
            return state['files']
        if path.startswith('git/blobs/'):
            blob = state['blob']
            assert path == f'git/blobs/{review.blob_id(blob)}'
            return {'sha': review.blob_id(blob), 'encoding': 'base64', 'content': base64.b64encode(blob).decode()}
        if path == f'commits/{HEAD}/statuses?per_page=100':
            return [state['prior']]
        if path.startswith('contents/'):
            return 'policy'
        assert path == 'statuses/' + HEAD
        assert len(data['description']) <= 140
        if hook := state.get('write'):
            hook(data)
        state['posted'].append(data)

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())
    return state


def states(driver, context):
    return [row['state'] for row in driver['posted'] if row['context'] == context]


def test_requested_and_job_concurrency():
    workflow = yaml.safe_load((review.ROOT / '.github/workflows/architecture-review.yml').read_text())
    assert workflow[True]['workflow_run'] == {'workflows': ['gate'], 'types': ['requested']}
    assert 'concurrency' not in workflow
    concurrency = workflow['jobs']['evaluate']['concurrency']
    assert concurrency['cancel-in-progress'] is True
    group = concurrency['group']
    assert "github.event_name == 'workflow_run'" in group
    assert 'github.event.workflow_run.head_repository.id' in group
    assert 'github.event.workflow_run.head_branch' in group
    assert 'github.run_id' in group and 'github.run_attempt' in group


def test_gate_base_list_matches_the_workflow_and_the_rulesets():
    branches = yaml.safe_load((review.ROOT / review.GATE_WORKFLOW).read_text())[True]['pull_request']['branches']
    assert review.REQUIRED_GATE_BASES == frozenset(branches)
    for branch in branches:
        rules = json.loads((review.ROOT / f'.github/rulesets/{branch}.json').read_text())['rules']
        assert any(check['context'] == 'gate' for rule in rules if rule['type'] == 'required_status_checks'
                   for check in rule['parameters']['required_status_checks'])


@pytest.mark.parametrize('automatic', [False, True])
def test_pending_then_two_successes_for_a_current_docs_pr(driver, automatic):
    if automatic:
        driver['event'].write_text(json.dumps({'workflow_run': {'event': 'pull_request', 'head_sha': HEAD,
                                   'head_branch': 'change', 'head_repository': {'id': 4, 'owner': {'login': 'fork'}}}}))
    assert review.main() == 0
    assert states(driver, WAIT) == states(driver, ARCH) == ['pending', 'success']
    assert {row['target_url'] for row in driver['posted']} == {RUN}
    assert f'Merge commit: {MERGE}' in driver['summary'].read_text()
    assert all(not path.startswith('actions/') for path in driver['requests'])


@pytest.mark.parametrize(('job', 'result'), [('lint', 'success'), ('ＧＡＴＥ', 'failure')])
def test_workflow_policy_runs_before_the_model_free_return(monkeypatch, driver, job, result):
    driver['blob'] = f'jobs:\n  lint:\n    name: {job}\n    runs-on: ubuntu-latest\n    steps: [{{run: true}}]\n'.encode()
    driver['files'] = [DOC | {'filename': '.github/workflows/example.yaml', 'status': 'added',
                              'sha': review.blob_id(driver['blob'])}]
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('workflow-only PR did not need the model'))
    assert review.main() == int(result == 'failure')
    assert states(driver, WAIT) == states(driver, ARCH) == ['pending', result]
    if result == 'failure':
        assert driver['posted'][2]['context'] == WAIT
        assert 'required check name gate' in driver['summary'].read_text()


def test_incomplete_file_list_fails_both_statuses(driver):
    driver['pull']['changed_files'] += 1
    assert review.main() == 1
    assert states(driver, WAIT) == states(driver, ARCH) == ['pending', 'error']


@pytest.mark.parametrize('body', ['', BODY.rsplit('\n', 1)[0]])
def test_missing_architecture_does_not_call_the_model(monkeypatch, driver, body):
    driver['pull']['body'] = body
    driver['files'] = [PRODUCT]
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('model saw incomplete input'))
    assert review.main() == 1
    assert states(driver, WAIT) == ['pending', 'success']
    assert states(driver, ARCH) == ['pending', 'failure']
    assert '## Architecture' in driver['summary'].read_text()
    assert 'gh workflow run architecture-review.yml --ref dev -f pr=7' in driver['summary'].read_text()


@pytest.mark.parametrize('problem', ['model-timeout', 'invalid-model', 'replay', 'render'])
@pytest.mark.parametrize('actor_failure', [True, False])
def test_later_review_failures_preserve_the_actor_verdict(monkeypatch, driver, problem, actor_failure):
    driver['files'] = [PRODUCT]
    expected = 'failure' if actor_failure else 'success'
    if actor_failure:
        monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict(problems=['new wait']))
    observed = []

    def ask(*_):
        observed.append(states(driver, WAIT))
        if problem == 'model-timeout':
            raise TimeoutError('model timed out')
        if problem == 'invalid-model':
            return review.validate([], 'stop')
        return {'status': 'aligned', 'summary': 'Reviewed.', 'findings': []}

    original_render = review.render_report

    def render(*args):
        observed.append(states(driver, WAIT))
        if problem == 'render':
            raise OSError('cannot render')
        original_render(*args)

    monkeypatch.setattr(review, 'ask', ask)
    if problem in {'replay', 'render'} or actor_failure:
        monkeypatch.setattr(review, 'render_report', render)
    if problem == 'replay':
        driver['pull']['body'] += '\n/architecture-review replay sample.json'

        def replay(*_):
            raise ValueError('replay unavailable')

        monkeypatch.setattr(review, 'run_replay', replay)

    assert review.main() == 1
    assert states(driver, WAIT) == ['pending', expected]
    architecture = 'failure' if problem == 'replay' or (actor_failure and problem != 'render') else 'error'
    assert states(driver, ARCH) == ['pending', architecture]
    assert observed == [['pending', expected]] * (2 if problem == 'render' and not actor_failure else 1)


def test_job_killed_during_model_leaves_wait_success_and_architecture_pending(monkeypatch, driver):
    driver['files'] = [PRODUCT]

    def kill(*_):
        raise SystemExit(9)

    monkeypatch.setattr(review, 'ask', kill)
    with pytest.raises(SystemExit, match='9'):
        review.main()
    assert states(driver, WAIT) == ['pending', 'success']
    assert states(driver, ARCH) == ['pending']


def test_actor_failure_is_published_even_if_the_report_raises(monkeypatch, driver):
    verdict = review.actor_check.Verdict(touched=True, problems=['new wait'])
    monkeypatch.setattr(review, 'actor_turn', lambda *_: verdict)

    def report(_):
        assert states(driver, WAIT) == ['pending', 'failure']
        raise ValueError('cannot render')

    monkeypatch.setattr(review.actor_check.Verdict, 'report', report)
    assert review.main() == 1
    assert states(driver, WAIT) == ['pending', 'failure']
    assert states(driver, ARCH) == ['pending', 'error']


@pytest.mark.parametrize('change', ['base-sha', 'base-ref', 'head', 'closed'])
def test_concurrent_pr_change_never_publishes_success(monkeypatch, driver, change):
    def actor(*_):
        pull = driver['pull']
        if change == 'base-sha':
            pull['base']['sha'] = 'e' * 40
        elif change == 'base-ref':
            pull['base']['ref'] = 'main'
        elif change == 'head':
            pull['head']['sha'] = 'e' * 40
        else:
            pull['state'] = 'closed'
        return review.actor_check.Verdict()

    monkeypatch.setattr(review, 'actor_turn', actor)
    result = review.main()
    if change.startswith('base'):
        assert result == 1
        assert states(driver, WAIT) == states(driver, ARCH) == ['pending', 'error']
        assert all('base changed; run again' in row['description'] for row in driver['posted'][2:])
        assert 'gh workflow run architecture-review.yml --ref dev -f pr=7' in driver['summary'].read_text()
    else:
        assert states(driver, WAIT) == states(driver, ARCH) == ['pending']


def test_base_change_between_status_writes_replaces_the_first_verdict(driver):
    def write(row):
        if row['context'] == WAIT and row['state'] == 'success':
            driver['pull']['base']['sha'] = 'e' * 40

    driver['write'] = write
    assert review.main() == 1
    assert states(driver, WAIT) == ['pending', 'success', 'error']
    assert states(driver, ARCH) == ['pending', 'error']


@pytest.mark.parametrize('context', [WAIT, ARCH])
def test_a_permanent_status_write_failure_still_writes_the_other_context(driver, context):
    rejected = []

    def write(row):
        if row['context'] == context and row['state'] != 'pending':
            rejected.append(row)
            raise subprocess.CalledProcessError(1, ['gh'], stderr='gh: Validation Failed (HTTP 422)')

    driver['write'] = write
    assert review.main() == 1
    assert len(rejected) == 1
    assert states(driver, context) == ['pending']
    assert states(driver, ARCH if context == WAIT else WAIT) == ['pending', 'success' if context == ARCH else 'error']
    assert f'Could not publish {context}' in driver['summary'].read_text()


def test_a_transient_status_write_failure_is_retried(monkeypatch, driver):
    calls = []

    def write(row):
        if row['context'] == WAIT and row['state'] == 'success':
            calls.append(row)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(['gh'], 10)

    driver['write'] = write
    monkeypatch.setattr(review.time, 'sleep', lambda _: None)
    assert review.main() == 0
    assert len(calls) == 2
    assert states(driver, WAIT) == states(driver, ARCH) == ['pending', 'success']


@pytest.mark.parametrize('valid', [False, True])
def test_accept_reads_the_prior_verdict_and_never_writes_pending(driver, valid):
    import hashlib

    digest = hashlib.sha256(b'dev').hexdigest()[:12]
    url = 'https://github.com/example/demo/pull/7#issuecomment-42'
    driver['event'].write_text(json.dumps({'issue': {'number': 7}, 'comment': {
        'user': {'id': 3 if valid else 5}, 'body': f'/architecture-review accept {HEAD}\nReason.', 'html_url': url}}))
    driver['prior'] = {'context': ARCH, 'state': 'failure', 'creator': {'login': 'github-actions[bot]'},
                       'description': f'PR 7 base {BASE}/{digest}: explanation requested'}
    if valid:
        assert review.main() == 0
        assert states(driver, ARCH) == ['success']
        assert states(driver, WAIT) == []
        assert driver['posted'][0]['target_url'] == url
    else:
        with pytest.raises(ValueError):
            review.main()
        assert not driver['posted']


@pytest.mark.parametrize('scenario', ['conflict', 'missing', 'appears'])
def test_merge_retry_verdict_without_sleeping(monkeypatch, driver, scenario):
    clock = [0.0]
    driver['pull'].update(mergeable=False if scenario == 'conflict' else None, merge_commit_sha=None)

    def sleep(delay):
        assert delay > 0
        clock[0] += delay
        if scenario == 'appears':
            driver['pull'].update(mergeable=True, merge_commit_sha=MERGE)

    wait_for_merge = review.wait_for_merge
    monkeypatch.setattr(review, 'wait_for_merge', lambda pull: wait_for_merge(pull, clock=lambda: clock[0], sleep=sleep))
    assert review.main() == (0 if scenario == 'appears' else 1)
    assert clock[0] <= 120
    expected = 'success' if scenario == 'appears' else 'failure'
    assert states(driver, WAIT) == states(driver, ARCH) == ['pending', expected]
    text = driver['summary'].read_text()
    if scenario == 'conflict':
        assert clock[0] == 0 and 'conflict' in text and 'dev' in text
    elif scenario == 'missing':
        assert 'incomplete' in text and 'gh workflow run architecture-review.yml --ref dev -f pr=7' in text
    else:
        assert f'Merge commit: {MERGE}' in text


@pytest.mark.parametrize('scenario', ['stale-then-ready', 'stale', 'one-parent', 'three-parents', 'lookup-fails'])
def test_only_the_current_heads_two_parent_merge_is_reviewed(monkeypatch, driver, scenario):
    clock = [0.0]
    new_merge = 'd' * 40
    stale_head = 'e' * 40
    moved_base = 'f' * 40

    def lookup(sha):
        if sha == new_merge:
            parents = [moved_base, HEAD]
        elif scenario == 'lookup-fails':
            raise subprocess.CalledProcessError(1, ['gh'], stderr='gh: Not Found (HTTP 404)')
        elif scenario == 'one-parent':
            parents = [HEAD]
        elif scenario == 'three-parents':
            parents = [BASE, HEAD, stale_head]
        else:
            parents = [BASE, stale_head]
        return {'parents': [{'sha': value} for value in parents]}

    def sleep(delay):
        assert delay > 0
        clock[0] += delay
        if scenario == 'stale-then-ready':
            driver['pull']['merge_commit_sha'] = new_merge

    driver['lookup'] = lookup
    wait_for_merge = review.wait_for_merge
    monkeypatch.setattr(review, 'wait_for_merge', lambda pull: wait_for_merge(pull, clock=lambda: clock[0], sleep=sleep))
    ready = scenario == 'stale-then-ready'
    assert review.main() == int(not ready)
    assert states(driver, WAIT) == states(driver, ARCH) == ['pending', 'success' if ready else 'failure']
    assert f'git/commits/{MERGE}' in driver['requests']
    text = driver['summary'].read_text()
    assert f'Merge commit: {MERGE}' not in text
    if ready:
        assert f'git/commits/{new_merge}' in driver['requests']
        assert 0 < clock[0] < 120 and f'Merge commit: {new_merge}' in text
    else:
        assert clock[0] == 120 and 'Merge commit still unavailable' in text
        assert all('/files?' not in path for path in driver['requests'])


@pytest.mark.parametrize('scenario', ['no-branch-pr', 'superseded-list', 'superseded-detail', 'closed-manual'])
def test_no_resolved_pr_logs_a_reason_and_manual_retry_without_posting(driver, capsys, scenario):
    if scenario != 'closed-manual':
        driver['event'].write_text(json.dumps({'workflow_run': {'event': 'pull_request', 'head_sha': HEAD,
                                   'head_branch': 'change', 'head_repository': {'id': 4, 'owner': {'login': 'fork'}}}}))
        if scenario == 'no-branch-pr':
            driver['pulls'] = []
            reason, pr = 'No open PR for this branch', '<PR-number>'
        else:
            if scenario == 'superseded-detail':
                driver['pulls'] = [copy.deepcopy(driver['pull'])]
            driver['pull']['head']['sha'] = 'e' * 40
            reason, pr = 'superseded', '7'
    else:
        driver['pull']['state'] = 'closed'
        reason, pr = 'PR #7 is closed', '7'
    assert review.main() == 0
    assert not driver['posted']
    for text in (capsys.readouterr().out, driver['summary'].read_text()):
        assert reason in text and f'gh workflow run architecture-review.yml --ref dev -f pr={pr}' in text
