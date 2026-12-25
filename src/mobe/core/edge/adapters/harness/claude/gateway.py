"""Project a pinned logical model for a managed Claude process.

First terminal start (t1rd, 2026-12-25): each member and model has its own Claude config
directory, so Claude would show its setup pages again after every model change.
``answer_first_run`` answers in that directory's ``.claude.json``, never in the user's own.
- Setup: only ``hasCompletedOnboarding``, and only when the key is absent.
- Trust: only for the workspace mobe made for this agent, while nobody has put anything in
  it, because trust also turns on the settings and hooks a folder brings along.  The proof is
  the exact path ``<agent home>/workspace``, with no link in it.  An entry the folder already
  has is never changed.  Whatever cannot be judged is left to Claude's own question.
- mobe creates that workspace as a Git repository, so an untouched ``.git`` counts as empty.
  Untouched means the files and the ``[core]`` settings ``git init`` writes: a hook or a
  setting such as ``core.fsmonitor`` can run a program.
- A file that is damaged or not a regular file stays; a write that fails changes nothing.  The
  start goes on in each case.
- Reading and writing are two steps.  That is enough because each member and model has a
  directory of its own, and it is written only before a start, while no program of that member
  runs; starts of one member come one after another.
- It is called only while a terminal start is prepared, before Claude runs.  Background
  starts share ``gateway_environment`` and are not answered for.
"""

import json
import os
import re
import stat
from pathlib import Path

from mobe.core.runtime.ports.interface import execution_directory, write_settings
from mobe.kernel import secure_private_directory, write_private_file_atomic

_FILE_ERRORS = (OSError, RuntimeError, ValueError)
_NEW_GIT_FILE = re.compile(r'HEAD|config|description|info/exclude|hooks/[^/]+\.sample')
_NEW_GIT_SETTING = re.compile(
    r'\[core\]|\s*(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks)'
    r' = (true|false|0)')


def gateway_environment(spec, launch, base):
    root = execution_directory(spec, launch)
    model = launch.model_execution.model_id
    config = secure_private_directory(root / 'claude', create=True)
    model_env = {
        'ANTHROPIC_BASE_URL': launch.model_execution.gateway_url,
        'ANTHROPIC_AUTH_TOKEN': 'magpie',
        'ANTHROPIC_SMALL_FAST_MODEL': model,
        'CLAUDE_CODE_SUBAGENT_MODEL': model,
        **{f'ANTHROPIC_DEFAULT_{family}_MODEL': model for family in ('FABLE', 'OPUS', 'SONNET', 'HAIKU')},
    }
    base = {key: value for key, value in base.items() if not key.startswith(('ANTHROPIC_', 'CLAUDE_CODE_USE_'))
            and key not in ('CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN')}
    base.update(CLAUDE_CONFIG_DIR=str(config), CLAUDE_CODE_DISABLE_AUTO_MEMORY='1')
    if launch.runtime_context is None:
        base['HOME'] = str(root)
    write_settings(config, 'settings.json', {'model': model, 'env': model_env})
    return base, model_env


def _raise(error):
    raise error


def _untouched_repository(git):
    if git.is_symlink():
        return False
    for folder, names, files in os.walk(git, onerror=_raise):
        if any((Path(folder) / name).is_symlink() for name in (*names, *files)):
            return False
        if not all(_NEW_GIT_FILE.fullmatch((Path(folder) / name).relative_to(git).as_posix()) for name in files):
            return False
    return all(map(_NEW_GIT_SETTING.fullmatch, (git / 'config').read_text().splitlines()))


def _own_empty_workspace(cwd, agent_home):
    """Whether *cwd* is the workspace mobe made for this agent and nobody has used it yet."""
    try:
        if cwd != Path(agent_home) / 'workspace' or cwd.resolve(strict=True) != cwd:
            return False
        found = [entry.name for entry in cwd.iterdir()]
        return not found or found == ['.git'] and _untouched_repository(cwd / '.git')
    except _FILE_ERRORS:
        return False


def answer_first_run(environment, cwd):
    """Answer Claude's first-run questions that are mobe's to answer, before a terminal start."""
    path = Path(environment['CLAUDE_CONFIG_DIR']) / '.claude.json'
    try:
        state = {}
        if os.path.lexists(path):
            state = json.loads(path.read_bytes()) if stat.S_ISREG(path.lstat().st_mode) else None
        if not isinstance(state, dict):
            return
        answered = {'hasCompletedOnboarding': True, **state}
        projects, folder = state.get('projects', {}), cwd.as_posix()
        if (isinstance(projects, dict) and folder not in projects
                and _own_empty_workspace(cwd, environment.get('MOBE_AGENT_DIR', ''))):
            answered['projects'] = {**projects, folder: {'hasTrustDialogAccepted': True}}
        if answered.keys() != state.keys() or answered.get('projects') != state.get('projects'):
            write_private_file_atomic(path, json.dumps(answered, allow_nan=False).encode())
    except _FILE_ERRORS:
        return
