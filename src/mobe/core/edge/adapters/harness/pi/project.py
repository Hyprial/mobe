"""What one Pi start loads from the Agent's own configuration and from the folder it works in.

Decision record (hc-only, #2473, 2026-12-25):
- Pi's own search is switched off for extensions, skills and instruction files, and
  mobe names each allowed one. Instruction files and skills are looked for from the
  Git top folder down to the working folder; outside Git, only in that folder.
- ``.pi`` and ``.agents/skills`` count only in an approved folder. AGENTS.md and
  CLAUDE.md count in every folder, because Pi itself loads them without approval
  (``docs/security.md`` and ``core/resource-loader.js`` of 1.5.0 and 1.11.0).
- A link in place of an allowed file or folder could lead anywhere. In an approved
  folder and in the Agent's own configuration it refuses the start, as before. In a
  folder that is not approved the start must always work, so the file is left out
  and the start says so.
- The extensions of a folder are the ones Pi would choose (``core/package-manager.js``,
  ``collectAutoExtensionEntries``): the entries that its ``package.json`` or index
  file names, else each ``.ts`` or ``.js`` file and each subfolder with such an entry,
  without hidden ones, ``node_modules`` and ignored names. Only direct entries are
  matched with the ignore files, so a pattern with a slash inside never applies.
- An approved folder that other users of the computer can change still starts, and the
  start says so, because its extensions and settings run with the user's rights. The
  owner and the mode decide; access lists and Windows are not looked at, and neither
  is what lies deeper inside an extension folder.
- Settings that name packages, extensions, skills, prompts or themes refuse the start:
  mobe cannot check what they would load.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

from mobe.kernel import current_uid, path_is_reparse, posix_metadata_enforced
from .bindings.errors import PiStartPreconditionError

_CONTEXT_NAMES = ('AGENTS.override.md', 'AGENTS.md', 'AGENTS.MD', 'CLAUDE.md', 'CLAUDE.MD')
_IGNORE_FILES = ('.gitignore', '.ignore', '.fdignore')
_NAMED_RESOURCES = ('packages', 'extensions', 'skills', 'prompts', 'themes')


def folders_from_root(cwd: Path) -> tuple[Path, ...]:
    """The folders from the Git top folder down to *cwd*; outside Git only *cwd*."""
    root = next((folder for folder in (cwd, *cwd.parents) if os.path.lexists(folder / '.git')), cwd)
    return tuple(folder for folder in reversed((cwd, *cwd.parents)) if folder.is_relative_to(root))


def _lookup(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        raise PiStartPreconditionError(f'Pi cannot start: {path} cannot be read: {error}') from error


def _checked(path: Path, root: Path, entry: os.stat_result, is_kind) -> Path:
    if stat.S_ISLNK(entry.st_mode) or path_is_reparse(entry) or not is_kind(entry.st_mode):
        raise PiStartPreconditionError(f'Pi cannot start: {path} is a link or has the wrong type')
    if not path.resolve().is_relative_to(root.resolve()):
        raise PiStartPreconditionError(f'Pi cannot start: {path} leads outside {root}')
    return path


def _folder(path: Path, root: Path) -> Path | None:
    entry = _lookup(path)
    return None if entry is None else _checked(path, root, entry, stat.S_ISDIR)


def _file(path: Path, root: Path) -> Path | None:
    entry = _lookup(path)
    return None if entry is None else _checked(path, root, entry, stat.S_ISREG)


def _listed(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError as error:
        raise PiStartPreconditionError(f'Pi cannot start: {folder} cannot be read: {error}') from error


def _group_is_private(entry: os.stat_result) -> bool:
    """Whether the group is the one that Linux makes for a single user, which has the user's own number."""
    return entry.st_gid == entry.st_uid


def changeable_by_others(paths: Iterable[Path]) -> Path | None:
    """The first of *paths* that another user of this computer can change."""
    if not posix_metadata_enforced():
        return None
    for path in paths:
        entry = _lookup(path)
        if entry is not None and (
                entry.st_uid not in (0, current_uid()) or entry.st_mode & stat.S_IWOTH
                or entry.st_mode & stat.S_IWGRP and not _group_is_private(entry)):
            return path
    return None


def context_file(folder: Path, root: Path) -> Path | None:
    """The one instruction file Pi would use in *folder*."""
    return next((path for path in (_file(folder / name, root) for name in _CONTEXT_NAMES) if path is not None), None)


def skill_folder(path: Path, root: Path) -> Path | None:
    """*path* when it exists; every entry below it must be a plain file or folder."""
    found = _folder(path, root)
    pending = [] if found is None else [found]
    while pending:
        for item in _listed(pending.pop()):
            entry = item.lstat()
            if path_is_reparse(entry) or not (stat.S_ISDIR(entry.st_mode) or stat.S_ISREG(entry.st_mode)):
                raise PiStartPreconditionError(f'Pi cannot start: the skill folder {path} holds a link: {item}')
            if stat.S_ISDIR(entry.st_mode):
                pending.append(item)
    return found


def _entries_named_by(folder: Path) -> list[Path]:
    try:
        manifest = json.loads((folder / 'package.json').read_text(encoding='utf-8-sig'))
        named = manifest['pi']['extensions']
        found = [folder / name for name in named if (folder / name).exists()] if isinstance(named, list) else []
    except (OSError, ValueError, LookupError, TypeError):
        found = []
    return found or [folder / name for name in ('index.ts', 'index.js') if (folder / name).exists()][:1]


def _ignored(name: str, is_folder: bool, patterns: Iterable[str]) -> bool:
    ignored = False
    for line in patterns:
        pattern = line.strip()
        if not pattern or pattern.startswith('#'):
            continue
        negated, pattern = pattern.startswith('!'), pattern.removeprefix('!')
        only_folders, pattern = pattern.endswith('/'), pattern.rstrip('/')
        pattern = pattern.removeprefix('**/').removeprefix('/')
        if '/' not in pattern and (is_folder or not only_folders) and fnmatchcase(name.casefold(), pattern.casefold()):
            ignored = not negated
    return ignored


def extension_files(folder: Path, root: Path) -> tuple[Path, ...]:
    """The extensions Pi would load from *folder*, each a plain file or folder below *root*."""
    if _folder(folder, root) is None:
        return ()
    chosen = _entries_named_by(folder)
    if not chosen:
        patterns = []
        for name in _IGNORE_FILES:
            source = _file(folder / name, root)
            if source is not None:
                patterns += source.read_text(encoding='utf-8', errors='replace').splitlines()
        for item in _listed(folder):
            if item.name.startswith('.') or item.name == 'node_modules' or _ignored(item.name, item.is_dir(), patterns):
                continue
            if item.is_dir():
                entries = _entries_named_by(item)
                if entries:
                    _folder(item, root)
                chosen += entries
            elif item.suffix in ('.ts', '.js'):
                chosen.append(item)
    for path in chosen:
        _checked(path, root, path.lstat(), lambda mode: stat.S_ISREG(mode) or stat.S_ISDIR(mode))
    return tuple(path.resolve() for path in chosen)


def read_settings(path: Path, root: Path, *, required: bool) -> dict[str, object]:
    """The settings in *path*; Pi itself ignores a project file that is not valid, so only *required* refuses it."""
    if _file(path, root) is None:
        return {}
    try:
        settings = json.loads(path.read_text(encoding='utf-8-sig') or '{}')
        if not isinstance(settings, dict):
            raise ValueError('it is not an object')
    except (OSError, ValueError) as error:
        if required:
            raise PiStartPreconditionError(f'Pi cannot start: {path} is not a valid settings file: {error}') from error
        return {}
    named = [name for name in _NAMED_RESOURCES if settings.get(name)]
    skills = settings.get('skills')
    if isinstance(skills, dict) and not skills.get('customDirectories'):
        named = [name for name in named if name != 'skills']
    if named:
        raise PiStartPreconditionError(
            f"Pi cannot start: {path} names {', '.join(named)}, and mobe does not load resources that way. "
            'Remove these settings and put the files into the folders of the same names.')
    return settings
