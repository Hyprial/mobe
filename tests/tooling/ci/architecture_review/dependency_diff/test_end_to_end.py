import json
import subprocess

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_actor as actor


REGISTRY = 'registry+https://github.com/rust-lang/crates.io-index'
LOCK = 'crates/Cargo.lock'
ALIGNED = {'status': 'aligned', 'summary': 'New crate is justified.', 'findings': []}
WORKSPACE = {
    'crates/Cargo.toml': '[workspace]\nmembers = ["app"]\n',
    'crates/app/Cargo.toml': '[package]\nname = "local-app"\nversion = "0.1.0"\n',
}


def crate(name, version):
    return f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = "{REGISTRY}"\nchecksum = "{"1" * 64}"\n'


def test_end_to_end_patchless_lock_file_reaches_the_model_from_real_git_objects(repository, tmp_path, monkeypatch):
    """The whole report_for path with real git objects: no GitHub write, one structured field, one notice."""
    repository.commit(WORKSPACE | {LOCK: crate('alpha', '1.0.0')}, 'merge base')
    repository.git('checkout', '-b', 'head')
    repository.commit({LOCK: crate('alpha', '1.0.0') + crate('beta', '2.0.0')}, 'head')
    head, merge_base = repository.git('rev-parse', 'HEAD'), repository.git('rev-parse', 'main')
    repository.git('checkout', 'main')
    base = repository.commit({LOCK: crate('alpha', '2.0.0')}, 'newer base tip')
    assert repository.git('merge-base', base, head) == merge_base
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    subprocess.run(['git', 'init'], cwd=trusted, capture_output=True, check=True)
    objects = actor.Objects(trusted, str(repository.root))
    objects.fetch([base, head])
    monkeypatch.setattr(review.actor_check, 'Objects', lambda *_: objects)
    compare_reads = []
    real_api = review.api
    assert objects.git('cat-file', '-e', f'{merge_base}^{{commit}}').returncode != 0

    def api(path, **kwargs):
        if not kwargs.get('raw'):
            compare_reads.append(path)
            assert path == f'compare/{base}...{head}?per_page=1', 'unexpected GitHub API call'
            return {'merge_base_commit': {'sha': merge_base}}
        return real_api(path, **kwargs)

    seen = []

    def ask(_policy, content, **kwargs):
        seen.append((json.loads(content), kwargs))
        return ALIGNED

    monkeypatch.setattr(review, 'api', api)
    monkeypatch.setattr(review, 'ask', ask)
    pull = {'base': {'ref': 'dev', 'sha': base}, 'head': {'sha': head}, 'merge_commit_sha': 'c' * 40, 'number': 1,
            'title': 'Dependencies',
            'body': '## Architecture\n' + '\n'.join(f'- {key}：无' for key in review.architecture_section.KEYS)}
    patchless = {'filename': LOCK, 'status': 'modified', 'additions': 4, 'deletions': 0}

    assert review.report_for(pull, [patchless]) == ALIGNED

    [(content, kwargs)] = seen
    assert compare_reads == [f'compare/{base}...{head}?per_page=1']
    assert content['changes'] == []
    assert content['dependency_changes'] == [{
        'path': LOCK,
        'kind': 'cargo',
        'columns': {'added': ['name', 'version'], 'removed': ['name', 'version'],
                    'changed': ['name', 'versions removed', 'versions added'],
                    'relinked': ['name', 'version kept, other dependencies']},
        'added': [['beta', '2.0.0']],
        'removed': [],
        'changed': [],
        'local': {'added': [], 'removed': [], 'changed': []},
        'relinked': [],
        'format_changed': None,
    }]
    assert kwargs == {'prompt': review.PROMPT + '\n' + review.DEPENDENCY_CHANGES_NOTICE}
