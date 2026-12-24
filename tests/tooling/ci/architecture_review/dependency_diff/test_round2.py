"""Round 2 of #2167: the error class under __main__, the GitHub merge base, lock keys and prompt-safe strings."""

import importlib.util
import json
from pathlib import Path
import subprocess
import unicodedata

import pytest

from scripts.ci import architecture_review_actor as actor
from scripts.ci import architecture_review_lockdiff as lockdiff


ROOT = Path(__file__).resolve().parents[5]
REGISTRY = 'registry+https://github.com/rust-lang/crates.io-index'
LOCK = 'crates/Cargo.lock'
ALIGNED = {'status': 'aligned', 'summary': 'New crate is justified.', 'findings': []}
BODY = '## Architecture\n' + '\n'.join(f'- {key}：无' for key in ('模块与公共面', '边界账本', '生成物', '契约影响', 'actor turn 等待'))
MEMBERS = {
    'crates/Cargo.toml': '[workspace]\nmembers = ["app"]\n',
    'crates/app/Cargo.toml': '[package]\nname = "local-app"\nversion = "0.1.0"\n',
}


def crate(name, version):
    return f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = "{REGISTRY}"\nchecksum = "{"1" * 64}"\n'


LOCAL = '[[package]]\nname = "local-app"\nversion = "0.1.0"\n'


class Repository:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True)
        self.git('init', '-b', 'main')

    def git(self, *args):
        result = subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid', *args],
                                cwd=self.root, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def commit(self, files, message):
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        self.git('add', '--all')
        self.git('commit', '-m', message)
        return self.git('rev-parse', 'HEAD')


@pytest.fixture
def driver(monkeypatch):
    """architecture_review.py under its own module name, the way CI runs it as a script."""

    spec = importlib.util.spec_from_file_location('architecture_review_driver', ROOT / 'scripts/ci/architecture_review.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'actor_turn', lambda *_: module.actor_check.Verdict())
    monkeypatch.setattr(module, 'publish', lambda *_args, **_kwargs: pytest.fail('unexpected GitHub write'))
    return module


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    return Repository(tmp_path / 'remote')


@pytest.fixture
def scenario(repository, tmp_path):
    """The base holds alpha and head adds beta. The trusted checkout has exactly what the actor check fetched.

    base_tip_lock moves the base branch on after head branched, so pull.base.sha is newer than the merge base.
    """

    def build(*, before_lock=None, head_lock=None, base_tip_lock=None, trusted_root=None):
        base = repository.commit(MEMBERS | {LOCK: before_lock or crate('alpha', '1.0.0') + LOCAL}, 'merge base')
        repository.git('checkout', '-b', 'head')
        head = repository.commit({LOCK: head_lock or crate('alpha', '1.0.0') + crate('beta', '2.0.0') + LOCAL}, 'head')
        repository.git('checkout', 'main')
        base_tip = base
        if base_tip_lock is not None:
            base_tip = repository.commit({LOCK: base_tip_lock}, 'newer base tip')
        trusted = trusted_root or tmp_path / 'trusted'
        trusted.mkdir(parents=True, exist_ok=True)
        if not (trusted / '.git').exists():
            subprocess.run(['git', 'init'], cwd=trusted, capture_output=True, check=True)
        objects = actor.Objects(trusted, str(repository.root))
        objects.fetch([base_tip, head])
        pull = {'base': {'ref': 'dev', 'sha': base_tip}, 'head': {'sha': head}, 'merge_commit_sha': 'c' * 40,
                'number': 1, 'title': 'Dependencies', 'body': BODY}
        return pull, objects, base

    return build


PATCHLESS = {'filename': LOCK, 'status': 'modified', 'additions': 4, 'deletions': 0}


def stub_reads(monkeypatch, driver, merge_base, seen):
    """Answer the two GitHub reads report_for makes: policy documents (raw text) and compare (JSON).

    seen collects the paths; anything else is a test mistake and fails loudly.
    """
    def api(path, *, raw=False, **_kwargs):
        seen.append(path)
        if raw:
            assert path.startswith('contents/') and '?ref=' in path, path
            return 'policy'
        assert path.startswith('compare/'), f'unexpected GitHub read: {path}'
        return {'merge_base_commit': {'sha': merge_base}}

    monkeypatch.setattr(driver, 'api', api)


def compare_only(monkeypatch, driver, answer):
    """Make just the compare read odd or failing; the policy reads stay normal, as they run before it."""
    def api(path, *, raw=False, **_kwargs):
        if raw:
            assert path.startswith('contents/'), path
            return 'policy'
        assert path.startswith('compare/'), f'unexpected GitHub read: {path}'
        return answer()

    monkeypatch.setattr(driver, 'api', api)


def test_a_parse_failure_is_incomplete_when_the_driver_is_a_separate_module(driver, scenario, monkeypatch):
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    stub_reads(monkeypatch, driver, merge_base, [])
    monkeypatch.setattr(lockdiff, 'dependency_diff', lambda *_args, **_kwargs: (_ for _ in ()).throw(
        lockdiff.DependencyDataError('crates/Cargo.lock: broken lock')))
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('a parse failure reached the model'))

    report = driver.report_for(pull, [PATCHLESS])

    assert report['status'] == 'incomplete'
    assert report['findings'] == ['crates/Cargo.lock: broken lock']


def test_a_real_broken_lock_file_is_incomplete_under_the_separate_module(driver, scenario, monkeypatch):
    """No stubbed parser: the driver reads real blobs and the parser raises its own class from its own module."""
    pull, objects, merge_base = scenario(head_lock='this is not TOML [[[')
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    stub_reads(monkeypatch, driver, merge_base, [])
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('a parse failure reached the model'))

    report = driver.report_for(pull, [PATCHLESS])

    assert report['status'] == 'incomplete'
    [finding] = report['findings']
    assert finding.startswith(f'{LOCK}: invalid TOML')


def test_an_unexpected_error_in_the_dependency_hook_is_incomplete_not_an_error_status(driver, scenario, monkeypatch):
    """Whatever goes wrong while reading a dependency file, the review fails closed.

    The hook's own class covers the failures it knows. An exception of any other type is a bug or an environment
    problem: left alone it escapes report_for, and evaluate then publishes the required check as `error` with no
    report. Incomplete is the verdict that says what happened and can be acted on.
    """
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    stub_reads(monkeypatch, driver, merge_base, [])
    monkeypatch.setattr(lockdiff, 'dependency_diff', lambda *_args, **_kwargs: (_ for _ in ()).throw(
        OSError('disk vanished')))
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('a failed read reached the model'))

    report = driver.report_for(pull, [PATCHLESS])

    assert report['status'] == 'incomplete'
    [finding] = report['findings']
    assert finding.startswith(f'{LOCK}: dependency data could not be read (OSError)')


def test_a_missing_repository_variable_is_incomplete_not_an_error_status(driver, scenario, monkeypatch):
    """The remote URL is built from GITHUB_REPOSITORY; without it the hook cannot open git objects at all."""
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    stub_reads(monkeypatch, driver, merge_base, [])
    monkeypatch.delenv('GITHUB_REPOSITORY', raising=False)
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('a failed read reached the model'))

    report = driver.report_for(pull, [PATCHLESS])

    assert report['status'] == 'incomplete'
    assert report['findings'] == [f'{LOCK}: dependency data could not be read (KeyError)']


class Recorder:
    """Stands in for ReviewStatuses: keeps what each required check would be sent, and sends nothing."""

    stopped = failed = False

    def __init__(self):
        self.sent = {}

    def send(self, outcomes):
        self.sent.update(outcomes)

    @staticmethod
    def log_failure(message):
        pass


@pytest.mark.parametrize('error', [
    lockdiff.DependencyDataError('crates/Cargo.lock: broken lock'),
    OSError('disk vanished'),
])
def test_an_unreadable_dependency_file_is_a_published_verdict_not_an_error_check(driver, scenario, monkeypatch, error):
    """End to end through evaluate: a dependency file that cannot be read becomes a rendered verdict.

    The commit status is failure/incomplete. `error` is what a check gets when it broke: nothing is rendered and
    nothing can be acted on, which is where an exception escaping report_for would end.
    """
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    stub_reads(monkeypatch, driver, merge_base, [])
    monkeypatch.setattr(lockdiff, 'dependency_diff', lambda *_args, **_kwargs: (_ for _ in ()).throw(error))
    monkeypatch.setattr(driver, 'wait_for_merge', lambda _pull: 'c' * 40)
    monkeypatch.setattr(driver, 'changed_files', lambda _pull: [PATCHLESS])
    monkeypatch.setattr(driver, 'workflow_findings', lambda _files: [])
    rendered = []
    monkeypatch.setattr(driver, 'render_report', lambda _pull, report: rendered.append(report))
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('a failed read reached the model'))
    statuses = Recorder()

    code = driver.evaluate(pull, statuses, 'marker')

    assert code == 1
    assert statuses.sent[driver.CONTEXT] == ('failure', 'incomplete')
    assert driver.actor_check.CONTEXT in statuses.sent
    [report] = rendered
    assert report['status'] == 'incomplete'


def test_the_parser_never_imports_the_driver_and_its_error_is_a_value_error():
    assert issubclass(lockdiff.DependencyDataError, ValueError)
    source = (ROOT / 'scripts/ci/architecture_review_lockdiff.py').read_text(encoding='utf-8')
    assert 'architecture_review' not in source.replace('architecture_review_lockdiff', '')


def test_two_files_share_one_compare_read_and_commits_already_present_are_not_fetched(driver, scenario, monkeypatch):
    """One compare read with per_page=1 for all files, and no fetch when both commits are already there.

    per_page bounds the commit list only; the files list with its patches always comes whole on the first page.
    """
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: ALIGNED)
    paths, fetched = [], []
    real_fetch = objects.fetch
    stub_reads(monkeypatch, driver, merge_base, paths)
    monkeypatch.setattr(objects, 'fetch', lambda shas: (fetched.append(list(shas)), real_fetch(shas))[1])

    assert driver.report_for(pull, [PATCHLESS, dict(PATCHLESS)]) == ALIGNED

    assert [path for path in paths if path.startswith('compare/')] == [
        f'compare/{pull["base"]["sha"]}...{pull["head"]["sha"]}?per_page=1']
    assert fetched == []


def test_a_head_commit_that_is_not_there_is_fetched_with_the_merge_base(driver, scenario, tmp_path, monkeypatch):
    """A PR without actor code may leave the trusted checkout without either commit."""
    pull, objects, merge_base = scenario()
    empty = tmp_path / 'empty'
    empty.mkdir()
    subprocess.run(['git', 'init'], cwd=empty, capture_output=True, check=True)
    fresh = actor.Objects(empty, objects.remote)
    fetched, real_fetch = [], fresh.fetch
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: fresh)
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: ALIGNED)
    stub_reads(monkeypatch, driver, merge_base, [])
    monkeypatch.setattr(fresh, 'fetch', lambda shas: (fetched.append(list(shas)), real_fetch(shas))[1])

    assert driver.report_for(pull, [PATCHLESS]) == ALIGNED
    assert fetched == [[merge_base, pull['head']['sha']]]


def test_only_the_missing_merge_base_is_fetched_and_used_as_the_before_side(driver, scenario, monkeypatch):
    """The base branch moved on and added a crate: that crate is not the PR's addition.

    The actor check left base and head in the trusted checkout at depth 1; the older merge base is not there.
    """
    before = crate('alpha', '1.0.0') + LOCAL
    pull, objects, merge_base = scenario(before_lock=before, head_lock=before + crate('from-pr', '2.0.0'),
                                         base_tip_lock=before + crate('from-base', '9.0.0'))
    base_tip, head = pull['base']['sha'], pull['head']['sha']
    assert merge_base not in {base_tip, head}
    merge_base_from_git = subprocess.run(['git', 'merge-base', base_tip, head], cwd=objects.remote,
                                         capture_output=True, text=True, check=True).stdout.strip()
    assert merge_base_from_git == merge_base
    assert objects.git('cat-file', '-e', f'{merge_base}^{{commit}}').returncode != 0
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    seen, fetched, paths = [], [], []
    real_fetch = objects.fetch
    stub_reads(monkeypatch, driver, merge_base, paths)

    def ask(_policy, content, **_kwargs):
        seen.append(json.loads(content))
        return ALIGNED

    monkeypatch.setattr(driver, 'ask', ask)
    monkeypatch.setattr(objects, 'fetch', lambda shas: (fetched.append(list(shas)), real_fetch(shas))[1])

    assert driver.report_for(pull, [PATCHLESS]) == ALIGNED

    assert [path for path in paths if path.startswith('compare/')] == [
        f'compare/{base_tip}...{head}?per_page=1']
    assert fetched == [[merge_base]]
    [change] = seen[0]['dependency_changes']
    assert change['added'] == [['from-pr', '2.0.0']]
    assert 'from-base' not in json.dumps(change)


@pytest.mark.parametrize('answer', [
    {'merge_base_commit': {'sha': None}}, {'merge_base_commit': {}}, {'merge_base_commit': 'not-a-dict'},
    {'merge_base_commit': {'sha': 'abc'}}, {'merge_base_commit': {'sha': 'A' * 40}}, {}, [], None, 'x',
])
def test_an_odd_compare_answer_is_incomplete(driver, scenario, monkeypatch, answer):
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    compare_only(monkeypatch, driver, lambda: answer)
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('odd compare answer reached the model'))

    report = driver.report_for(pull, [PATCHLESS])

    assert report['status'] == 'incomplete'
    assert report['findings'] == [f'{LOCK}: cannot read the merge base of this PR from GitHub']


@pytest.mark.parametrize('failure', [
    subprocess.CalledProcessError(1, ['gh'], stderr='gh: Not Found (HTTP 404)'),
    subprocess.TimeoutExpired(['gh'], 100),
    ValueError('invalid JSON'),
    KeyError('merge_base_commit'),
    TypeError("'NoneType' is not subscriptable"),
])
def test_a_failed_compare_call_is_incomplete(driver, scenario, monkeypatch, failure):
    pull, objects, merge_base = scenario()
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)

    def api():
        raise failure

    compare_only(monkeypatch, driver, api)
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('failed compare reached the model'))
    report = driver.report_for(pull, [PATCHLESS])
    assert report['status'] == 'incomplete'
    assert report['findings'] == [f'{LOCK}: cannot read the merge base of this PR from GitHub']


def test_a_merge_base_that_cannot_be_fetched_is_incomplete(driver, scenario, monkeypatch):
    pull, objects, merge_base = scenario()
    objects.remote = str(objects.root / 'no-such-remote')
    monkeypatch.setattr(driver.actor_check, 'Objects', lambda *_: objects)
    stub_reads(monkeypatch, driver, 'e' * 40, [])
    monkeypatch.setattr(driver, 'ask', lambda *_args, **_kwargs: pytest.fail('unfetched merge base reached the model'))
    report = driver.report_for(pull, [PATCHLESS])
    assert report['status'] == 'incomplete'
    assert report['findings'] == [f'{LOCK}: cannot fetch the merge base {"e" * 40} or the head into the trusted checkout']


def test_the_parser_no_longer_fetches_history_itself():
    """History is not the parser's to deepen: no merge-base helper and no unshallow in the module."""
    source = (ROOT / 'scripts/ci/architecture_review_lockdiff.py').read_text(encoding='utf-8')
    assert not hasattr(lockdiff, '_merge_base')
    assert '--unshallow' not in source
    assert 'merge-base' not in source


@pytest.mark.parametrize('key', ['patch', 'unknown'])
@pytest.mark.parametrize('placement', ['before the packages', 'after the packages'])
def test_an_unexpected_top_level_lock_key_is_incomplete_and_names_the_key(scenario, key, placement):
    """A key at the document's top level is refused wherever it is written, and the finding names it.

    TOML keeps a bare key inside the last opened table, so the key must come before any [[package]] or be a header.
    """
    head_lock = {
        'before the packages': f'{key} = "1"\n{crate("alpha", "1.0.0")}{crate("beta", "2.0.0")}',
        'after the packages': f'{crate("alpha", "1.0.0")}{crate("beta", "2.0.0")}\n[{key}]\nx = "1"\n',
    }[placement]
    pull, objects, merge_base = scenario(head_lock=head_lock)

    with pytest.raises(lockdiff.DependencyDataError) as caught:
        lockdiff.dependency_diff(PATCHLESS, pull, objects, merge_base)

    message = str(caught.value)
    assert message.startswith(f'{LOCK}: unsupported lock file key')
    assert repr(key) in message


def test_an_unexpected_top_level_key_on_the_before_side_is_incomplete_too(scenario):
    """Both sides are read as data; a strange key on the base side fails closed the same way."""
    before = f'[patch]\ncrates-io = {{}}\n{crate("alpha", "1.0.0")}'
    pull, objects, merge_base = scenario(before_lock=before, head_lock=before + crate('beta', '2.0.0'))

    with pytest.raises(lockdiff.DependencyDataError, match=r'crates/Cargo\.lock: unsupported lock file key .patch.'):
        lockdiff.dependency_diff(PATCHLESS, pull, objects, merge_base)


@pytest.mark.parametrize('known', ['version = 4\n', 'version = 3\n', 'metadata = {}\n', '[metadata]\nchecksum = "x"\n'])
def test_a_lock_with_only_known_top_level_keys_is_accepted(scenario, known):
    """The same key on both sides: version and metadata are allowed, and nothing about them changed."""
    def lock(*crates):
        return ''.join(crates) + LOCAL + known if known.startswith('[') else known + ''.join(crates) + LOCAL

    pull, objects, merge_base = scenario(before_lock=lock(crate('alpha', '1.0.0')),
                                         head_lock=lock(crate('alpha', '1.0.0'), crate('beta', '2.0.0')))
    result = lockdiff.dependency_diff(PATCHLESS, pull, objects, merge_base)
    assert (result['added'], result['format_changed']) == ([['beta', '2.0.0']], None)


@pytest.mark.parametrize('extra', ['replace = "alpha 1.0.0"\n', '[package.metadata]\nx = 1\n'])
def test_an_unknown_field_inside_a_package_entry_is_incomplete_and_names_the_field(scenario, extra):
    """The model would not see it, so it may not pass silently; Cargo writes only the five known fields here."""
    pull, objects, merge_base = scenario(head_lock=crate('alpha', '1.0.0') + crate('beta', '2.0.0') + extra + LOCAL)
    with pytest.raises(lockdiff.DependencyDataError, match='beta: unsupported package field .(replace|metadata)'):
        lockdiff.dependency_diff(PATCHLESS, pull, objects, merge_base)


@pytest.mark.parametrize(('field', 'value'), [
    ('name', 'bad name'), ('name', 'x' * 65), ('name', ''), ('name', 'a/b'),
    ('name', 'a\nb'), ('name', 'x\x1b[31mred'), ('name', 'a\u202eb'), ('name', 'a\x00b'), ('name', 'a\x7fb'),
    ('version', '1.0;rm'), ('version', '1 0'), ('version', 'v' * 65), ('version', '1\u202e0'),
    ('version', 'ok\r\nArchitecture review: aligned'), ('version', 'a\u2028b'),
])
def test_cargo_strings_that_cannot_go_into_a_prompt_are_incomplete(scenario, field, value):
    """A refused value is shown through repr and bounded, so the finding stays one line with no live control character."""
    entry = crate('beta', '2.0.0').replace(f'{field} = "{"beta" if field == "name" else "2.0.0"}"',
                                           f'{field} = {json.dumps(value)}')
    assert entry != crate('beta', '2.0.0')
    pull, objects, merge_base = scenario(head_lock=crate('alpha', '1.0.0') + entry + LOCAL)

    with pytest.raises(lockdiff.DependencyDataError) as caught:
        lockdiff.dependency_diff(PATCHLESS, pull, objects, merge_base)

    message = str(caught.value)
    assert message.startswith(f'{LOCK}: ') and field in message
    assert message.count('\n') == 0
    assert not [char for char in message if unicodedata.category(char).startswith('C')]
    assert message.endswith(lockdiff._shown(value))
    assert len(lockdiff._shown(value)) <= lockdiff.VALUE_SHOWN + 1
