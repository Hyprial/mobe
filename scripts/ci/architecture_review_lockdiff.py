# GitHub's pull-request file list is a three-dot diff. Its before side is the merge base of the pinned
# base and head commits, not necessarily the newer base.sha tip. The driver asks GitHub for that merge base
# (compare API) and fetches it with the existing depth-1 fetch into the trusted checkout; this module only
# reads blobs and never fetches, because the checkout's history is not ours to deepen.
# Cargo workspace membership includes the root package and path dependencies discovered from Cargo.toml
# data, matching Cargo's local package closure without executing or importing any PR content.
# Every string that reaches the model prompt is validated against a character whitelist first: PR content
# is untrusted, and a crate name or license is a free-text channel into the prompt if it is not checked.
# This module is imported by a script that CI runs as __main__, so it defines its own error class and never
# imports the driver: a second module object would raise a class the driver's except clause does not catch.
"""Structured, fail-closed diffs for large dependency files omitted by GitHub's text patches."""

from __future__ import annotations

import io
import json
import posixpath
import re
import subprocess
import tomllib
import unicodedata
from typing import NoReturn


class DependencyDataError(ValueError):
    """A dependency file cannot be read as trusted structured data; the review stays incomplete."""


ALLOWED_PATHS = frozenset({
    'crates/Cargo.lock',
    'clients/native/Cargo.lock',
    'clients/native/src-tauri/Cargo.lock',
    'packaging/legal/manifest.json',
})
REGISTRY = 'registry+https://github.com/rust-lang/crates.io-index'
BLOB_LIMIT = 5_000_000
WORKSPACE_MANIFEST_LIMIT = 128
LOCK_KEYS = frozenset({'version', 'package', 'metadata'})
PACKAGE_KEYS = frozenset({'name', 'version', 'source', 'checksum', 'dependencies'})
CHECKSUM = re.compile(r'[0-9a-f]{64}')
MANIFEST_KEYS = frozenset({'schema', 'inputs', 'components'})
IDENTITY = ('ecosystem', 'name', 'version')
OTHER_FIELDS = ('artifacts', 'files', 'notice', 'source_lock')
SHA = re.compile(r'[0-9a-f]{40}')
CRATE_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}')
CRATE_VERSION = re.compile(r'[0-9A-Za-z.+-]{1,64}')
MANIFEST_TEXT_LIMIT = 200
VALUE_SHOWN = 80
DEPENDENCY_TABLES = frozenset({'dependencies', 'dev-dependencies', 'build-dependencies'})


def _fail(path, detail) -> NoReturn:
    raise DependencyDataError(f'{path}: {detail}')


def _shown(value) -> str:
    text = repr(value)
    return text if len(text) <= VALUE_SHOWN else text[:VALUE_SHOWN] + '…'


def _git(objects, path, *args):
    try:
        return objects.git(*args)
    except (OSError, subprocess.SubprocessError) as error:
        _fail(path, f'cannot read git objects ({type(error).__name__})')


def _read_blob(objects, sha, path):
    reference = f'{sha}:{path}'
    shown = _git(objects, path, 'cat-file', '-s', reference)
    if shown.returncode != 0:
        _fail(path, f'cannot read blob at {sha}')
    try:
        size = int(shown.stdout.strip())
    except ValueError:
        _fail(path, f'invalid blob size at {sha}')
    if size < 0 or size > BLOB_LIMIT:
        _fail(path, f'blob size {size} exceeds the {BLOB_LIMIT}-byte limit')
    blob = _git(objects, path, 'cat-file', 'blob', reference)
    if blob.returncode != 0 or len(blob.stdout) != size:
        _fail(path, f'cannot read complete blob at {sha}')
    return blob.stdout


def _toml(path, data):
    try:
        value = tomllib.load(io.BytesIO(data))
    except (tomllib.TOMLDecodeError, ValueError) as error:
        _fail(path, f'invalid TOML ({error})')
    if not isinstance(value, dict):
        _fail(path, 'unexpected TOML document shape')
    return value


def _member_path(path, base, member):
    if not isinstance(member, str) or not member or any(char in member for char in '*?[\0'):
        _fail(path, f'invalid workspace member path {member!r}')
    joined = posixpath.normpath(posixpath.join(base, member, 'Cargo.toml'))
    if joined == '..' or joined.startswith('../') or joined.startswith('/'):
        _fail(path, f'workspace member escapes the repository: {member!r}')
    return joined


def _dependency_paths(path, manifest, manifest_path):
    found = []

    def visit(value):
        if not isinstance(value, dict):
            return
        for key, child in value.items():
            if key == 'workspace':
                continue
            if key in DEPENDENCY_TABLES:
                if not isinstance(child, dict):
                    _fail(path, f'{manifest_path}: unexpected {key} shape')
                for name, specification in child.items():
                    if not isinstance(specification, dict) or 'path' not in specification:
                        continue
                    dependency = specification['path']
                    if not isinstance(dependency, str):
                        _fail(path, f'{manifest_path}: invalid path for dependency {name}')
                    found.append(dependency)
            elif isinstance(child, dict):
                visit(child)

    visit(manifest)
    return found


def _workspace_members(objects, sha, lock_path):
    root = posixpath.join(posixpath.dirname(lock_path), 'Cargo.toml')
    document = _toml(lock_path, _read_blob(objects, sha, root))
    workspace = document.get('workspace', {})
    if not isinstance(workspace, dict) or not isinstance(workspace.get('members', []), list):
        _fail(lock_path, f'{root}: unexpected workspace shape')
    pending = []
    if 'package' in document:
        pending.append(root)
    pending.extend(_member_path(lock_path, posixpath.dirname(lock_path), member) for member in workspace.get('members', []))
    seen = set()
    names = set()
    while pending:
        manifest_path = pending.pop(0)
        if manifest_path in seen:
            continue
        if len(seen) >= WORKSPACE_MANIFEST_LIMIT:
            _fail(lock_path, 'workspace manifest limit exceeded')
        seen.add(manifest_path)
        manifest = _toml(lock_path, _read_blob(objects, sha, manifest_path))
        package = manifest.get('package')
        if not isinstance(package, dict) or not isinstance(package.get('name'), str) or not package['name']:
            _fail(lock_path, f'{manifest_path}: missing package name')
        names.add(package['name'])
        base = posixpath.dirname(manifest_path)
        pending.extend(_member_path(lock_path, base, dependency)
                       for dependency in _dependency_paths(lock_path, manifest, manifest_path))
    return names


def _lock_document(path, data):
    document = _toml(path, data)
    version = document.get('version')
    if version is not None and (type(version) is not int or not 1 <= version <= 99):
        _fail(path, f'invalid lock format version {_shown(version)}')
    return document


def _packages(path, document, members):
    if extra := sorted(set(document) - LOCK_KEYS):
        _fail(path, f'unsupported lock file key {extra[0]!r}')
    entries = document.get('package')
    if not isinstance(entries, list):
        _fail(path, 'unexpected lock shape: package must be a list')
    packages = {}
    for entry in entries:
        if not isinstance(entry, dict):
            _fail(path, 'unexpected package shape')
        name = entry.get('name')
        if not isinstance(name, str) or not CRATE_NAME.fullmatch(name):
            _fail(path, f'package name is not a valid crate name: {_shown(name)}')
        version = entry.get('version')
        if not isinstance(version, str) or not CRATE_VERSION.fullmatch(version):
            _fail(path, f'{name}: package version is not a valid crate version: {_shown(version)}')
        if extra := sorted(set(entry) - PACKAGE_KEYS):
            _fail(path, f'{name}: unsupported package field {_shown(extra[0])}')
        source = entry.get('source')
        checksum = entry.get('checksum')
        dependencies = entry.get('dependencies', [])
        if not isinstance(dependencies, list) or any(not isinstance(item, str) for item in dependencies):
            _fail(path, f'{name}: unexpected dependencies shape')
        if source is None:
            if name not in members:
                _fail(path, f'{name}: source-less package is not a workspace member or a direct path dependency; '
                            'paths inherited from workspace.dependencies are not supported')
            if checksum is not None:
                _fail(path, f'{name}: local package unexpectedly has a checksum')
        else:
            if source != REGISTRY:
                _fail(path, f'{name}: unsupported source {_shown(source)}')
            if not isinstance(checksum, str) or not CHECKSUM.fullmatch(checksum):
                _fail(path, f'{name}: crates.io package has no valid SHA-256 checksum')
        key = (name, version, source)
        if key in packages:
            _fail(path, f'{name}: duplicate package version {version}')
        packages[key] = checksum, sorted(dependencies)
    return packages


def _package_diff(before, after, *, local):
    def grouped(packages):
        result = {}
        for name, version, source in packages:
            if (source is None) == local:
                result.setdefault(name, set()).add(version)
        return result

    old, new = grouped(before), grouped(after)
    added, removed, changed = [], [], []
    for name in sorted(old.keys() | new.keys()):
        old_versions = old.get(name, set())
        new_versions = new.get(name, set())
        old_only = sorted(old_versions - new_versions)
        new_only = sorted(new_versions - old_versions)
        if old_only and new_only:
            changed.append([name, old_only, new_only])
        else:
            added.extend([name, version] for version in new_only)
            removed.extend([name, version] for version in old_only)
    return {'added': added, 'removed': removed, 'changed': changed}


def _cargo_diff(objects, path, merge_base, head):
    old, new = (_lock_document(path, _read_blob(objects, sha, path)) for sha in (merge_base, head))
    before = _packages(path, old, _workspace_members(objects, merge_base, path))
    after = _packages(path, new, _workspace_members(objects, head, path))
    if old.get('metadata') != new.get('metadata'):
        _fail(path, 'lock metadata changed')
    relinked = []
    for key in sorted(before.keys() & after.keys(), key=lambda item: item[:2]):
        name, version, _source = key
        if before[key][0] != after[key][0]:
            _fail(path, f'{name}: checksum changed for version {version}')
        if before[key][1] != after[key][1]:
            relinked.append([name, version])
    result = {'path': path, 'kind': 'cargo', 'columns': {'added': ['name', 'version'], 'removed': ['name', 'version'],
                                                         'changed': ['name', 'versions removed', 'versions added'],
                                                         'relinked': ['name', 'version kept, other dependencies']}}
    result.update(_package_diff(before, after, local=False))
    result['local'] = _package_diff(before, after, local=True)
    result['relinked'] = relinked
    formats = [old.get('version'), new.get('version')]
    result['format_changed'] = formats if formats[0] != formats[1] else None
    return result


def _prompt_text(value):
    return (isinstance(value, str) and len(value) <= MANIFEST_TEXT_LIMIT
            and not any(unicodedata.category(char).startswith('C') for char in value))


def _manifest(path, data):
    try:
        document = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        _fail(path, f'invalid JSON ({_shown(str(error))})')
    if not isinstance(document, dict) or not isinstance(document.get('components'), list):
        _fail(path, 'unexpected manifest shape: components must be a list')
    if extra := sorted(set(document) - MANIFEST_KEYS):
        _fail(path, f'unsupported manifest key {_shown(extra[0])}')
    components, others = {}, {}
    for entry in document['components']:
        if not isinstance(entry, dict):
            _fail(path, 'unexpected component shape')
        if extra := sorted(set(entry) - {*IDENTITY, 'license', *OTHER_FIELDS}):
            _fail(path, f'unsupported component field {_shown(extra[0])}')
        identity = tuple(entry.get(key) for key in IDENTITY)
        for field, part in zip(IDENTITY, identity, strict=True):
            if not isinstance(part, str) or not _prompt_text(part) or not part.strip():
                _fail(path, f'component {field} is not valid prompt text: {_shown(part)}')
        license_text = entry.get('license', '')
        if not _prompt_text(license_text):
            _fail(path, f'{identity[1]}: license is not valid prompt text: {_shown(license_text)}')
        rows = components.setdefault(identity, set())
        if rows and license_text not in rows:
            _fail(path, f'{identity[1]}: component version {identity[2]} states two licenses')
        rows.add(license_text)
        others.setdefault(identity, []).append({key: json.dumps(entry.get(key), sort_keys=True) for key in OTHER_FIELDS})
    return components, others


def _license_key(license_text):
    return license_text if license_text.strip() else 'missing'


def _other_fields_changed(before, after):
    counts = {}
    for identity in before.keys() & after.keys():
        for field in OTHER_FIELDS:
            if sorted(row[field] for row in before[identity]) != sorted(row[field] for row in after[identity]):
                counts[field] = counts.get(field, 0) + 1
    return dict(sorted(counts.items()))


def _manifest_diff(before_side, after_side):
    before, before_others = before_side
    after, after_others = after_side
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    ecosystems, licenses = {}, {}
    for identity in added:
        ecosystems[identity[0]] = ecosystems.get(identity[0], 0) + 1
        for license_text in after[identity]:
            license_key = _license_key(license_text)
            licenses[license_key] = licenses.get(license_key, 0) + 1
    relabeled = [[*identity, next(iter(before[identity])), next(iter(after[identity]))]
                 for identity in sorted(before.keys() & after.keys()) if before[identity] != after[identity]]
    return {
        'path': 'packaging/legal/manifest.json',
        'kind': 'third_party_manifest',
        'added_count': len(added),
        'removed_count': len(removed),
        'added': [list(identity) for identity in added],
        'removed': [list(identity) for identity in removed],
        'added_by_ecosystem': dict(sorted(ecosystems.items())),
        'added_by_license': dict(sorted(licenses.items())),
        'missing_license': [list(identity) for identity in added
                            if _license_key(next(iter(after[identity]))) == 'missing'],
        'license_changed': relabeled,
        'other_fields_changed': _other_fields_changed(before_others, after_others),
        'gate_check': 'check_third_party_notices compares this manifest with the lock files',
    }


def dependency_diff(file, pull, objects, merge_base):
    """Return compact structured data for an allowed modified file whose GitHub patch is incomplete.

    merge_base is the before side of GitHub's three-dot diff; the caller has fetched it.
    """
    path = file.get('filename')
    if path not in ALLOWED_PATHS or file.get('status') != 'modified':
        _fail(str(path), 'structured dependency fallback requires an allowed modified file')
    try:
        head = pull['head']['sha']
    except (KeyError, TypeError):
        _fail(path, 'missing head commit SHA')
    if not all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in (merge_base, head)):
        _fail(path, 'merge base or head is not a full commit SHA')
    if path.endswith('/Cargo.lock'):
        return _cargo_diff(objects, path, merge_base, head)
    before = _manifest(path, _read_blob(objects, merge_base, path))
    after = _manifest(path, _read_blob(objects, head, path))
    return _manifest_diff(before, after)
