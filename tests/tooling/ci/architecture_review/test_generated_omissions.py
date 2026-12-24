"""Review input coverage for omitted generated files, using the module boundary ledger."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest


from scripts.ci import architecture_section


ROOT = Path(__file__).resolve().parents[4]
BODY = "## Architecture\n" + "\n".join(f"{key}：无" for key in architecture_section.KEYS)
SPEC = importlib.util.spec_from_file_location('architecture_review_omissions', ROOT / 'scripts/ci/architecture_review.py')
assert SPEC and SPEC.loader
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)
GROUP = "module-boundary-ledger"
LEDGER = "scripts/ci/module-boundary-baseline.json"


PULL = {'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': 'a' * 40}, 'number': 1956,
           'title': 'Prune the module boundary ledger',
           'merge_commit_sha': 'c' * 40, 'body': BODY.replace('生成物：无', f'生成物：{LEDGER} +0 -6')}
SOURCE_PATCH = '+new'
PORT_SOURCE = dict(filename='src/mobe/core/edge/api/ports/node/agent.py', status='modified',
                   additions=1, deletions=0, patch=SOURCE_PATCH)
PRUNED = dict(filename=LEDGER, status='modified', additions=0, deletions=6, patch='-generated content\n' * 6)
NOTICE = ('The required check gate verifies exact reproduction of the files in omitted_generated.files, '
          'so do not flag those files as missing from changes or files.')
ALIGNED = {'status': 'aligned', 'summary': 'Source reviewed.', 'findings': []}


@pytest.fixture
def model_requests(monkeypatch):
    requests = []
    monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())
    monkeypatch.setattr(review, 'api', lambda *_, **__: 'policy')
    monkeypatch.setattr(review, 'changed_reproduction_inputs', lambda _: [])
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixture')

    def respond(request, *, timeout):
        requests.append(json.loads(request.data)['messages'])
        return io.BytesIO(json.dumps({'choices': [{'finish_reason': 'stop',
                                                  'message': {'content': json.dumps(ALIGNED)}}]}).encode())

    monkeypatch.setattr(review, 'urlopen', respond)
    return requests


@pytest.mark.parametrize('declared', [False, True], ids=['changes', 'files'])
def test_review_names_the_reproduced_ledger_in_both_input_modes(model_requests, declared):
    patch = SOURCE_PATCH + 'x' * (review.LIMIT if declared else 0)
    source = PORT_SOURCE | {'patch': patch}
    assert review.report_for(PULL, [source, PRUNED]) == ALIGNED
    [(system, user)] = model_requests
    content = json.loads(user['content'])
    assert content['omitted_generated'] == {'notice': NOTICE, 'files': [
        {'path': LEDGER, 'status': 'modified', 'additions': 0, 'deletions': 6}]}
    assert system['content'].splitlines().count(NOTICE) == 1
    if declared:
        assert content['review'] == review.DECLARED_REVIEW
        assert [file['path'] for file in content['files']] == [source['filename']]
        assert 'changes' not in content
    else:
        assert content['changes'] == [review.checked_patch(source)]
        assert 'files' not in content
    assert 'generated content' not in user['content']


@pytest.mark.parametrize('declared', [False, True], ids=['changes', 'files'])
def test_only_omitted_outputs_are_listed_and_paths_round_trip_as_json(monkeypatch, model_requests, declared):
    added = dict(filename='generated/"新"\n{data}.json', status='added', additions=4, deletions=0)
    removed = dict(filename='generated/removed.json', status='removed', additions=0, deletions=1, patch='-gone')
    renamed = dict(filename='generated/renamed.json', previous_filename='generated/previous.json',
                   status='renamed', additions=1, deletions=0, patch='+edited during rename')
    outputs = [added['filename'], removed['filename'], renamed['filename'], renamed['previous_filename'], LEDGER]
    monkeypatch.setattr(review, 'generated_registry', lambda: {GROUP: {'outputs': outputs,
                                                                      'sources': [PORT_SOURCE['filename']]}})
    source = PORT_SOURCE | {'patch': '+new' + 'x' * (review.LIMIT if declared else 0)}
    visible = [source, removed, renamed]
    assert review.report_for(PULL, [source, added, removed, renamed, PRUNED]) == ALIGNED
    [(_, user)] = model_requests
    content = json.loads(user['content'])
    assert content['omitted_generated']['files'] == [
        {'path': added['filename'], 'status': 'added', 'additions': 4, 'deletions': 0},
        {'path': LEDGER, 'status': 'modified', 'additions': 0, 'deletions': 6},
    ]
    if declared:
        assert [file['path'] for file in content['files']] == [file['filename'] for file in visible]
    else:
        assert content['changes'] == [review.checked_patch(file) for file in visible]


@pytest.mark.parametrize('declared', [False, True], ids=['changes', 'files'])
def test_review_without_omissions_keeps_the_same_model_messages(model_requests, declared):
    patch = SOURCE_PATCH + 'x' * (review.LIMIT if declared else 0)
    source = PORT_SOURCE | {'patch': patch}
    pull = PULL | {'title': '普通改动', 'body': BODY}
    assert review.report_for(pull, [source]) == ALIGNED
    [(system, user)] = model_requests
    change = review.checked_patch(source)
    expected = {'title': pull['title'], 'body': BODY, 'architecture': BODY.removeprefix('## Architecture\n')}
    if declared:
        expected |= {'review': review.DECLARED_REVIEW, 'files': [
            {'path': source['filename'], 'status': 'modified', 'additions': 1, 'deletions': 0,
             'patch_size': len(json.dumps(change, ensure_ascii=False))}]}
    else:
        expected['changes'] = [change]
    policy = '\n'.join(f'{path}\npolicy' for path in review.DOCS)
    assert system['content'] == f'{review.PROMPT}\n{policy}'
    assert 'omitted_generated' not in system['content']
    assert user['content'] == json.dumps(expected, ensure_ascii=False)


@pytest.mark.parametrize('problem', ['missing-source', 'stale'])
def test_unverified_omissions_never_reach_the_model(monkeypatch, model_requests, problem):
    def changed(_merge):
        assert problem != 'missing-source'
        return [review.GENERATED_REGISTRY]

    monkeypatch.setattr(review, 'changed_reproduction_inputs', changed)
    files = [PRUNED] if problem == 'missing-source' else [PORT_SOURCE, PRUNED]
    report = review.report_for(PULL, files)
    assert report['status'] == 'incomplete'
    assert model_requests == []
    if problem == 'missing-source':
        assert report['findings'] == [f'{LEDGER}: no generator or source change in this PR']
    else:
        assert 'outdated trusted reproduction inputs' in report['summary']
        assert 'rebase onto current dev' in report['findings'][0]


@pytest.mark.parametrize('declared', [False, True], ids=['changes', 'files'])
@pytest.mark.parametrize('over_limit', [False, True], ids=['at-limit', 'over-limit'])
def test_many_omissions_are_bounded_without_dropping_any_rows(monkeypatch, model_requests, declared, over_limit):
    entries = [{'path': f'generated/{index:03d}/' + 'a' * 100 + '.json',
                'status': 'added', 'additions': 1, 'deletions': 0} for index in range(45)]
    omitted = {'notice': NOTICE, 'files': entries}
    size = len(json.dumps(omitted, ensure_ascii=False))
    assert size > 8_000
    monkeypatch.setattr(review, 'OMITTED_GENERATED_LIMIT', size - over_limit, raising=False)
    monkeypatch.setattr(review, 'generated_registry', lambda: {GROUP: {'outputs': [entry['path'] for entry in entries],
                                                                      'sources': [PORT_SOURCE['filename']]}})
    generated = [dict(filename=entry['path'], status='added', additions=1, deletions=0) for entry in entries]
    source = PORT_SOURCE | {'patch': '+new' + 'x' * (review.LIMIT if declared else 0)}
    report = review.report_for(PULL, [source, *generated])
    if over_limit:
        assert report['status'] == 'incomplete'
        assert 'manual review' in report['summary']
        assert report['findings'] == [f'Omitted generated file metadata has {size} serialized characters']
        assert model_requests == []
    else:
        assert report == ALIGNED
        [(_, user)] = model_requests
        assert json.loads(user['content'])['omitted_generated'] == omitted


@pytest.mark.parametrize('over_limit', [False, True], ids=['at-limit', 'over-limit'])
def test_a_replayed_pr_lists_omissions_and_measures_them_as_sent(monkeypatch, model_requests, over_limit):
    replay = {'summary': {'residual_paths': []}, 'patches': {PORT_SOURCE['filename']: []}}
    monkeypatch.setattr(review, 'run_replay', lambda *_: replay)
    omitted = {'notice': NOTICE, 'files': [{'path': LEDGER, 'status': 'modified', 'additions': 0, 'deletions': 6}]}
    size = len(json.dumps(omitted, ensure_ascii=False, separators=(',', ':')))
    monkeypatch.setattr(review, 'OMITTED_GENERATED_LIMIT', size - over_limit)
    pull = PULL | {'body': '/architecture-review replay docs/notes/boundary.manifest.json\n\n' + BODY}
    report = review.report_for(pull, [PORT_SOURCE, PRUNED])
    if over_limit:
        assert report['status'] == 'incomplete'
        assert model_requests == []
        return
    assert report == ALIGNED
    [(system, user)] = model_requests
    content = json.loads(user['content'])
    assert content['omitted_generated'] == omitted
    assert content['mechanical'] == {'residual_paths': []}
    assert user['content'] == json.dumps(content, ensure_ascii=False, separators=(',', ':'))
    assert system['content'].splitlines().count(NOTICE) == 1
