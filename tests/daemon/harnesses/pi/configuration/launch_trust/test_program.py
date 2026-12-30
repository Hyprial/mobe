"""Which Pi is started, with which Node.js, and what a user with an old Pi is told."""

import os
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from tests.daemon.harnesses.pi.configuration.launch_trust.test_terminal_launch import launch_inputs as launch_inputs

PACKAGE = '@earendil-works/pi-coding-agent'


def program(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o755)
    return path


def package(root, name=PACKAGE):
    root.mkdir(parents=True)
    (root / 'package.json').write_text(f'{{"name":"{name}"}}')
    return program(root / 'dist' / 'bundle' / 'cli.js')


def test_a_program_that_is_not_there_is_named(launch_inputs):
    spec, kwargs = launch_inputs
    for command in (('pi-that-is-absent',), (str(kwargs['cwd'] / 'absent'),)):
        with pytest.raises(ValueError, match='unavailable'):
            prepare_pi_terminal(spec, **{**kwargs, 'command': command})


def test_a_plain_name_is_looked_for_on_the_path_of_the_member(launch_inputs, tmp_path):
    spec, kwargs = launch_inputs
    found = program(tmp_path / 'tools' / 'pi')
    kwargs.update(command=('pi',), environment={'PATH': str(found.parent)})
    assert prepare_pi_terminal(spec, **kwargs).argv[0] == str(found)


@pytest.mark.parametrize('installed', ['with its own node', 'with the node of the machine'])
def test_a_managed_pi_finds_the_node_its_installer_brought(launch_inputs, tmp_path, monkeypatch, installed):
    """The user's directories hold that node; the HOME of the Agent does not (#2571)."""

    spec, kwargs = launch_inputs
    agent, user = tmp_path / 'agent', tmp_path / 'user'
    monkeypatch.setenv('XDG_DATA_HOME', str(user))
    monkeypatch.setenv('LOCALAPPDATA', str(user))
    current = user / 'pi-node' / 'current'
    node = current / 'node.exe' if os.name == 'nt' else current / 'bin' / 'node'
    if installed == 'with its own node':
        program(node)
    package(agent / 'install' / 'releases' / '1.11.0' / 'node_modules' / '@earendil-works' / 'pi-coding-agent')
    (agent / 'install' / 'current-version').write_text('1.11.0\n')
    (agent / 'install' / 'managed-install.json').write_text(
        '{"kind":"pi-managed-install","schemaVersion":1,"layout":"releases-v1"}')
    kwargs['command'] = (str(program(agent / 'bin' / 'pi')),)
    path = prepare_pi_terminal(spec, **kwargs).environment.get('PATH', kwargs['environment']['PATH'])
    assert (path.split(os.pathsep)[0] == str(node.parent)) is (installed == 'with its own node')


@pytest.mark.parametrize('on_path', [True, False])
def test_the_node_beside_pi_is_found_when_the_path_has_none(launch_inputs, tmp_path, on_path):
    spec, kwargs = launch_inputs
    manager = tmp_path.resolve() / 'versions' / 'v24'
    cli = package(manager / 'lib' / 'node_modules' / '@earendil-works' / 'pi-coding-agent')
    program(manager / 'bin' / 'node')
    (manager / 'bin' / 'pi').symlink_to(cli)
    machine = tmp_path / 'machine'
    machine.mkdir()
    if on_path:
        program(machine / 'node')
    kwargs.update(command=(str(manager / 'bin' / 'pi'),), environment={'PATH': str(machine)})
    path = prepare_pi_terminal(spec, **kwargs).environment.get('PATH', str(machine)).split(os.pathsep)
    assert path == ([str(machine)] if on_path else [str(machine), str(manager / 'bin')])


@pytest.mark.parametrize('version,refused', [('0.98.9', True), ('0.99.0', False), ('1.11.0', False)])
def test_only_a_version_before_the_lowest_one_is_refused(tmp_path, version, refused):
    from mobe.core.edge.adapters.harness.pi.interface import require_supported_version

    if not refused:
        return require_supported_version(tmp_path / 'pi', version)
    with pytest.raises(ValueError, match='too old.*0.99.0 or newer.*Update Pi with') as caught:
        require_supported_version(tmp_path / 'pi', version)
    assert caught.value.start_precondition_failure is True


@pytest.mark.parametrize('place,command', [
    ('v/lib/node_modules', 'npm --prefix {root}/v install -g --ignore-scripts'),
    ('pnpm/global/5/node_modules', 'pnpm install -g --ignore-scripts'),
    ('yarn/global/node_modules', 'yarn global add --ignore-scripts'),
    ('bun/install/global/node_modules', 'bun install -g --ignore-scripts'),
])
def test_an_old_pi_is_updated_the_way_it_was_installed(tmp_path, place, command):
    from mobe.core.edge.adapters.harness.pi.interface import require_supported_version

    root = tmp_path.resolve()
    installed = package(root / place / '@earendil-works' / 'pi-coding-agent')
    link = tmp_path / 'pi'
    link.symlink_to(installed)
    with pytest.raises(ValueError) as caught:
        require_supported_version(link, '0.98.0')
    assert f'`{command.format(root=root)} {PACKAGE}`' in str(caught.value)


def test_an_old_pi_under_its_former_name_is_replaced(tmp_path):
    from mobe.core.edge.adapters.harness.pi.interface import require_supported_version

    former = '@mariozechner/pi-coding-agent'
    installed = package(tmp_path.resolve() / 'v' / 'lib' / 'node_modules' / former, former)
    with pytest.raises(ValueError) as caught:
        require_supported_version(Path(installed), '0.60.0')
    told = str(caught.value)
    assert f'uninstall -g {former} && npm' in told and told.count(PACKAGE) == 1


def test_a_pi_of_the_official_installer_updates_itself(tmp_path):
    from mobe.core.edge.adapters.harness.pi.interface import require_supported_version

    agent = tmp_path / 'agent'
    package(agent / 'install' / 'releases' / '0.98.0' / 'node_modules' / '@earendil-works' / 'pi-coding-agent')
    (agent / 'install' / 'current-version').write_text('0.98.0\n')
    (agent / 'install' / 'managed-install.json').write_text(
        '{"kind":"pi-managed-install","schemaVersion":1,"layout":"releases-v1"}')
    with pytest.raises(ValueError, match='`pi update`'):
        require_supported_version(program(agent / 'bin' / 'pi'), '0.98.0')
