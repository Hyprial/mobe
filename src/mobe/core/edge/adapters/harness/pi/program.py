"""The installed Pi: where it is, which Node.js it needs, and how the user updates it.

Decision record (hc-only, #2473, 2026-12-25):
- mobe starts the ``pi`` program itself, so any kind of installation works. Its npm
  package is looked at only for its version, the Node.js beside it and the update command.
- An npm installation starts with ``env node``. A version manager such as nvm keeps
  Node.js in the folder of ``pi`` itself, and the PATH of a daemon may not name that
  folder; it is added behind the PATH when the PATH holds no Node.js. The installer
  of pi.dev keeps its own Node.js below the user's data folder, which Pi's launcher
  cannot find under the HOME of an Agent (#2571); that one goes to the front.
- 0.99.0 is the lowest version. It is the first one whose ``--no-extensions`` also
  stops the built-in extensions, and that saves a session at its first message. All
  flags of the start exist since 0.79.0. An older Pi ends with "Unknown option" that
  only its terminal shows, so the version is judged before the start. It is read from
  the package; the program is asked only when there is none, because a restore of many
  Agents would ask it again and again. A version that cannot be read stops nothing.
- Only a Windows path has a drive, so the drive of the program's own path decides
  between the two official installers.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from collections.abc import Mapping
from pathlib import Path

from mobe.kernel import find_npm_package_root, node_of_managed_package
from .bindings.errors import PiStartPreconditionError

_PACKAGE = '@earendil-works/pi-coding-agent'
_OLD_PACKAGE = '@mariozechner/pi-coding-agent'
LOWEST_VERSION = (0, 99, 0)
_GLOBAL_INSTALLS = (
    (('/pnpm/', '/.pnpm/'), 'pnpm install -g --ignore-scripts'),
    (('/yarn/', '/.yarn/'), 'yarn global add --ignore-scripts'),
    (('/install/global/node_modules/',), 'bun install -g --ignore-scripts'),
)


def find_program(command: tuple[str, ...], environment: Mapping[str, str]) -> Path:
    if len(command) != 1 or not command[0]:
        raise ValueError('Pi terminal requires one executable')
    name = command[0]
    found = name if os.path.dirname(name) else shutil.which(name, path=environment.get('PATH'))
    if found is None or not Path(found).is_file():
        raise PiStartPreconditionError(f'Pi command is unavailable: {name!r}. Install Pi and start the Agent again.')
    return Path(os.path.abspath(found))


def _package_root(program: Path) -> Path | None:
    try:
        return find_npm_package_root(program, _PACKAGE)
    except (OSError, ValueError):
        return None


def packaged_version(program: Path) -> str | None:
    """The version in the npm package of *program*, without starting it."""
    root = _package_root(program)
    if root is None:
        return None
    try:
        found = json.loads((root / 'package.json').read_text(encoding='utf-8')).get('version')
    except (OSError, ValueError):
        return None
    number = re.match(r'\d+\.\d+\.\d+', found) if isinstance(found, str) else None
    return number[0] if number else None


def search_path(program: Path, path: str) -> str:
    """*path*, with the folder of the Node.js that belongs to this Pi when Pi would not find it."""
    root = _package_root(program)
    own = None if root is None else node_of_managed_package(root)
    if own is not None:
        return os.pathsep.join(filter(None, (str(Path(own).parent), path)))
    if shutil.which('node', path=path or os.defpath) is not None:
        return path
    folders = [program.parent]
    if root is not None and len(root.parents) > 3 and root.parents[2].name == 'lib':
        folders.append(root.parents[3] / 'bin')
    beside = next((str(folder) for folder in folders if shutil.which('node', path=str(folder))), None)
    return os.pathsep.join(filter(None, (path, beside)))


def update_command(program: Path) -> str:
    """The command that updates this Pi, else the official installer."""
    root = _package_root(program)
    if root is not None and len(root.parents) > 5 and (root.parents[5] / 'install' / 'managed-install.json').is_file():
        return 'pi update'
    resolved = os.path.realpath(program).replace('\\', '/')
    lowered = resolved.lower()
    for marks, install in _GLOBAL_INSTALLS:
        if any(mark in lowered for mark in marks):
            return f'{install} {_PACKAGE}'
    if '/node_modules/' in lowered:
        prefix = resolved.partition('/lib/node_modules/')
        where = f' --prefix {shlex.quote(prefix[0])}' if prefix[1] else ''
        renamed = f'npm{where} uninstall -g {_OLD_PACKAGE} && ' if _OLD_PACKAGE in resolved else ''
        return f'{renamed}npm{where} install -g --ignore-scripts {_PACKAGE}'
    if program.drive:
        return 'powershell -c "irm https://pi.dev/install.ps1 | iex"'
    return 'curl -fsSL https://pi.dev/install.sh | sh'


def require_supported_version(program: Path, version: str) -> None:
    if tuple(map(int, version.split('.'))) >= LOWEST_VERSION:
        return
    raise PiStartPreconditionError(
        f"Pi {version} is too old for mobe, which needs Pi {'.'.join(map(str, LOWEST_VERSION))} or newer. "
        f'Update Pi with `{update_command(program)}`, then start the Agent again.')
