# Decision (t1rd, 2026-12-20): TREE_BYTES is a resource guard on the trusted runner. It was set to 128 MiB
# when replay was introduced in #315, with the tree at 82.3 MiB, and has no other recorded purpose. The dev
# tree crossed 128 MiB around 2026-12-15, so no replay-declared PR replayed after that. Measured on #1422's
# pinned data: the replay fails at 128 MiB and succeeds in 130 s at 256 MiB, with exactly the 7 declared
# residuals. At about +1.5 MiB/day, 256 MiB lasts about 80 days. The 30,000-file cap is unchanged.
"""Replay trusted LibCST transforms on Git blobs without checking out PR code."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci.architecture_review_structure import module_names, safe_path, structural_summary, validate_replay  # noqa: E402
from scripts.refactor.run import simulate  # noqa: E402
from scripts.refactor.transforms.common import Workspace  # noqa: E402
from scripts.refactor.transforms.parsing import TransformContext  # noqa: E402
from scripts.refactor.transforms.scope_policy import classify_path, default_policy  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REGULAR = {'100644', '100755'}
TREE_BYTES = 256 * 1024 * 1024
MANIFEST_BYTES = 256 * 1024


@dataclass(frozen=True)
class Blob:
    mode: str
    oid: str
    size: int


def git(repo, *args, payload=None):
    return subprocess.run(['git', '--no-replace-objects', '-C', str(repo), *args], input=payload,
                          capture_output=True, check=True, timeout=45).stdout


def tree_at(repo, commit):
    tree = {}
    for record in git(repo, 'ls-tree', '-rlz', commit).split(b'\0'):
        if not record:
            continue
        meta, raw_path = record.split(b'\t', 1)
        mode, kind, oid, size = meta.decode('ascii').split()
        path = safe_path(raw_path.decode('utf-8'))
        tree[path] = Blob(mode, oid, int(size) if kind == 'blob' else 0)
    return tree


def blobs(repo, entries):
    entries = list(entries)
    if any(entry.mode not in REGULAR for entry in entries):
        raise ValueError('Replay snapshots require regular Git files')
    unique = {entry.oid: entry for entry in entries}
    if not unique:
        return {}
    if sum(entry.size for entry in entries) > TREE_BYTES:
        raise ValueError('Replay input exceeds the supported snapshot size')
    stream = io.BytesIO(git(repo, 'cat-file', '--batch', payload=''.join(oid + '\n' for oid in unique).encode()))
    result = {}
    for oid, entry in unique.items():
        if stream.readline().decode() != f'{oid} blob {entry.size}\n':
            raise ValueError('Replay could not read the pinned Git blob')
        result[oid] = stream.read(entry.size)
        if stream.read(1) != b'\n':
            raise ValueError('Replay Git blob ended prematurely')
    return result


def checked_commits(repo, request):
    base, head, merge = (request[key] for key in ('base', 'head', 'merge'))
    if any(not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha) for sha in (base, head, merge)):
        raise ValueError('Replay requires exact PR base, head and merge commit SHAs')
    lines = git(repo, 'cat-file', 'commit', merge).split(b'\n\n', 1)[0].splitlines()
    parents = [line.split()[1].decode() for line in lines if line.startswith(b'parent ')]
    if parents != [base, head]:
        raise ValueError('Replay merge commit does not match the exact PR head and base')
    return base, head, merge


def replay_changes(repo, baseline, manifest, stages):
    if len(baseline) > 30_000:
        raise ValueError('Replay snapshot contains too many files')
    original = blobs(repo, baseline.values())
    with TemporaryDirectory(prefix='mobe-review-') as directory:
        root = Path(directory)
        for path, entry in baseline.items():
            destination = root / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(original[entry.oid])
        workspace = Workspace(root, list(baseline))
        reports = simulate(manifest, TransformContext(workspace), stages)
        outcomes = [result for stage in reports for result in stage['rules']]
        refused = [result for result in outcomes if result['status'] != 'applied' or
                   any(diagnostic['severity'] == 'error' for diagnostic in result['diagnostics'])]
        if refused:
            ids = ', '.join(str(result['rule_id'])[:80] for result in refused[:8])
            raise ValueError(f'LibCST did not apply every declared rule ({ids})')
        moves = [(move.src, move.dst) for move in workspace.moves()]
        changed = {path for path in set(baseline) | set(workspace.paths()) if workspace.is_dirty(path)}
        policy = default_policy()
        if protected := sorted(path for path in changed if not classify_path(path, policy)['writable']):
            raise ValueError('Replay changed paths outside the writable scope: ' + ', '.join(protected[:8]))
        before = {path: original[baseline[path].oid] if path in baseline else None for path in changed}
        after = {path: workspace.read(path) if workspace.exists(path) else None for path in changed}
        modes = {path: blob.mode for path, blob in baseline.items()}
        for old, new in moves:
            modes[new] = modes.pop(old, '100644')
        result = {path: (modes.get(path, '100644'), data) if data is not None else (None, None)
                  for path, data in after.items()}
        summary = structural_summary(manifest, outcomes, moves, before, after,
                                     module_names(baseline), module_names(workspace.paths()))
    return result, summary


def residual_patch(path, expected, actual):
    old_mode, before = expected
    new_mode, after = actual
    if expected == actual:
        return None
    if b'\0' in (before or b'') or b'\0' in (after or b''):
        raise ValueError(f'Replay cannot produce a text residual for {path}')
    try:
        old = (before or b'').decode('utf-8')
        new = (after or b'').decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError(f'Replay cannot produce a UTF-8 residual for {path}') from None
    old_lines = io.StringIO(old, newline='\n').readlines()
    new_lines = io.StringIO(new, newline='\n').readlines()
    delta = difflib.unified_diff(old_lines, new_lines, n=0, fromfile='a/' + path, tofile='b/' + path)
    patch = ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n' for line in delta)
    if old_mode != new_mode:
        patch = f'old mode {old_mode or "absent"}\nnew mode {new_mode or "absent"}\n' + patch
    status = 'added' if old_mode is None else 'removed' if new_mode is None else 'modified'
    return json.dumps([None, path, status, patch], ensure_ascii=False)


def residuals(repo, baseline, candidate, replayed, files):
    groups = {file['filename']: {safe_path(name) for name in (file['filename'], file.get('previous_filename')) if name}
              for file in files}
    matched = {path: paths for path, paths in groups.items() if paths.intersection(replayed)}
    reviewed_paths = set().union(*groups.values())
    actual_changes = {path for path in baseline.keys() | candidate.keys() if baseline.get(path) != candidate.get(path)}
    if missing := sorted(actual_changes - reviewed_paths):
        raise ValueError('PR changed-file list omits pinned merge changes: ' + ', '.join(missing[:8]))
    compared = set().union(*matched.values()) | replayed.keys()
    candidate_entries = blobs(repo, [candidate[path] for path in compared if path in candidate])
    unchanged_entries = blobs(repo, [baseline[path] for path in compared - replayed.keys() if path in baseline])
    patches = {}
    for path in sorted(compared):
        expected = replayed.get(path)
        if expected is None:
            original = baseline.get(path)
            expected = (original.mode, unchanged_entries[original.oid]) if original else (None, None)
        entry = candidate.get(path)
        actual = (entry.mode, candidate_entries[entry.oid]) if entry else (None, None)
        if path not in reviewed_paths and expected != actual:
            raise ValueError(f'Declared replay output is missing from the PR: {path}')
        if patch := residual_patch(path, expected, actual):
            patches[path] = patch
    residual_paths = sorted(patches)
    return ({name: [patches.pop(path) for path in sorted(paths) if path in patches] for name, paths in matched.items()},
            residual_paths)


def replay(repo, request):
    base, head, merge = checked_commits(repo, request)
    path = safe_path(request['manifest'])
    manifest_blob = tree_at(repo, head).get(path)
    if not manifest_blob or manifest_blob.size > MANIFEST_BYTES or manifest_blob.mode not in REGULAR:
        raise ValueError('Replay requires a regular manifest of at most 256 KiB at the PR head')
    manifest = json.loads(blobs(repo, [manifest_blob])[manifest_blob.oid])
    stages = validate_replay(manifest, base)
    baseline, candidate = tree_at(repo, base), tree_at(repo, merge)
    replayed, summary = replay_changes(repo, baseline, manifest, stages)
    patches, residual_paths = residuals(repo, baseline, candidate, replayed, request['files'])
    summary['residual_paths'] = residual_paths
    return {'patches': patches, 'summary': summary}


def local_fetch_targets(repo, request):
    merge = request['merge']
    try:
        base, head, _ = checked_commits(repo, request)
    except subprocess.CalledProcessError:
        return [merge]
    missing = []
    for parent in (base, head):
        try:
            git(repo, 'cat-file', 'commit', parent)
        except subprocess.CalledProcessError:
            missing.append(parent)
    return [merge, *missing] if missing else []


def main():
    try:
        request = json.load(sys.stdin)
        merge = request['merge']
        if not isinstance(merge, str) or not re.fullmatch(r'[0-9a-f]{40}', merge):
            raise ValueError('Replay requires the exact PR merge commit SHA')
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            git(ROOT, 'fetch', '--no-tags', '--no-recurse-submodules', '--depth=2', 'origin', merge)
        elif targets := local_fetch_targets(ROOT, request):
            git(ROOT, 'fetch', '--no-tags', '--no-recurse-submodules', '--refmap=', '--no-prune', 'origin', *targets)
        result = replay(ROOT, request)
    except (subprocess.SubprocessError, OSError, RecursionError, SyntaxError, TypeError, KeyError, AttributeError):
        result = {'error': 'Unable to replay the declared transforms on the pinned PR data'}
    except ValueError as error:
        result = {'error': str(error)[:300]}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
