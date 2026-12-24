import json

import pytest

from scripts.ci import architecture_review as review


LOCK = {'filename': 'crates/Cargo.lock', 'status': 'modified', 'additions': 100, 'deletions': 80}
ALIGNED = {'status': 'aligned', 'summary': 'Reviewed dependencies.', 'findings': []}
DATA = {'path': 'crates/Cargo.lock', 'kind': 'cargo',
        'columns': {'added': ['name', 'version'], 'removed': ['name', 'version'],
                    'changed': ['name', 'versions removed', 'versions added']},
        'added': [['new', '1.0.0']], 'removed': [], 'changed': [],
        'local': {'added': [], 'removed': [], 'changed': []}}


def test_patchless_lock_data_reaches_the_model_after_actor_publication(monkeypatch, pull):
    events = []

    def parse(file, current, _sources):
        assert file == LOCK and current == pull
        events.append('dependency parse')
        return DATA

    def ask(_policy, content, **kwargs):
        events.append('model')
        payload = json.loads(content)
        assert payload['dependency_changes'] == [DATA]
        assert kwargs == {'prompt': review.PROMPT + '\n' + review.DEPENDENCY_CHANGES_NOTICE}
        return ALIGNED

    monkeypatch.setattr(review, 'dependency_change', parse)
    monkeypatch.setattr(review, 'ask', ask)
    report = review.report_for(pull, [LOCK], actor_done=lambda _verdict: events.append('actor published'))

    assert report == ALIGNED
    assert events == ['actor published', 'dependency parse', 'model']
    assert 'untrusted' in review.DEPENDENCY_CHANGES_NOTICE
    assert 'do not flag those files as missing' in review.DEPENDENCY_CHANGES_NOTICE


def test_a_complete_lock_patch_does_not_invoke_the_blob_parser(monkeypatch, pull):
    complete = LOCK | {'additions': 1, 'deletions': 1, 'patch': '@@ -1 +1 @@\n-old\n+new'}
    monkeypatch.setattr(review, 'dependency_change', lambda *_: pytest.fail('complete patch was reparsed'))
    assert review.report_for(pull, [complete]) is None


@pytest.mark.parametrize('status', ['added', 'removed', 'renamed'])
def test_non_modified_lock_files_remain_incomplete(monkeypatch, pull, status):
    file = LOCK | {'status': status}
    if status == 'renamed':
        file['previous_filename'] = 'crates/Old.lock'
    monkeypatch.setattr(review.actor_check, 'Objects', lambda *_: pytest.fail('wrong status opened git objects'))
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('incomplete input reached the model'))
    report = review.report_for(pull, [file])
    assert report['status'] == 'incomplete'
    assert report['findings'] == [f'Missing text diff: {LOCK["filename"]}']


def test_an_unlisted_patchless_file_still_blocks_a_review_with_a_lock_change(monkeypatch, pull):
    other = {'filename': 'assets/large.bin', 'status': 'modified', 'additions': 1000, 'deletions': 1000}
    monkeypatch.setattr(review, 'dependency_change',
                        lambda file, *_: DATA if file['filename'] == LOCK['filename'] else None)
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('unlisted file reached the model'))
    report = review.report_for(pull, [LOCK, other])
    assert report['status'] == 'incomplete'
    assert report['findings'] == ['Missing text diff: assets/large.bin']


def test_dependency_data_over_the_size_limit_is_incomplete_and_never_truncated(monkeypatch, pull):
    monkeypatch.setattr(review, 'DEPENDENCY_CHANGES_LIMIT', 10)
    monkeypatch.setattr(review, 'dependency_change', lambda *_: DATA)
    monkeypatch.setattr(review, 'ask', lambda *_: pytest.fail('oversized dependency data reached the model'))
    report = review.report_for(pull, [LOCK])
    assert report['status'] == 'incomplete'
    assert 'serialized characters' in report['findings'][0]


def test_declared_mode_keeps_patchless_lock_counts_and_metadata(monkeypatch, pull):
    product = {'filename': 'src/mobe/core/app/example.py', 'status': 'modified', 'additions': 1, 'deletions': 1,
               'patch': '@@ -1 +1 @@\n-old\n+new'}
    seen = []
    monkeypatch.setattr(review, 'LIMIT', 1)
    monkeypatch.setattr(review, 'dependency_change', lambda *_: DATA)

    def ask(_policy, content, **_kwargs):
        seen.append(json.loads(content))
        return ALIGNED

    monkeypatch.setattr(review, 'ask', ask)
    assert review.report_for(pull, [LOCK, product]) == ALIGNED
    [content] = seen
    assert content['files'][0] == {'path': LOCK['filename'], 'status': 'modified',
                                   'additions': 100, 'deletions': 80, 'patch_size': 0}
    assert content['files'][1]['patch_size'] > 0
    assert content['dependency_changes'] == [DATA]


def test_without_dependency_data_the_prompt_is_unchanged(monkeypatch, pull):
    product = {'filename': 'src/mobe/core/app/example.py', 'status': 'modified', 'additions': 1, 'deletions': 0,
               'patch': '+new'}
    seen = []

    def ask(_policy, _content, **kwargs):
        seen.append(kwargs)
        return ALIGNED

    monkeypatch.setattr(review, 'ask', ask)
    assert review.report_for(pull, [product]) == ALIGNED
    assert seen == [{}]
