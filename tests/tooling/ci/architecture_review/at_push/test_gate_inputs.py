import base64
import subprocess

import pytest

from scripts.ci import architecture_review as review
from tests.tooling.ci.actor_turn_waits import fixture_tree as tree
from tests.tooling.ci.actor_turn_waits.test_trigger import FakeObjects, FULL_LEDGER, TOUCH, TOUCHED_HELPERS

HEAD, BASE, MERGE = 'a' * 40, 'b' * 40, 'c' * 40
BODY = '## Architecture\n' + '\n'.join(f'{key}：无' for key in review.architecture_section.KEYS)
PULL = {'base': {'ref': 'dev', 'sha': BASE}, 'head': {'sha': HEAD}, 'merge_commit_sha': MERGE,
        'number': 1, 'title': 'Example', 'body': BODY}
ALIGNED = {'status': 'aligned', 'summary': 'Reviewed.', 'findings': []}
SOURCE = {'filename': 'src/mobe/core/edge/api/request_catalog/example.py', 'status': 'modified',
          'additions': 1, 'deletions': 0, 'patch': '+new'}
GENERATED = {'filename': 'contract/daemon-request/openapi.json', 'status': 'modified', 'additions': 10, 'deletions': 5}


@pytest.fixture
def gate(monkeypatch):
    changed = {}
    root = review.ROOT
    full_tree = {**tree.SOURCES, 'src/mobe/fix/helpers.py': TOUCHED_HELPERS}
    objects = FakeObjects({BASE: (tree.SOURCES, FULL_LEDGER), HEAD: (full_tree, FULL_LEDGER),
                           MERGE: (full_tree, FULL_LEDGER)})

    def api(path, *, raw=False, **_):
        assert not path.startswith('actions/'), 'review queried the gate run'
        if path == f'git/commits/{MERGE}':
            return {'parents': [{'sha': BASE}, {'sha': HEAD}]}
        if raw:
            return 'policy'
        name, ref = path.removeprefix('contents/').split('?ref=')
        blob = (root / name).read_bytes()
        if ref == MERGE:
            blob = changed.get(name, blob)
        if blob is None:
            raise subprocess.CalledProcessError(1, ['gh'], stderr='gh: Not Found (HTTP 404)')
        return {'sha': review.blob_id(blob), 'content': base64.b64encode(blob).decode()}

    monkeypatch.setenv('GITHUB_REPOSITORY', 'example/demo')
    monkeypatch.setattr(review.actor_check, 'Objects', lambda *_: objects)
    monkeypatch.setattr(review, 'api', api)
    return changed


def test_a_touched_actor_pr_can_pass_before_gate_finishes(gate):
    verdict = review.actor_turn(PULL, [TOUCH], [])
    assert verdict.status() == ('success', 'touched; ledger and scan passed; guard enforced by gate')


def test_a_generated_pr_can_reach_the_model_before_gate_finishes(monkeypatch, gate):
    monkeypatch.setattr(review, 'ask', lambda *_args, **_kwargs: ALIGNED)
    assert review.report_for(PULL, [SOURCE, GENERATED]) == ALIGNED


@pytest.mark.parametrize('changed_input', [review.GATE_WORKFLOW, 'tests/support/turn_guard/plugin.py'])
def test_a_changed_guard_step_or_script_blocks_the_actor_verdict(gate, changed_input):
    original = (review.ROOT / changed_input).read_bytes()
    gate[changed_input] = (original.replace(b'Actor turn guard', b'Changed guard step')
                           if changed_input == review.GATE_WORKFLOW else original + b'\n')
    verdict = review.actor_turn(PULL, [TOUCH], [])
    assert verdict.status()[0] == 'failure'
    assert changed_input in ' '.join(verdict.problems) or 'pytest: protected job changed' in ' '.join(verdict.problems)


@pytest.mark.parametrize('status', ['removed', 'renamed'])
@pytest.mark.parametrize('actor_touched', [False, True])
def test_missing_gate_path_blocks_the_actor_verdict(gate, status, actor_touched):
    gate[review.GATE_WORKFLOW] = None
    change = {'filename': review.GATE_WORKFLOW, 'status': status}
    if status == 'renamed':
        change.update(filename='docs/gate.yml', previous_filename=review.GATE_WORKFLOW)
    verdict = review.actor_turn(PULL, [change, TOUCH] if actor_touched else [change], [])
    assert verdict.touched
    assert verdict.status()[0] == 'failure'
    assert any('fail closed' in finding for finding in verdict.problems)


@pytest.mark.parametrize('changed_input', [review.GATE_WORKFLOW, 'scripts/ci/architecture_review.py'])
def test_a_changed_reproduction_step_or_script_blocks_the_model(monkeypatch, gate, changed_input):
    original = (review.ROOT / changed_input).read_bytes()
    gate[changed_input] = (original.replace(b'Verify generated architecture review inputs', b'Changed generation step')
                           if changed_input == review.GATE_WORKFLOW else original + b'\n')
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('model reviewed unverified trust inputs'))
    report = review.report_for(PULL, [SOURCE, GENERATED])
    assert report['status'] == 'incomplete'
    assert report['findings']


@pytest.mark.parametrize('actor_touched', [False, True])
def test_a_stacked_pr_cannot_claim_a_required_gate(monkeypatch, gate, actor_touched):
    pull = PULL | {'base': PULL['base'] | {'ref': 'feat/stack'}}
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('stack with no gate got a model verdict'))
    files = [TOUCH | {'additions': 2, 'deletions': 1}] if actor_touched else [SOURCE, GENERATED]
    report = review.report_for(pull, files)
    assert 'no required gate runs for this base' in (report['summary'] + ' '.join(report['findings']))
