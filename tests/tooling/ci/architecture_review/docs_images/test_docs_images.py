"""Images under docs/ have no GitHub text diff; the review lists path and size and reviews the rest."""

import json
import subprocess

import pytest

from tests.tooling.ci.architecture_review.test_review import SHA, review

IMAGE = 'docs/notes/bell/before-after.png'
BLOB = 'd' * 40
PRODUCT = dict(filename='src/mobe/core/app/a.py', status='modified', additions=1, deletions=1, sha='e' * 40,
               patch='@@ -1 +1 @@\n-old\n+new')
BODY = '\n'.join(['## Architecture', '', '- 模块与公共面：无', '- 边界账本：无', '- 生成物：无', '- 契约影响：无',
                  '- actor turn 等待：无'])
ALIGNED = {'status': 'aligned', 'summary': 'Reviewed.', 'findings': []}


def image(name=IMAGE, **changes):
    return dict(filename=name, status='added', additions=0, deletions=0, sha=BLOB) | changes


def entry(name=IMAGE, **changes):
    return dict(path=name.rpartition('/')[2], type='blob', mode='100644', sha=BLOB, size=86271) | changes


@pytest.fixture
def run(monkeypatch):
    def report(files, entries=(), *, truncated=False, failure=None):
        paths, sent = [], []

        def api(path, *, raw=False, **_):
            paths.append(path)
            if raw:
                return 'trusted policy'
            if path.startswith('git/trees/'):
                if failure:
                    raise failure
                return {'tree': list(entries), 'truncated': truncated}
            raise AssertionError(path)

        def ask(_policy, content, **options):
            sent.append((json.loads(content), options.get('prompt', review.PROMPT)))
            return ALIGNED

        monkeypatch.setattr(review, 'api', api)
        monkeypatch.setattr(review, 'ask', ask)
        monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())
        pull = {'number': 1, 'title': 'example', 'body': BODY, 'base': {'ref': 'dev', 'sha': 'b' * 40},
                'head': {'sha': SHA}}
        return review.report_for(pull, files), sent, paths

    return report


def test_a_docs_only_image_passes_without_the_model_and_is_logged(run, capsys):
    readme = dict(filename='docs/notes/bell/README.md', status='added', additions=1, deletions=0, sha='f' * 40, patch='+text')
    report, sent, paths = run([readme, image()], [entry()])
    assert report is None and sent == []
    assert paths == [f'git/trees/{SHA}:docs/notes/bell']
    assert f'{IMAGE} (86271 bytes)' in capsys.readouterr().out


@pytest.mark.parametrize('declared', [False, True])
def test_the_model_gets_path_and_size_and_reviews_the_rest(run, monkeypatch, declared):
    if declared:
        monkeypatch.setattr(review, 'LIMIT', 10)
    report, [(content, prompt)], paths = run([PRODUCT, image(status='modified')], [entry()])
    assert report == ALIGNED
    assert content['docs_images'] == [{'path': IMAGE, 'status': 'modified', 'size': 86271}]
    assert review.DOCS_IMAGES_NOTICE in prompt
    if declared:
        assert [file['path'] for file in content['files']] == [PRODUCT['filename']]
    else:
        assert content['changes'] == [review.checked_patch(PRODUCT)]
    assert not any(path.startswith(('contents/docs/notes', 'git/blobs')) for path in paths)


@pytest.mark.parametrize(('file', 'size', 'extra'), [
    (image(patch=''), 86271, {}), (image(sha=review.EMPTY_BLOB), 0, {}),
    (image(status='renamed', previous_filename='docs/old.JPG'), 86271, {'previous_path': 'docs/old.JPG'}),
], ids=['empty-patch', 'empty-file', 'rename-inside-docs'])
def test_an_image_is_listed_even_when_its_diff_counts_as_empty(run, monkeypatch, file, size, extra):
    monkeypatch.setattr(review, 'base_blob', lambda *_: file['sha'])
    report, [(content, _prompt)], _paths = run([PRODUCT, file], [entry(sha=file['sha'], size=size)])
    assert report == ALIGNED
    assert content['docs_images'] == [{'path': IMAGE, 'status': file['status'], 'size': size} | extra]
    assert content['changes'] == [review.checked_patch(PRODUCT)]


def test_a_removed_image_has_no_size_and_needs_no_lookup(run, capsys):
    _report, [(content, _prompt)], paths = run([PRODUCT, image(status='removed')])
    assert content['docs_images'] == [{'path': IMAGE, 'status': 'removed', 'size': None}]
    assert not any(path.startswith('git/trees') for path in paths)
    assert f'Image not read: {IMAGE} (removed)' in capsys.readouterr().out


@pytest.mark.parametrize('file', [
    image('gui/logo.png'), image('src/mobe/docs/logo.png'), image('docsx/logo.png'), image('Docs/logo.png'), image('DOCS/a/logo.PNG'),
    image('docs/a.pdf'), image('docs/a.md'), image('docs/a.svg'), image('docs/png'),
    image('gui/logo.png', patch=''), image('docs/a.pdf', patch=''), image('gui/logo.png', status='modified', patch=''),
    image(additions=1), image(status='renamed', previous_filename='gui/logo.png'),
    image(status='renamed', previous_filename='docs/a.pdf'),
], ids=lambda file: f"{file['filename']}-{file['status']}-{file['additions']}-{file.get('patch')}")
def test_every_other_missing_diff_stays_incomplete(run, monkeypatch, file):
    monkeypatch.setattr(review, 'base_blob', lambda *_: None)
    report, sent, _paths = run([PRODUCT, file], [entry(file['filename'])])
    assert report['status'] == 'incomplete' and sent == []
    assert report['findings'] == [f"Missing text diff: {file['filename']}"]


@pytest.mark.parametrize(('entries', 'options'), [
    ([], {}), ([entry(), entry()], {}), ([entry(sha='0' * 40)], {}), ([entry(mode='120000')], {}), ([entry(type='tree')], {}),
    ([entry(size=None)], {}), ([entry(size=True)], {}), ([entry()], {'truncated': True}),
    ([entry()], {'failure': subprocess.CalledProcessError(1, 'gh')}),
], ids=['absent', 'two-entries', 'other-blob', 'symlink', 'tree', 'no-size', 'bool-size', 'truncated', 'api-error'])
def test_an_unconfirmed_image_stays_incomplete(run, entries, options):
    report, sent, _paths = run([PRODUCT, image()], entries, **options)
    assert report['status'] == 'incomplete' and sent == []
    assert report['findings'] == [f'Image size could not be read: {IMAGE}']


@pytest.mark.parametrize(('name', 'folder'), [
    ('docs/a.png', 'docs'), ('docs/UPPER.JPEG', 'docs'), ('docs/a:b/c.png', 'docs/a%3Ab'), ('docs/a b/c.png', 'docs/a%20b'),
    ('docs/图/c.png', 'docs/%E5%9B%BE'), ('docs/a#b?c%d/c.png', 'docs/a%23b%3Fc%25d'),
])
def test_the_folder_is_quoted_in_the_lookup(run, name, folder):
    report, _sent, paths = run([image(name)], [entry(name)])
    assert report is None
    assert paths == [f'git/trees/{SHA}:{folder}']


def test_too_many_images_are_not_cut_silently(run, monkeypatch):
    monkeypatch.setattr(review, 'DOCS_IMAGES_LIMIT', 20)
    report, sent, _paths = run([PRODUCT, image()], [entry()])
    assert report['status'] == 'incomplete' and sent == []
    assert 'image list' in report['summary']
