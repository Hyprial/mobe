"""The application port ledger is a declared generated output (decision 2026-12-20, #1357).

Like the module boundary ledger, `scripts/ci/application-port-baseline.json` only shrinks and is
written by its gate's prune-only mode from the exact PR base. Declared, a verified prune leaves the
handwritten budget; the PR gate reproduces it, and a hand edit (an added row, a kept stale row, a
ledger change without a source change) does not reproduce.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


from scripts.ci import architecture_section


ROOT = Path(__file__).resolve().parents[4]
BODY = "## Architecture\n" + "\n".join(f"{key}：无" for key in architecture_section.KEYS)
SPEC = importlib.util.spec_from_file_location('architecture_review_port_ledger', ROOT / 'scripts/ci/architecture_review.py')
assert SPEC and SPEC.loader
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)
GATE_SPEC = importlib.util.spec_from_file_location('application_port_ledger_gate', ROOT / 'scripts/ci/check_application_port.py')
assert GATE_SPEC and GATE_SPEC.loader
port_gate = importlib.util.module_from_spec(GATE_SPEC)
sys.modules[GATE_SPEC.name] = port_gate
GATE_SPEC.loader.exec_module(port_gate)

GROUP = 'application-port-ledger'
LEDGER = 'scripts/ci/application-port-baseline.json'
GATE = 'scripts/ci/check_application_port.py'
REGENERATE = ('uv', 'run', '--locked', '--no-sync', 'python', '-I', GATE,
              '--write-pruned-baseline', '--base-ref', '{base}')
REVIEW_SCRIPTS = ('architecture_review.py', 'architecture_section.py', 'architecture-review-generated.json',
                  'architecture_review_actor.py', 'actor_turn_waits.py', 'actor_turn_waits_ast.py',
                  'check_module_boundaries.py', 'module_boundaries_legacy.py', 'module_boundaries_mrules.py',
                  'module_boundaries_rules.py', 'module_boundaries_scan.py', 'check_application_port.py')
HANDLER = 'src/mobe/core/edge/api/request_catalog/probe.py'
REPRODUCED = f'{GROUP}: reproduced {LEDGER}'
NOT_REPRODUCED = f'Generated files do not reproduce: {LEDGER}'


def test_registry_declares_the_port_ledger_and_its_gate():
    assert review.generated_registry()[GROUP] == {'outputs': [LEDGER],
                                                  'sources': ['src/mobe/core/edge/api/', GATE]}
    assert review.REGENERATE[GROUP] == REGENERATE


def clean_environment(path):
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    environment['PATH'] = f'{path}{os.pathsep}{environment.get("PATH", "")}'
    return environment


class Repository:
    """A git repository with the real review and port gate scripts and a synthetic edge handler."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git('init', '-q')
        for name in REVIEW_SCRIPTS:
            target = root / 'scripts/ci' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / 'scripts/ci' / name, target)
        self.handler('_alpha', '_beta', '_gamma')
        seeded = port_gate.Counter({key: count for key, count in port_gate.scan(root).items() if key[2] != 'dynamic'})
        (root / LEDGER).write_text(port_gate.render(seeded), encoding='utf-8')
        assert len(seeded) == 3
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=Ledger Fixture',
                                        '-c', 'user.email=fixture@example.invalid', *args], text=True,
                                       env={k: v for k, v in os.environ.items() if not k.startswith('GIT_')}).strip()

    def handler(self, *names):
        target = self.root / HANDLER
        target.parent.mkdir(parents=True, exist_ok=True)
        body = ''.join(f'    app.{name}()\n' for name in names) or '    return None\n'
        target.write_text(f'def handle(app):\n{body}', encoding='utf-8')

    def rows(self):
        return json.loads((self.root / LEDGER).read_text(encoding='utf-8'))

    def commit(self):
        self.git('add', '.')
        self.git('commit', '--no-verify', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')


def edit(repository, problem):
    ledger = repository.root / LEDGER
    rows = port_gate.load_ledger(ledger)
    if problem == 'ledger-only':
        del rows[(HANDLER, '_beta', 'attribute')]
    elif problem == 'stale-row-kept':
        repository.handler('_alpha')
        del rows[(HANDLER, '_gamma', 'attribute')]
    else:
        repository.handler('_alpha', '_gamma')
        del rows[(HANDLER, '_beta', 'attribute')]
        if problem == 'added-row':
            rows[(HANDLER, '_delta', 'attribute')] = 1
    ledger.write_text(port_gate.render(rows), encoding='utf-8')


@pytest.mark.parametrize('problem', ['prune', 'added-row', 'stale-row-kept', 'ledger-only'])
def test_check_generated_reproduces_only_a_port_ledger_prune(tmp_path, problem):
    repository = Repository(tmp_path / 'repo')
    edit(repository, problem)
    committed = (repository.root / LEDGER).read_bytes()
    repository.commit()
    shim = tmp_path / 'bin' / 'uv'
    shim.parent.mkdir()
    shim.write_text('#!/bin/sh\n[ "$1 $2 $3 $4" = "run --locked --no-sync python" ] || '
                    '{ echo "unexpected uv command: $*" >&2; exit 97; }\n'
                    f'shift 4\nexec "{sys.executable}" "$@"\n', encoding='utf-8')
    shim.chmod(0o755)
    result = subprocess.run([sys.executable, '-I', 'scripts/ci/architecture_review.py', '--check-generated', repository.base],
                            cwd=repository.root, env=clean_environment(shim.parent), capture_output=True, text=True,
                            timeout=300)
    assert 'unexpected uv command' not in result.stderr
    if problem == 'prune':
        assert result.returncode == 0, result.stderr
        assert REPRODUCED in result.stdout
        assert (repository.root / LEDGER).read_bytes() == committed
        assert '_beta' not in committed.decode() and '_gamma' in committed.decode()
        return
    assert result.returncode != 0
    assert REPRODUCED not in result.stdout
    expected = {'added-row': NOT_REPRODUCED, 'stale-row-kept': NOT_REPRODUCED,
                'ledger-only': f'{GROUP}: generated changes require a generator or source change'}[problem]
    assert expected in result.stderr, result.stderr


PR_1956 = {'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': 'a' * 40}, 'number': 1956,
           'title': 'Prune the application port ledger',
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
def test_pr_1956_names_the_reproduced_ledger_in_both_input_modes(model_requests, declared):
    patch = SOURCE_PATCH + 'x' * (review.LIMIT if declared else 0)
    source = PORT_SOURCE | {'patch': patch}
    assert review.report_for(PR_1956, [source, PRUNED]) == ALIGNED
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
    assert review.report_for(PR_1956, [source, added, removed, renamed, PRUNED]) == ALIGNED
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
    pull = PR_1956 | {'title': '普通改动', 'body': BODY}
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
    report = review.report_for(PR_1956, files)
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
    report = review.report_for(PR_1956, [source, *generated])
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
    pull = PR_1956 | {'body': '/architecture-review replay docs/notes/port.manifest.json\n\n' + BODY}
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
