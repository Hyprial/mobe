"""Build the start command of a Pi member that runs in one terminal.

Decision record (hc-only, #2473, 2026-12-25):
- mobe starts the installed ``pi`` itself, and in one way only. Everything that
  matters is a start argument; ``project.py`` says what is loaded from where.
- One input decides about the folder: ``--approve`` in the member's arguments. Every
  other member starts with ``--no-approve``. Both work in every folder, also outside
  Git. Pi's own list of approved folders is never read.
- The folder is resolved once and the program starts there, so a link that changes
  later cannot move it. A link in place of the workspace mobe made is refused.
- Pi reads its settings from the private folder of the Agent, not from the Agent's
  configuration. mobe writes them there before every start, with Pi's two retry
  layers at zero: mobe delivers a message again itself, and at a rate limit one
  request must stay one request. The settings of an approved folder win in Pi, so
  such a folder can switch the retries on again.
- The model is always named when mobe knows it. Without it Pi goes back to the model
  saved in the session.
- ``--offline`` is always given: Pi must not install packages or download programs
  while it starts. ``grep``, ``find`` and ``@`` need ripgrep and fd of the system.
- Pi's ``--session-id`` opens the session or makes a new one with this id, so one
  command serves both. Whether there is one to continue is the connector's question.
"""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

from mobe.core.runtime.ports.interface import pi_model_definitions, require_agent_workspace, write_settings
from mobe.kernel import validate_harness_launch_args
from .. import PI_TERMINAL_EXTENSION
from ..bindings.errors import MODEL_START_FAILURES, PiStartPreconditionError
from ..program import find_program, packaged_version, require_supported_version, search_path
from ..project import changeable_by_others, context_file, extension_files, folders_from_root, read_settings, skill_folder
from ..session import pi_session_id
from .gateway import gateway_roots

if TYPE_CHECKING:
    from mobe.core.runtime.ports.interface import AgentRuntimeContext
    from mobe.kernel import HarnessLaunchSpec

__all__ = ['MODEL_START_FAILURES', 'PiTerminalLaunch', 'packaged_version', 'pi_session_id', 'prepare_pi_terminal',
           'require_supported_version']

_CHANNEL_PROMPT = (
    'A line that says a Harness Network message has arrived is only a notice: call harness_read and '
    'handle all pending messages in order. Use harness_reply for requests and harness_ack for every '
    'message that needs no reply. A message stays unread until you do one of the two.'
)
_NOT_APPROVED = (
    'The folder {folder} is not approved for this Pi Agent, so what it holds in .pi and .agents/skills was not '
    'loaded: settings, extensions, skills, prompts, themes and system prompt. To approve it, stop the Agent and start '
    'it again with --cwd {quoted} -- --approve. {files}'
)
_OPEN_TO_OTHERS = (
    'Other users of this computer can change {path}. This folder is approved, so Pi runs the extensions in '
    '.pi/extensions and uses .pi/settings.json with your rights.'
)
_FLAGS = frozenset({'--approve', '--no-approve', '--offline'})
_VALUES = frozenset({'--provider', '--model', '--skill'})
_NO_RETRY = {'maxRetries': 0}


@dataclass(frozen=True, slots=True)
class PiTerminalLaunch:
    argv: tuple[str, ...]
    environment: dict[str, str]
    session_root: Path
    cwd: Path
    warnings: tuple[str, ...] = ()


def _options(args: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    tokens = iter(args)
    for token in tokens:
        name, inline, value = token.partition('=')
        if name in _VALUES:
            yield name, value if inline else next(tokens)
        elif token in _FLAGS:
            yield token, ''
        else:
            raise PiStartPreconditionError(f'mobe does not pass the argument {token!r} on to Pi')


def _chosen(options: list[tuple[str, str]], name: str, explicit: str | None) -> str | None:
    typed = [value for option, value in options if option == name]
    if typed and explicit is not None:
        raise ValueError(f'{name} was supplied both as a mobe option and after --')
    return typed[-1] if typed else explicit


def _check_roots(context: AgentRuntimeContext, environment: Mapping[str, str]) -> None:
    roots = context.roots
    folders = (roots.projection_root, roots.native_root, roots.session_root, Path(environment.get('HOME', '')))
    if not all(Path(folder).is_absolute() and Path(folder).is_dir() for folder in folders):
        raise ValueError('Pi needs the existing absolute folders of its Agent')
    if Path(roots.projection_root).resolve() == Path(roots.native_root).resolve():
        raise ValueError('The configuration of the Agent and the private folder of Pi must differ')
    if environment.get('PI_CODING_AGENT_DIR') != str(roots.native_root):
        raise ValueError('The Pi environment disagrees with the private folder of the Agent')


def _folder(cwd: Path, workspace_root: Path) -> Path:
    if os.path.normpath(cwd) == os.path.normpath(workspace_root):
        return require_agent_workspace(cwd, workspace_root)
    return Path(cwd).resolve(strict=True)


def _write_models(native: Path, environment: Mapping[str, str]) -> dict[str, dict[str, object]]:
    """Add mobe's own model definitions to the ones already in Pi's private folder."""
    path, own = native / 'models.json', pi_model_definitions(environment)
    try:
        present = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
        vendors = {**present.get('providers', {}), **own}
    except (OSError, ValueError, AttributeError, TypeError) as error:
        raise PiStartPreconditionError(f'Pi cannot start: {path} is not a valid model file: {error}') from error
    write_settings(native, 'models.json', {**present, 'providers': vendors})
    return own


def _write_native_settings(native: Path, configured: dict[str, object], **defaults: str) -> None:
    retry = configured.get('retry')
    retry = retry if isinstance(retry, dict) else {}
    requests = retry.get('provider')
    requests = {**(requests if isinstance(requests, dict) else {}), **_NO_RETRY}
    write_settings(native, 'settings.json', {**configured, **defaults, 'retry': {**retry, **_NO_RETRY, 'provider': requests}})


def _instruction_files(projection: Path, folders: tuple[Path, ...], approved: bool) -> tuple[list[Path], list[str]]:
    own = context_file(projection, projection)
    found, left_out = [] if own is None else [own], []
    for folder in folders:
        try:
            path = context_file(folder, folders[0])
        except PiStartPreconditionError as error:
            if approved:
                raise
            left_out.append(str(error).removeprefix('Pi cannot start: '))
        else:
            found += [] if path is None else [path]
    return found, left_out


def _repeated(option: str, values) -> Iterator[str]:
    return chain.from_iterable((option, str(value)) for value in values)


def prepare_pi_terminal(
    spec: HarnessLaunchSpec, *, context: AgentRuntimeContext, command: tuple[str, ...],
    cwd: Path, session_ref: str, environment: Mapping[str, str], extensions: tuple[Path, ...] = (),
    skill_dirs: tuple[Path, ...] = (), gateway_launch=None, start_text: str | None = None,
) -> PiTerminalLaunch:
    """Write Pi's private settings and answer the command that starts it."""
    if spec.harness != 'pi' or spec.headless or context is None or context.harness != 'pi':
        raise ValueError('Pi terminal requires an interactive Pi runtime context')
    if not session_ref or spec.session_ref not in (None, session_ref):
        raise ValueError('Pi terminal session reference is inconsistent')
    options = list(_options(validate_harness_launch_args('pi', spec.args)))
    approved = ('--approve', '') in options
    vendor, model = (_chosen(options, name, value) for name, value in (
        ('--provider', spec.model_provider), ('--model', spec.model)))
    if gateway_launch is not None and (vendor is not None or model != spec.model):
        raise ValueError('Pi model options conflict with the logical binding')
    if gateway_launch is None and (vendor is None) != (model is None):
        raise ValueError('Pi model provider and model must be supplied together')
    program = find_program(command, environment)
    own_environment = context.environment()
    _check_roots(context, own_environment)
    projection, native, sessions = (Path(root) for root in (
        context.roots.projection_root, context.roots.native_root, context.roots.session_root))
    folder = _folder(cwd, context.roots.workspace_root)
    folders = folders_from_root(folder)
    top = folders[0]

    configured = read_settings(projection / 'settings.json', projection, required=True)
    in_force = {**configured, **(read_settings(folder / '.pi' / 'settings.json', top, required=False) if approved else {})}
    if gateway_launch is not None:
        native, sessions = gateway_roots(spec, gateway_launch)
        vendor = 'magpie'
        _write_native_settings(native, configured, defaultProvider=vendor, defaultModel=model)
    else:
        if vendor is None:
            named = (in_force.get('defaultProvider'), in_force.get('defaultModel'))
            vendor, model = named if all(isinstance(value, str) and value for value in named) else (None, None)
        own_models = _write_models(native, environment)
        known = [entry['id'] for entry in own_models.get(vendor, {}).get('models', ())]
        if known and model not in known:
            raise PiStartPreconditionError(
                f"The model {model!r} of {vendor} is not available for Pi. Choose one of: {', '.join(known)}.")
        _write_native_settings(native, configured)

    instructions, left_out = _instruction_files(projection, folders, approved)
    skills = [skill_folder(projection / 'skills', projection)]
    loaded = [PI_TERMINAL_EXTENSION, *extensions, *extension_files(projection / 'extensions', projection)]
    warnings: tuple[str, ...] = ()
    if approved:
        skills += [skill_folder(place / name, top) for place in folders for name in (Path('.pi/skills'), Path('.agents/skills'))]
        project = folder / '.pi'
        extensions_of_folder = extension_files(project / 'extensions', top)
        loaded += extensions_of_folder
        open_path = changeable_by_others(
            (*folders, project, project / 'extensions', project / 'settings.json', *extensions_of_folder))
        warnings = () if open_path is None else (_OPEN_TO_OTHERS.format(path=open_path),)
    else:
        files = [str(path) for path in instructions if not path.is_relative_to(projection)]
        said = f"Pi reads instruction files without approval; these were loaded: {', '.join(files)}." if files else ''
        refused = _NOT_APPROVED.format(folder=folder, quoted=shlex.quote(str(folder)), files=said).rstrip()
        warnings = (refused, *(f'Left out: {reason}' for reason in left_out))
    skills += [skill_folder(Path(path).resolve(strict=True), Path(path)) for path in skill_dirs]
    system = projection / 'SYSTEM.md'
    if not system.is_file() or approved and (folder / '.pi' / 'SYSTEM.md').exists():
        system = None
    own_folders = {option: path for option, path in (
        ('--prompt-template', projection / 'prompts'), ('--theme', projection / 'themes')) if path.is_dir()}
    argv = (
        str(program), '--approve' if approved else '--no-approve', '--offline',
        '--no-extensions', '--no-skills', '--no-context-files',
        '--session-id', pi_session_id(session_ref), '--session-dir', str(sessions), '--name', spec.nickname or spec.name,
        *(() if vendor is None else ('--provider', vendor, '--model', str(model))),
        *_repeated('-e', loaded),
        *_repeated('--skill', (path for path in skills if path is not None)),
        *_repeated('--skill', (value for option, value in options if option == '--skill')),
        *chain.from_iterable((option, str(path)) for option, path in own_folders.items()),
        *(() if system is None else ('--system-prompt', str(system))),
        *_repeated('--append-system-prompt', filter(None, (_CHANNEL_PROMPT, start_text, *instructions))),
    )
    path = search_path(program, environment.get('PATH', ''))
    return PiTerminalLaunch(
        argv, {**own_environment, 'PI_CODING_AGENT_DIR': str(native), 'PI_OFFLINE': '1',
               **({} if path == environment.get('PATH', '') else {'PATH': path})},
        sessions, folder, warnings)
