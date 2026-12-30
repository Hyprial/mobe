"""What a Pi start loads from the working folder and from the Agent's own configuration."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness import pi
from mobe.core.edge.adapters.harness.pi import project
from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from tests.daemon.harnesses.pi.configuration.launch_trust.test_terminal_launch import launch_inputs as launch_inputs
from tests.daemon.harnesses.pi.configuration.launch_trust.test_terminal_launch import values

NAMED = ('packages', 'extensions', 'skills', 'prompts', 'themes')


def write(path, text=''):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def start(launch_inputs):
    spec, kwargs = launch_inputs

    def run(approved=True, **changes):
        return prepare_pi_terminal(replace(spec, args=('--approve',) if approved else ()), **{**kwargs, **changes})

    run.folder, run.own = kwargs['cwd'], kwargs['context'].roots.projection_root
    return run


@pytest.mark.parametrize('approved', [True, False])
def test_the_extensions_of_a_folder_load_only_with_approval(start, approved):
    chosen = start.folder / '.pi' / 'extensions'
    write(chosen / 'one.ts')
    write(chosen / 'two' / 'index.js')
    write(start.own / 'extensions' / 'own.ts')
    launch = start(approved)
    folder = [str(chosen / 'one.ts'), str(chosen / 'two' / 'index.js')] if approved else []
    assert values(launch, '-e') == [str(pi.PI_TERMINAL_EXTENSION), str(start.own / 'extensions' / 'own.ts'), *folder]
    assert '--no-extensions' in launch.argv
    assert any('not approved' in text and 'extensions' in text for text in launch.warnings) is not approved


def test_the_extensions_are_the_ones_pi_would_choose(start):
    chosen = start.folder / '.pi' / 'extensions'
    for name in ('a.ts', 'b.js', 'c.md', '.hidden.ts', 'node_modules/index.ts', 'skipped.ts', 'kept-skipped.ts',
                 'empty/readme.md', 'both/index.ts', 'both/index.js', 'named/main.ts', 'named/index.ts', 'off/index.ts'):
        write(chosen / name)
    write(chosen / 'named' / 'package.json', json.dumps({'pi': {'extensions': ['main.ts', 'absent.ts']}}))
    write(chosen / '.gitignore', '# names\n*skipped.ts\n!kept-skipped.ts\nOFF/\nsub/a.ts\n')
    assert values(start(), '-e')[1:] == [str(chosen / name) for name in (
        'a.ts', 'b.js', 'both/index.ts', 'kept-skipped.ts', 'named/main.ts')]


def test_a_folder_with_its_own_index_is_one_extension(start):
    chosen = start.folder / '.pi' / 'extensions'
    write(chosen / 'index.ts')
    write(chosen / 'helper.ts')
    assert values(start(), '-e')[1:] == [str(chosen / 'index.ts')]


@pytest.mark.parametrize('place', ['folder', 'entry'])
def test_a_linked_extension_is_refused_only_where_it_would_load(start, tmp_path, place):
    chosen = start.folder / '.pi' / 'extensions'
    outside = write(tmp_path / 'outside' / 'one.ts')
    if place == 'folder':
        chosen.parent.mkdir()
        chosen.symlink_to(outside.parent, target_is_directory=True)
    else:
        chosen.mkdir(parents=True)
        (chosen / 'one.ts').symlink_to(outside)
    with pytest.raises(ValueError, match='link'):
        start()
    assert len(values(start(False), '-e')) == 1


@pytest.mark.parametrize('name', NAMED)
def test_resources_named_in_settings_are_never_loaded(start, name):
    settings = json.dumps({name: ['npm:something']})
    write(start.folder / '.pi' / 'settings.json', settings)
    with pytest.raises(ValueError, match=name):
        start()
    launch = start(False)
    assert 'npm:something' not in ' '.join(launch.argv)
    assert not (Path(launch.environment['PI_CODING_AGENT_DIR']) / 'settings.json').exists()
    write(start.own / 'settings.json', settings)
    with pytest.raises(ValueError, match=name):
        start(False)


@pytest.mark.parametrize('approved', [True, False])
def test_instruction_files_load_from_the_top_of_the_repository_down(start, approved):
    inner = start.folder / 'deep' / 'inner'
    inner.mkdir(parents=True)
    write(start.folder.parent / 'AGENTS.md', 'outside the repository')
    expected = [write(start.own / 'AGENTS.md'), write(start.folder / 'CLAUDE.md'), write(inner / 'AGENTS.md')]
    write(inner / 'CLAUDE.md')
    launch = start(approved, cwd=inner)
    assert values(launch, '--append-system-prompt')[1:] == [str(path) for path in expected]
    assert '--no-context-files' in launch.argv
    said = ' '.join(launch.warnings)
    assert all((str(path) in said) is not approved for path in expected[1:]) and str(expected[0]) not in said


def test_a_linked_instruction_file_is_refused_or_left_out(start, tmp_path):
    (start.folder / 'AGENTS.md').symlink_to(write(tmp_path / 'outside.md'))
    with pytest.raises(ValueError, match='link'):
        start()
    launch = start(False)
    assert len(values(launch, '--append-system-prompt')) == 1
    assert any('Left out' in text and 'AGENTS.md' in text for text in launch.warnings)


@pytest.mark.parametrize('approved', [True, False])
def test_the_other_resources_of_a_folder_need_approval(start, approved):
    for name in ('.pi/skills', '.agents/skills'):
        write(start.folder / name / 'one' / 'SKILL.md')
    write(start.folder / '.pi' / 'SYSTEM.md')
    own = [write(start.own / 'skills' / 'mine' / 'SKILL.md').parents[1]]
    system = write(start.own / 'SYSTEM.md')
    write(start.own / 'prompts' / 'p.md')
    write(start.own / 'themes' / 't.json')
    launch = start(approved)
    folder = [start.folder / '.pi/skills', start.folder / '.agents/skills'] if approved else []
    assert values(launch, '--skill') == [str(path) for path in (*own, *folder)]
    assert values(launch, '--system-prompt') == ([] if approved else [str(system)])
    assert values(launch, '--prompt-template') == [str(start.own / 'prompts')]
    assert values(launch, '--theme') == [str(start.own / 'themes')]


def test_the_own_settings_drive_defaults_without_writing_native_settings(start):
    raw = json.dumps({
        'theme': 'light', 'defaultProvider': 'other', 'defaultModel': 'chosen',
        'retry': {'enabled': True, 'maxRetries': 9, 'provider': {'timeoutMs': 5, 'maxRetries': 9}}})
    write(start.own / 'settings.json', raw)
    launch = start()
    native_settings = Path(launch.environment['PI_CODING_AGENT_DIR']) / 'settings.json'
    assert not native_settings.exists()
    assert (start.own / 'settings.json').read_text() == raw
    assert (values(launch, '--provider'), values(launch, '--model')) == (['other'], ['chosen'])
    native_raw = json.dumps({'theme': 'dark', 'retry': {'enabled': True, 'maxRetries': 3}})
    native_settings.write_text(native_raw)
    start()
    assert native_settings.read_text() == native_raw


@pytest.mark.parametrize('approved', [True, False])
def test_the_model_of_a_folder_counts_only_with_approval(start, approved):
    write(start.own / 'settings.json', json.dumps({'defaultProvider': 'other', 'defaultModel': 'own'}))
    write(start.folder / '.pi' / 'settings.json', json.dumps({'defaultModel': 'of-the-folder'}))
    assert values(start(approved), '--model') == ['of-the-folder' if approved else 'own']


def test_own_settings_that_cannot_be_read_stop_the_start(start):
    write(start.own / 'settings.json', '{')
    with pytest.raises(ValueError, match='not a valid settings file'):
        start()


@pytest.mark.parametrize('approved', [True, False])
@pytest.mark.parametrize('place', ['.', '.pi', '.pi/extensions', '.pi/extensions/one.ts', '.pi/settings.json'])
def test_an_approved_folder_that_others_can_change_is_named(start, monkeypatch, place, approved):
    monkeypatch.setattr(project, 'posix_metadata_enforced', lambda: True)
    write(start.folder / '.pi' / 'extensions' / 'one.ts')
    write(start.folder / '.pi' / 'settings.json', '{}')
    for path in (start.folder, *start.folder.rglob('*')):
        path.chmod(0o755 if path.is_dir() else 0o644)
    assert not any('Other users' in text for text in start(approved).warnings)
    (start.folder / place).chmod(0o757 if (start.folder / place).is_dir() else 0o646)
    launch = start(approved)
    said = [text for text in launch.warnings if 'Other users' in text]
    assert [str(start.folder / place) in text and 'extensions' in text for text in said] == [True] * approved
    assert (str(start.folder / '.pi' / 'extensions' / 'one.ts') in values(launch, '-e')) is approved


def test_a_folder_of_another_user_is_named(start, monkeypatch):
    monkeypatch.setattr(project, 'posix_metadata_enforced', lambda: True)
    monkeypatch.setattr(project, 'current_uid', lambda: start.folder.stat().st_uid + 1)
    assert any('Other users' in text for text in start().warnings) is (start.folder.stat().st_uid != 0)


@pytest.mark.parametrize('private', [True, False])
def test_the_own_group_of_the_user_is_nobody_else(start, monkeypatch, private):
    monkeypatch.setattr(project, 'posix_metadata_enforced', lambda: True)
    monkeypatch.setattr(project, '_group_is_private', lambda _group: private)
    start.folder.chmod(0o775)
    assert any('Other users' in text for text in start().warnings) is not private
