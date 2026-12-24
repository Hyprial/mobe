from pathlib import Path
import subprocess

import pytest

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_actor as actor


class Repository:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')

    def git(self, *args):
        result = subprocess.run(['git', *args], cwd=self.root, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def write(self, files):
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    def commit(self, files, message):
        self.write(files)
        self.git('add', '--all')
        self.git('commit', '-m', message)
        return self.git('rev-parse', 'HEAD')


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A disposable remote; fetches from it are shallow, as in the review job, also outside GitHub Actions."""
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    return Repository(tmp_path / 'remote')


@pytest.fixture
def fetched_objects(repository, tmp_path):
    def fetch(base, head):
        trusted = tmp_path / 'trusted'
        trusted.mkdir()
        subprocess.run(['git', 'init'], cwd=trusted, capture_output=True, check=True)
        objects = actor.Objects(trusted, str(repository.root))
        objects.fetch([base, head])
        return objects

    return fetch


@pytest.fixture(autouse=True)
def no_external_review_writes(monkeypatch):
    monkeypatch.setenv('GITHUB_REPOSITORY', 'example/demo')
    monkeypatch.setattr(review, 'actor_turn', lambda *_: review.actor_check.Verdict())
    monkeypatch.setattr(review, 'publish', lambda *_args, **_kwargs: pytest.fail('unexpected GitHub write'))

    def api(_path, *, raw=False, **_kwargs):
        if raw:
            return 'trusted policy'
        pytest.fail('unexpected GitHub API call')

    monkeypatch.setattr(review, 'api', api)


@pytest.fixture
def pull():
    architecture = '\n'.join(f'- {key}：无' for key in ('模块与公共面', '边界账本', '生成物', '契约影响', 'actor turn 等待'))
    return {'base': {'ref': 'dev', 'sha': 'b' * 40}, 'head': {'sha': 'a' * 40},
            'merge_commit_sha': 'c' * 40, 'number': 1, 'title': 'Dependencies',
            'body': f'Submitted-by: agent:test\n\n## Architecture\n{architecture}\n'}
