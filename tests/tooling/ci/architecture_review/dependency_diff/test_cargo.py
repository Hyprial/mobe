import json

import pytest

from scripts.ci import architecture_review as review
from scripts.ci import architecture_review_lockdiff as lockdiff


REGISTRY = 'registry+https://github.com/rust-lang/crates.io-index'
PATH = 'crates/Cargo.lock'


def package(name, version, *, source=REGISTRY, checksum='1' * 64):
    lines = ['[[package]]', f'name = "{name}"', f'version = "{version}"']
    if source is not None:
        lines.append(f'source = "{source}"')
    if checksum is not None:
        lines.append(f'checksum = "{checksum}"')
    return '\n'.join(lines) + '\n'


def workspace(lock):
    return {
        PATH: lock,
        'crates/Cargo.toml': '[workspace]\nmembers = ["app"]\n',
        'crates/app/Cargo.toml': '[package]\nname = "local-app"\nversion = "0.1.0"\n'
                                 '[dependencies]\ninside = { path = "../inside" }\n',
        'crates/inside/Cargo.toml': '[package]\nname = "local-inside"\nversion = "0.1.0"\n',
    }


def history(repository, fetched_objects, pull, before, after):
    base = repository.commit(workspace(before), 'base')
    repository.git('checkout', '-b', 'head')
    head = repository.commit(workspace(after), 'head')
    objects = fetched_objects(base, head)
    current = pull | {'base': pull['base'] | {'sha': base}, 'head': {'sha': head}}
    file = {'filename': PATH, 'status': 'modified', 'additions': 100, 'deletions': 100}
    return lockdiff.dependency_diff(file, current, objects, base)


def test_only_the_four_exact_paths_are_opted_in():
    assert lockdiff.ALLOWED_PATHS == {
        'crates/Cargo.lock',
        'clients/native/Cargo.lock',
        'clients/native/src-tauri/Cargo.lock',
        'packaging/legal/manifest.json',
    }
    assert all('*' not in path for path in lockdiff.ALLOWED_PATHS)


def test_the_parser_reads_git_objects_but_never_fetches(repository, fetched_objects, pull, monkeypatch):
    """The trusted checkout is shallow; the parser must read what is there and leave the history alone."""
    before = package('alpha', '1.0.0') + package('local-app', '0.1.0', source=None, checksum=None)
    base = repository.commit(workspace(before), 'base')
    repository.git('checkout', '-b', 'head')
    head = repository.commit(workspace(before + package('beta', '2.0.0')), 'head')
    objects = fetched_objects(base, head)
    current = pull | {'base': pull['base'] | {'sha': base}, 'head': {'sha': head}}
    file = {'filename': PATH, 'status': 'modified', 'additions': 4, 'deletions': 0}
    git_calls = []
    real_git = objects.git
    monkeypatch.setattr(objects, 'git', lambda *args: (git_calls.append(args), real_git(*args))[1])
    assert real_git('rev-parse', '--is-shallow-repository').stdout.strip() == b'true'

    result = lockdiff.dependency_diff(file, current, objects, base)

    assert result['added'] == [['beta', '2.0.0']]
    assert not [args for args in git_calls if args[0] in {'fetch', 'merge-base', 'pull', 'clone'}]


def test_cargo_diff_uses_the_merge_base_and_separates_local_packages(repository, fetched_objects, pull):
    before = ''.join([
        package('alpha', '1.0.0'), package('beta', '1.0.0'), package('beta', '2.0.0'),
        package('gamma', '1.0.0'), package('local-app', '0.1.0', source=None, checksum=None),
        package('local-inside', '0.1.0', source=None, checksum=None),
    ])
    after = ''.join([
        package('alpha', '1.1.0'), package('beta', '2.0.0'), package('beta', '3.0.0'),
        package('delta', '1.0.0'), package('local-app', '0.2.0', source=None, checksum=None),
        package('local-inside', '0.1.0', source=None, checksum=None),
    ])
    merge_base = repository.commit(workspace(before), 'merge base')
    repository.git('checkout', '-b', 'head')
    head = repository.commit(workspace(after), 'head')
    repository.git('checkout', 'main')
    base_tip = repository.commit(workspace(before + package('base-only', '9.0.0')), 'newer base tip')
    objects = fetched_objects(base_tip, head)
    objects.fetch([merge_base])
    current = pull | {'base': pull['base'] | {'sha': base_tip}, 'head': {'sha': head}}
    file = {'filename': PATH, 'status': 'modified', 'additions': 100, 'deletions': 100}

    result = lockdiff.dependency_diff(file, current, objects, merge_base)

    assert repository.git('merge-base', base_tip, head) == merge_base
    assert merge_base != base_tip
    assert result == {
        'path': PATH,
        'kind': 'cargo',
        'columns': {'added': ['name', 'version'], 'removed': ['name', 'version'],
                    'changed': ['name', 'versions removed', 'versions added'],
                    'relinked': ['name', 'version kept, other dependencies']},
        'added': [['delta', '1.0.0']],
        'removed': [['gamma', '1.0.0']],
        'changed': [
            ['alpha', ['1.0.0'], ['1.1.0']],
            ['beta', ['1.0.0'], ['3.0.0']],
        ],
        'local': {
            'added': [],
            'removed': [],
            'changed': [['local-app', ['0.1.0'], ['0.2.0']]],
        },
        'relinked': [],
        'format_changed': None,
    }
    assert 'base-only' not in json.dumps(result)


def test_cargo_output_is_compact_enough_for_a_large_dependency_update(repository, fetched_objects, pull):
    """A PR adding many crates must stay inside the model input limit: rows, not repeated key names."""
    before = package('alpha', '1.0.0') + package('local-app', '0.1.0', source=None, checksum=None)
    after = before + ''.join(package(f'added-crate-{index:03d}', '1.0.0') for index in range(237))

    result = history(repository, fetched_objects, pull, before, after)

    assert len(result['added']) == 237
    assert len(json.dumps(result, ensure_ascii=False)) < review.DEPENDENCY_CHANGES_LIMIT // 2


@pytest.mark.parametrize('bad_package', [
    package('git-dependency', '1.0.0', source='git+https://example.invalid/repo', checksum=None),
    package('missing-checksum', '1.0.0', checksum=None),
    package('not-a-member', '1.0.0', source=None, checksum=None),
])
def test_cargo_rejects_untrusted_sources_and_local_packages(repository, fetched_objects, pull, bad_package):
    valid = package('alpha', '1.0.0') + package('local-app', '0.1.0', source=None, checksum=None)
    with pytest.raises(lockdiff.DependencyDataError) as caught:
        history(repository, fetched_objects, pull, valid, valid + bad_package)
    name = bad_package.split('name = "', 1)[1].split('"', 1)[0]
    assert name in str(caught.value)


def test_cargo_rejects_a_changed_checksum_for_the_same_package(repository, fetched_objects, pull):
    before = package('alpha', '1.0.0', checksum='1' * 64)
    after = package('alpha', '1.0.0', checksum='2' * 64)
    with pytest.raises(lockdiff.DependencyDataError, match='alpha.*checksum'):
        history(repository, fetched_objects, pull, before, after)


@pytest.mark.parametrize('broken', [
    '[[package]]\nname = "broken"\n',
    '{"package": "not TOML"}\n',
    'package = "not-a-list"\n',
    '[[package]]\nname = "missing-version"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\nchecksum = "abc"\n',
])
def test_cargo_rejects_broken_toml_and_unexpected_shapes(repository, fetched_objects, pull, broken):
    with pytest.raises(lockdiff.DependencyDataError):
        history(repository, fetched_objects, pull, package('alpha', '1.0.0'), broken)


def test_cargo_blob_size_is_bounded(repository, fetched_objects, pull, monkeypatch):
    monkeypatch.setattr(lockdiff, 'BLOB_LIMIT', 10)
    with pytest.raises(lockdiff.DependencyDataError, match='size'):
        history(repository, fetched_objects, pull, package('alpha', '1.0.0'), package('alpha', '1.1.0'))


def test_an_inherited_path_dependency_gets_a_message_that_names_the_limit(repository, fetched_objects, pull):
    lock = package('alpha', '1.0.0') + package('inherited', '0.1.0', source=None, checksum=None)
    with pytest.raises(lockdiff.DependencyDataError, match=r'inherited: .*workspace\.dependencies'):
        history(repository, fetched_objects, pull, package('alpha', '1.0.0'), lock)


def test_a_kept_package_with_other_dependencies_is_listed(repository, fetched_objects, pull):
    """No version changes, but a text diff would show the new edge."""
    target = package('beta', '1.0.0') + package('gamma', '1.0.0')
    before = package('alpha', '1.0.0') + 'dependencies = ["beta"]\n' + target
    after = package('alpha', '1.0.0') + 'dependencies = ["beta", "gamma"]\n' + target
    result = history(repository, fetched_objects, pull, before, after)
    assert (result['added'], result['removed'], result['changed']) == ([], [], [])
    assert result['relinked'] == [['alpha', '1.0.0']]


@pytest.mark.parametrize('checksum', ['abc', 'g' * 64, '1' * 63, '1' * 65, 'A' * 64])
def test_a_checksum_that_is_not_sha256_is_incomplete(repository, fetched_objects, pull, checksum):
    with pytest.raises(lockdiff.DependencyDataError, match='alpha: .*checksum'):
        history(repository, fetched_objects, pull, package('alpha', '1.0.0'), package('alpha', '1.1.0', checksum=checksum))


def test_the_same_package_listed_twice_is_incomplete(repository, fetched_objects, pull):
    once = package('alpha', '1.0.0')
    with pytest.raises(lockdiff.DependencyDataError, match='alpha: duplicate package version'):
        history(repository, fetched_objects, pull, once, once + package('alpha', '1.0.0', checksum='2' * 64))


@pytest.mark.parametrize('source', [
    'git+https://example.invalid/repo#0123', 'registry+https://example.invalid/index', 'sparse+https://index.crates.io/',
    'path+file:///x', REGISTRY + '/', REGISTRY.upper(), '',
])
def test_every_other_source_is_incomplete(repository, fetched_objects, pull, source):
    with pytest.raises(lockdiff.DependencyDataError, match='alpha: unsupported source'):
        history(repository, fetched_objects, pull, package('alpha', '1.0.0'), package('alpha', '1.1.0', source=source))


def test_a_lock_file_replaced_by_a_symlink_is_incomplete(repository, fetched_objects, pull):
    base = repository.commit(workspace(package('alpha', '1.0.0')), 'base')
    repository.git('checkout', '-b', 'head')
    lock = repository.root / PATH
    lock.unlink()
    lock.symlink_to('other.lock')
    head = repository.commit({'crates/other.lock': package('alpha', '1.0.0')}, 'head')
    objects = fetched_objects(base, head)
    current = pull | {'base': pull['base'] | {'sha': base}, 'head': {'sha': head}}
    file = {'filename': PATH, 'status': 'modified', 'additions': 1, 'deletions': 6}
    with pytest.raises(lockdiff.DependencyDataError):
        lockdiff.dependency_diff(file, current, objects, base)


def test_a_changed_lock_format_is_shown(repository, fetched_objects, pull):
    body = package('alpha', '1.0.0')
    assert history(repository, fetched_objects, pull, 'version = 3\n' + body, 'version = 4\n' + body)['format_changed'] == [3, 4]


@pytest.mark.parametrize('version', ['"4"', '-1', '4.0', 'true', '1000'])
def test_an_odd_lock_format_version_is_incomplete(repository, fetched_objects, pull, version):
    body = package('alpha', '1.0.0')
    with pytest.raises(lockdiff.DependencyDataError, match='lock format version'):
        history(repository, fetched_objects, pull, body, f'version = {version}\n' + body)


@pytest.mark.parametrize(('before', 'after'), [('', '[metadata]\nx = "1"\n'), ('[metadata]\nx = "1"\n', '[metadata]\nx = "2"\n'),
                                               ('[metadata]\nx = "1"\n', '')])
def test_changed_lock_metadata_is_incomplete(repository, fetched_objects, pull, before, after):
    body = package('alpha', '1.0.0')
    with pytest.raises(lockdiff.DependencyDataError, match='metadata changed'):
        history(repository, fetched_objects, pull, body + before, body + after)


def test_unchanged_lock_metadata_is_accepted(repository, fetched_objects, pull):
    metadata = '[metadata]\nx = "1"\n'
    result = history(repository, fetched_objects, pull, package('alpha', '1.0.0') + metadata, package('alpha', '1.1.0') + metadata)
    assert result['changed'] == [['alpha', ['1.0.0'], ['1.1.0']]]
