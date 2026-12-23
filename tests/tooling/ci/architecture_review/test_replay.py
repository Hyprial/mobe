import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[4]
MANIFEST = 'scripts/refactor/review.json'
OLD = 'src/mobe/core/old.py'
NEW = 'src/mobe/core/new.py'
INTERFACE = 'src/mobe/core/interface.py'
SOURCE = 'def public():\n    return "large moved body"\n'
IMPORT = 'from mobe.core.old import public\n\n__all__ = ["public"]\n'


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.PIPE).decode().strip()


def commit(repo, files, *, delete=()):
    for name in delete:
        (repo / name).unlink()
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding='utf-8')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-qm', 'fixture')
    return git(repo, 'rev-parse', 'HEAD')


@pytest.fixture
def fixture(tmp_path):
    repo = tmp_path / 'source'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'dev')
    git(repo, 'config', 'user.name', 'Fixture')
    git(repo, 'config', 'user.email', 'fixture@example.invalid')
    base = commit(repo, {OLD: SOURCE, INTERFACE: IMPORT})
    manifest = {'schema_version': 1, 'baseline_commit': base, 'rules': [
        {'rule_id': 'move', 'kind': 'layout_move', 'stage': 'S1', 'status': 'approved',
         'expected_matches': 1, 'reason': 'Relocate the implementation.',
         'moves': [{'from': OLD, 'to': NEW, 'from_sha256': hashlib.sha256(SOURCE.encode()).hexdigest()}]},
        {'rule_id': 'import', 'kind': 'import_module', 'stage': 'S3', 'status': 'approved',
         'expected_matches': 1, 'reason': 'Update the public provider.',
         'old_module': 'mobe.core.old', 'new_module': 'mobe.core.new'},
    ]}
    return repo, base, manifest


def candidate(fixture, *, manual='', problem=None):
    repo, base, manifest = fixture
    if problem == 'wrong-base':
        manifest['baseline_commit'] = 'f' * 40
    if problem == 'arbitrary-text':
        manifest['rules'][0]['reference_updates'] = [{'source_path': INTERFACE, 'format': 'text',
            'operations': [{'op': 'text_span', 'old': IMPORT, 'new': manual}]}]
    consumer = IMPORT if problem == 'omitted-output' else IMPORT.replace('.old', '.new') + manual
    head = commit(repo, {NEW: SOURCE, INTERFACE: consumer, MANIFEST: json.dumps(manifest)}, delete=(OLD,))
    tree = git(repo, 'rev-parse', 'HEAD^{tree}')
    merge = git(repo, 'commit-tree', tree, '-p', base, '-p', head, '-m', 'merge fixture')
    return repo, {'base': base, 'head': head, 'merge': merge, 'manifest': MANIFEST,
                  'files': [{'filename': MANIFEST}, {'filename': NEW, 'previous_filename': OLD}, {'filename': INTERFACE}]}


@pytest.mark.parametrize('manual', ['', 'HANDWRITTEN = True\n'])
def test_exact_replay_and_same_file_residual(fixture, manual):
    from scripts.ci.architecture_review_replay import replay

    repo, request = candidate(fixture, manual=manual)
    result = replay(repo, request)
    assert result['patches'][NEW] == []
    residual, summary = result['patches'][INTERFACE], result['summary']
    assert summary['symbol_mappings'] == [{'from': 'mobe.core.old.public', 'to': 'mobe.core.new.public'}]
    assert summary['import_rewrites'] == [{'from': 'mobe.core.old', 'to': 'mobe.core.new', 'matches': 1}]
    assert summary['module_boundaries']
    assert summary['public_surface']
    assert 'large moved body' not in json.dumps(result)
    if manual:
        assert len(residual) == 1 and '+HANDWRITTEN = True' in residual[0]
        assert '-from mobe.core.old' not in residual[0]
        assert summary['residual_paths'] == [INTERFACE]
    else:
        assert residual == []
        assert summary['residual_paths'] == []


@pytest.mark.parametrize('mode', ['ci', 'missing-merge', 'missing-parent', 'local'])
def test_worker_fetches_pinned_data_and_runs_in_isolated_python(fixture, tmp_path, mode):
    repo, base, _ = fixture
    worker = tmp_path / 'worker'
    if mode != 'local':
        git(tmp_path, 'clone', '--no-checkout', repo.as_uri(), str(worker))
    repo, request = candidate(fixture)
    merge = request['merge']
    git(repo, 'update-ref', 'refs/heads/review-fixture', merge)
    if mode == 'local':
        git(tmp_path, 'clone', '--no-checkout', repo.as_uri(), str(worker))
        git(worker, 'remote', 'set-url', 'origin', (tmp_path / 'unreachable').as_uri())
    elif mode == 'missing-parent':
        raw = subprocess.check_output(['git', '-C', str(repo), 'cat-file', 'commit', merge])
        written = subprocess.check_output(['git', '-C', str(worker), 'hash-object', '-t', 'commit', '-w', '--stdin'], input=raw)
        assert written.decode().strip() == merge
        with pytest.raises(subprocess.CalledProcessError):
            git(worker, 'cat-file', '-e', request['head'])
    else:
        with pytest.raises(subprocess.CalledProcessError):
            git(worker, 'cat-file', '-e', merge)
    count = int(git(worker, 'rev-list', '--count', 'origin/dev'))
    assert git(worker, 'cat-file', '-t', base) == 'commit'
    ci = worker / 'scripts/ci'
    ci.mkdir(parents=True)
    for script in ('architecture_review_replay.py', 'architecture_review_structure.py'):
        shutil.copyfile(ROOT / 'scripts/ci' / script, ci / script)
    shutil.copytree(ROOT / 'scripts/refactor', worker / 'scripts/refactor',
                    ignore=shutil.ignore_patterns('.venv', '__pycache__', 'preview'))
    trace = tmp_path / 'trace'
    env = dict(os.environ, GITHUB_ACTIONS='true' if mode == 'ci' else 'false', GIT_TRACE=str(trace))
    proc = subprocess.run([sys.executable, '-I', str(ci / 'architecture_review_replay.py')], env=env,
                          input=json.dumps(request), text=True, capture_output=True, check=True)
    if mode != 'ci':
        assert not (worker / '.git/shallow').exists()
        assert int(git(worker, 'rev-list', '--count', 'origin/dev')) >= count
    result = json.loads(proc.stdout)
    assert result.get('patches') == {NEW: [], INTERFACE: []}, result
    assert not (worker / 'src').exists()
    fetches = [line.split('built-in: git fetch ', 1)[1].split() for line in trace.read_text().splitlines()
               if 'built-in: git fetch ' in line]
    if mode == 'ci':
        assert fetches == [['--no-tags', '--no-recurse-submodules', '--depth=2', 'origin', merge]]
    else:
        assert len(fetches) == (0 if mode == 'local' else 1)
    if mode != 'local':
        assert git(worker, 'rev-parse', 'FETCH_HEAD') == merge


@pytest.mark.parametrize('problem', ['wrong-base', 'wrong-merge', 'arbitrary-text', 'omitted-output'])
def test_invalid_replay_cannot_exempt_changes(fixture, problem):
    from scripts.ci.architecture_review_replay import replay

    repo, request = candidate(fixture, problem=problem)
    if problem == 'wrong-merge':
        request['merge'] = request['head']
    if problem == 'omitted-output':
        request['files'].pop()
    with pytest.raises(ValueError):
        replay(repo, request)


def test_replay_cannot_override_protected_scope_with_a_worm_pin(fixture):
    from scripts.ci.architecture_review_structure import validate_replay

    _, base, manifest = fixture
    manifest['rules'][0]['moves'] = [{'from': '.github/workflows/gate.yml', 'to': 'docs/notes/gate.yml',
                                     'worm': True, 'sha256': 'a' * 64}]
    with pytest.raises(ValueError, match='unsupported|Unsupported'):
        validate_replay(manifest, base)


@pytest.mark.parametrize('oversized_summary', [False, True])
def test_report_reviews_summary_and_counts_only_handwritten_patches(monkeypatch, oversized_summary):
    spec = importlib.util.spec_from_file_location('architecture_review', ROOT / 'scripts/ci/architecture_review.py')
    assert spec and spec.loader
    review = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(review)
    pull = {'title': 'Move', 'body': f'/architecture-review replay {MANIFEST}',
            'base': {'ref': 'feat/lower-layer', 'sha': 'a' * 40}, 'head': {'sha': 'b' * 40},
            'merge_commit_sha': 'c' * 40}
    moved = {'filename': NEW, 'previous_filename': OLD, 'status': 'renamed', 'additions': 9000, 'deletions': 9000}
    handmade = {'filename': 'docs/changed.md', 'status': 'modified', 'additions': 1, 'deletions': 0, 'patch': '+manual'}
    aligned = {'status': 'aligned', 'summary': 'Reviewed replay and residual.', 'findings': []}
    structure = {'symbol_mappings': [{'from': OLD, 'to': NEW}] * (3000 if oversized_summary else 1),
                 'member_renames': [{'class': 'mobe.core.old.App', 'from': '_x', 'to': 'x', 'matches': 2}],
                 'residual_paths': []}

    def run_replay(path, pr, files):
        assert (path, pr, files) == (MANIFEST, pull, [moved, handmade])
        return {'patches': {NEW: []}, 'summary': structure}

    def ask(_policy, content):
        assert not oversized_summary
        payload = json.loads(content)
        assert payload['mechanical']['symbol_mappings'] == structure['symbol_mappings']
        assert payload['mechanical']['member_renames'] == structure['member_renames']
        assert payload['mechanical']['residual_paths'] == [handmade['filename']]
        assert payload['changes'] == [review.checked_patch(handmade)]
        return aligned

    def actor_turn(pr, files, mappings):
        assert (pr, files, mappings) == (pull, [moved, handmade], structure['symbol_mappings'])
        return review.actor_check.Verdict()

    monkeypatch.setattr(review, 'run_replay', run_replay, raising=False)
    monkeypatch.setattr(review, 'actor_turn', actor_turn)
    monkeypatch.setattr(review, 'ask', ask)
    monkeypatch.setattr(review, 'LIMIT', 100)
    body = '## Architecture\n' + '\n'.join(f'{key}：无' for key in review.architecture_section.KEYS)
    pull['body'] += '\n\n' + body
    report = review.report_for(pull, [moved, handmade])
    if oversized_summary:
        assert report['status'] == 'incomplete'
        assert 'summary' in report['summary'].lower()
    else:
        assert report == aligned


def test_validate_replay_member_rename_accepts_good_and_rejects_bad():
    from scripts.ci.architecture_review_structure import validate_replay

    base = 'a' * 40

    def make_manifest(**overrides):
        rule = {
            'rule_id': 'rename.op',
            'kind': 'member_rename',
            'stage': 'S1',
            'status': 'approved',
            'expected_matches': 2,
            'reason': 'expose application port method',
            'class_path': 'src/mobe/core/app.py',
            'class_name': 'App',
            'old_name': '_op',
            'new_name': 'op',
            'paths': ['src/mobe/core/app.py', 'tests/test_app.py'],
        }
        rule.update(overrides)
        return {'schema_version': 1, 'baseline_commit': base, 'rules': [rule]}

    assert validate_replay(make_manifest(), base) == ['S1']

    bad_cases = [
        {'extra': 'nope'},
        {'class_name': '1bad'},
        {'old_name': 'a.b'},
        {'new_name': 'a-b'},
        {'new_name': '_op'},
        {'class_path': '../escape.py'},
        {'class_path': '/abs/app.py'},
        {'class_path': 'src/mobe/core/app.txt'},
        {'paths': ['../escape.py']},
        {'paths': ['tests/notes.txt']},
        {'paths': []},
        {'paths': ['tests/a.py', 'tests/a.py']},
        {'paths': [f'tests/t_{i}.py' for i in range(501)]},
    ]
    for overrides in bad_cases:
        with pytest.raises(ValueError):
            validate_replay(make_manifest(**overrides), base)


def test_replay_member_rename_summary_and_residual(tmp_path):
    from scripts.ci.architecture_review_replay import replay

    git(tmp_path, 'init', '-q')
    git(tmp_path, 'config', 'user.name', 'Fixture')
    git(tmp_path, 'config', 'user.email', 'fixture@example.invalid')
    app_before = (
        'class App:\n'
        '    def _op(self):\n'
        '        """Doc mentions _op."""\n'
        '        return 1\n'
    )
    test_before = (
        'def run(app):\n'
        '    return app._op(), getattr(app, "_op")\n'
    )
    base = commit(tmp_path, {'src/mobe/core/app.py': app_before, 'tests/test_app.py': test_before})
    manifest = {
        'schema_version': 1,
        'baseline_commit': base,
        'rules': [
            {
                'rule_id': 'rename.op',
                'kind': 'member_rename',
                'stage': 'S1',
                'status': 'approved',
                'expected_matches': 3,
                'reason': 'expose port method',
                'class_path': 'src/mobe/core/app.py',
                'class_name': 'App',
                'old_name': '_op',
                'new_name': 'op',
                'paths': ['src/mobe/core/app.py', 'tests/test_app.py'],
            }
        ],
    }
    app_after = app_before.replace('def _op(self):', 'def op(self):').replace(
        'Doc mentions _op.', 'Doc mentions op.'
    )
    test_after = test_before.replace('app._op()', 'app.op()').replace('"_op"', '"op"')
    head = commit(
        tmp_path,
        {
            'src/mobe/core/app.py': app_after,
            'tests/test_app.py': test_after,
            MANIFEST: json.dumps(manifest),
        },
    )
    tree = git(tmp_path, 'rev-parse', 'HEAD^{tree}')
    merge = git(tmp_path, 'commit-tree', tree, '-p', base, '-p', head, '-m', 'merge fixture')
    request = {
        'base': base,
        'head': head,
        'merge': merge,
        'manifest': MANIFEST,
        'files': [
            {'filename': MANIFEST},
            {'filename': 'src/mobe/core/app.py'},
            {'filename': 'tests/test_app.py'},
        ],
    }

    result = replay(tmp_path, request)
    summary = result['summary']
    assert summary['symbol_mappings'] == [
        {'from': 'mobe.core.app.App._op', 'to': 'mobe.core.app.App.op'}
    ]
    assert summary['member_renames'] == [
        {'class': 'mobe.core.app.App', 'from': '_op', 'to': 'op', 'matches': 3}
    ]
    assert result['patches']['tests/test_app.py'] == []
    assert summary['residual_paths'] == ['src/mobe/core/app.py']
    assert len(result['patches']['src/mobe/core/app.py']) == 1
    assert 'Doc mentions op.' in result['patches']['src/mobe/core/app.py'][0]
