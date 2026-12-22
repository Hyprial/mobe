"""Ratchet Tailcat business calls against the actual event commit (design §9).

No editable debt ledger. Identity is lexical scope, action, direction, purpose and
syntax at the site, never line number. Repeated equal sites consume separate rows.
Unknown actions at transport boundaries must be reviewed, including dynamic ones.
"""

import argparse
import ast
from collections import Counter
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PY = 'src/mobe'
GO = 'sidecar/mobe-tailcat'
REQUIRED = {
    f'{PY}/core/edge/services/forwarding/membership/wire.py',
    f'{PY}/core/edge/services/tailnet/lifecycle/service.py',
    f'{GO}/internal/membership/operations.go', f'{GO}/internal/membership/runtime.go',
    f'{GO}/internal/serve/serve.go', f'{GO}/internal/engine/clients.go',
}
NETWORK = set('''up down status map-peer unmap-peer expose unexpose map-service unmap-service
service-status mobile-expose mobile-unexpose mailbox-open mailbox-seal derive-client-key peer-key
membership-init membership-status roster-fetch member-announce member-revoke authority-repin
authority-set replica-allow replica-offer tailnet-shutdown tailnet-forget dm-seal dm-open
invite-create invite-redeem invite-preview-v1 invite-confirm-v1 invite-project-v1
invite-invalidate-v1 invite-decisions invite-withdraw invite-proof invite-challenge'''.split())
PORTS = {
    'dm-roster': {'fetch_dm_roster', 'read_dm_roster', '_dm_roster', 'start_roster_read'},
    'org-admission-fetch': {'fetch_admission_description', 'refresh_org_admission'},
    'dm-roster-read': {'_dm_roster_source', 'set_dm_roster_source', '_serve_dm_roster', 'serve_dm_roster'},
    'org-admission-read': {'_admission_source', 'set_admission_description_source',
                           '_serve_org_admission', 'serve_org_admission'},
}
BUSINESS = set(PORTS) | {'org-admission-description', 'dm-roster-description'}
SHARED = {'membership_request', '_start_membership', 'rpc.request', '_rpc.request'}


def source(path):
    return (path.startswith(PY + '/') and path.endswith('.py') or
            path.startswith(GO + '/') and path.endswith('.go') and not path.endswith('_test.go'))


def git(root, *args, data=None):
    return subprocess.run(['git', '--no-replace-objects', *args], cwd=root, input=data,
                          stdout=subprocess.PIPE, check=True).stdout


def baseline(root, sha):
    if not re.fullmatch('[0-9a-f]{40}', sha) or git(root, 'cat-file', '-t', sha) != b'commit\n':
        raise ValueError('--base-ref requires a full commit SHA')
    entries = git(root, 'ls-tree', '-rz', sha, '--', PY, GO).decode().split('\0')
    blobs = {}
    for entry in entries[:-1]:
        info, path = entry.split('\t', 1)
        mode, kind, oid = info.split()
        if kind != 'blob' or not mode.startswith('100'):
            raise ValueError(f'unsupported base entry {path}')
        if source(path):
            blobs[path] = oid
    batch = io.BytesIO(git(root, 'cat-file', '--batch', data=''.join(f'{oid}\n' for oid in blobs.values()).encode()))
    for path, oid in blobs.items():
        actual, kind, size = batch.readline().decode().split()
        content = batch.read(int(size))
        if actual != oid or kind != 'blob' or batch.read(1) != b'\n':
            raise ValueError(f'invalid base blob {path}')
        yield path, content.decode()


def candidate(root):
    def fail(error):
        raise error

    for folder in (PY, GO):
        for directory, dirs, files in os.walk(root / folder, onerror=fail):
            for name in dirs + files:
                path = Path(directory) / name
                if path.is_symlink():
                    raise ValueError(f'unsupported symlink {path}')
                relative = path.relative_to(root).as_posix()
                if source(relative):
                    yield relative, path.read_text(encoding='utf-8')


class PythonSites(ast.NodeVisitor):
    def __init__(self, path, rows):
        self.path, self.rows = path, rows
        self.scope = []
        self.aliases = {}
        self.guards = []

    def scoped(self, node):
        outer = self.aliases
        self.aliases = outer.copy()
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()
        self.aliases = outer

    visit_ClassDef = visit_AsyncFunctionDef = visit_FunctionDef = scoped

    def visit_If(self, node):
        self.visit(node.test)
        shared_callback = any(isinstance(n, ast.Attribute) and n.attr == '_admission_source'
                              for stmt in node.orelse for n in ast.walk(stmt))
        for arm, body in [('if', node.body), ('else', node.orelse)]:
            prune = shared_callback and arm == 'if' and isinstance(node.test, ast.Name) and node.test.id == 'roster'
            if not prune:
                self.guards.append(f'{arm} {ast.unparse(node.test)}')
            for stmt in body:
                self.visit(stmt)
            if not prune:
                self.guards.pop()

    def values(self, expr):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return {expr.value}
        if isinstance(expr, ast.Name):
            return self.aliases.get(expr.id, set())
        if isinstance(expr, ast.Attribute):
            owner = expr.value
            receiver = getattr(owner, 'id', getattr(owner, 'attr', ''))
            qualified = f'{receiver}.{expr.attr}'
            return {expr.attr, qualified} | self.aliases.get(qualified, set())
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == 'get':
            return self.values(expr.func.value)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == 'getattr' and len(expr.args) >= 2:
            return self.values(expr.args[1])
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            return {a + b for a in self.values(expr.left) for b in self.values(expr.right)}
        if isinstance(expr, ast.IfExp):
            return (self.values(expr.body) or {'<dynamic>'}) | (self.values(expr.orelse) or {'<dynamic>'})
        if isinstance(expr, ast.Subscript):
            return self.values(expr.value)
        if isinstance(expr, ast.Dict):
            for key, value in zip(expr.keys, expr.values):
                if isinstance(key, ast.Constant) and key.value == 'op':
                    return self.values(value) or {'<dynamic>'}
            return set().union(*(self.values(v) for v in expr.values))
        if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
            return set().union(*(self.values(v) for v in expr.elts))
        return set()

    def visit_ImportFrom(self, node):
        for name in node.names:
            self.aliases[name.asname or name.name] = {name.name}

    def assignment(self, node):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        self.guards.append('assign ' + ', '.join(map(ast.unparse, targets)))
        self.generic_visit(node)
        self.guards.pop()
        for target in targets:
            if isinstance(target, (ast.Name, ast.Attribute)):
                key = ast.unparse(target)
                self.aliases[key] = self.aliases.get(key, set()) | self.values(node.value)

    visit_Assign = visit_AnnAssign = visit_NamedExpr = assignment

    def visit_MatchValue(self, node):
        for op in self.values(node.value) & BUSINESS:
            self.record(op, 'match', node.value)
        self.generic_visit(node)

    def record(self, op, purpose, expr):
        if op not in NETWORK:
            site = ' / '.join([*self.guards, ast.unparse(expr)])
            self.rows[self.path, '.'.join(self.scope) or '<module>', op, purpose, site] += 1

    def visit_Call(self, node):
        names = self.values(node.func)
        if isinstance(node.func, ast.Name):
            names = names | {node.func.id}
        args = node.args
        if 'partial' in names and args:
            names = self.values(args[0])
            args = args[1:]
        if '_MembershipSidecar' in names:
            args = args[1:]
        for op, ports in PORTS.items():
            if names & ports:
                self.record(op, 'narrow port', node)
            if names & {'submit', 'map', 'run_in_executor', 'call_soon', 'to_thread'}:
                if any(self.values(arg) & ports for arg in args):
                    self.record(op, 'scheduled port', node)
        for kw in node.keywords:
            if kw.arg in {'dm_roster_source', 'admission_source'}:
                op = 'dm-roster-read' if kw.arg == 'dm_roster_source' else 'org-admission-read'
                self.record(op, 'callback injection', kw)
        action = next((k.value for k in node.keywords if k.arg in ('op', 'operation')),
                      args[0] if args else None)
        if '_send' in names and isinstance(action, ast.Dict) and any(
            isinstance(key, ast.Constant) and key.value == 'op' for key in action.keys
        ):
            for op in self.values(action):
                self.record(op, 'send frame', node)
        elif names & (SHARED | {'_MembershipSidecar'}):
            actions = self.values(action) if not isinstance(action, ast.Attribute) else set()
            for op in actions or {'<dynamic>'}:
                self.record(op, 'shared port', node)
        elif names & {'frozenset', 'set'}:
            for op in self.values(action) & BUSINESS:
                self.record(op, 'operation set', node.func)
        elif not names & {'getattr', 'dumps'}:
            for op in self.values(action) & BUSINESS:
                self.record(op, 'dispatch', node)
        self.generic_visit(node)

    def visit_Dict(self, node):
        for key, value in zip(node.keys, node.values):
            for op in self.values(key) & BUSINESS:
                self.record(op, 'dispatch table', key)
            if isinstance(key, ast.Constant) and key.value in ('op', 'event'):
                for op in self.values(value) & BUSINESS:
                    self.record(op, 'frame', key)
        self.generic_visit(node)

    def visit_Compare(self, node):
        for operand in [node.left, *node.comparators]:
            for op in self.values(operand) & BUSINESS:
                self.record(op, 'dispatch', node.left)
        self.generic_visit(node)


def scan(files):
    missing = REQUIRED - files.keys()
    if missing or not any(p.startswith(PY + '/core/app/') for p in files):
        raise ValueError(f'missing scan sources: {sorted(missing) or "core/app"}')
    rows = Counter()
    go = {}
    for path, text in files.items():
        if path.endswith('.go'):
            go[path] = text
        else:
            tree = ast.parse(text, filename=path)
            if path in REQUIRED and not tree.body:
                raise ValueError(f'empty source {path}')
            PythonSites(path, rows).visit(tree)
    result = subprocess.run(['go', 'run', str(Path(__file__).with_name('orgfs_layering.go'))],
                            input=json.dumps(go), text=True, stdout=subprocess.PIPE, check=True)
    manifest = json.loads(result.stdout)
    if not isinstance(manifest, dict) or manifest.keys() != go.keys():
        raise ValueError('incomplete Go manifest')
    for path, sites in manifest.items():
        if not isinstance(sites, list):
            raise ValueError(f'invalid Go manifest: {path}')
        for site in sites:
            if not isinstance(site, list) or len(site) != 4 or not all(isinstance(s, str) and s for s in site):
                raise ValueError(f'invalid Go site: {path}')
            if site[1] not in NETWORK:
                rows[(path, *site)] += 1
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--base-ref', required=True)
    parser.add_argument('--list', action='store_true')
    args = parser.parse_args()
    try:
        base = scan(dict(baseline(args.root, args.base_ref)))
        current = scan(dict(candidate(args.root)))
    except (OSError, SyntaxError, ValueError, subprocess.SubprocessError) as error:
        print('scan failed:', error, file=sys.stderr)
        return 2
    added = current - base
    for row in sorted(current if args.list else added):
        path, scope, op, purpose, site = row
        if op.endswith(('-read', '-description')) or op == '<callback>':
            direction = 'callback'
        elif op == '<dial>' or purpose in {'exchange', 'exchangeVersion', 'ExchangeRedemption'}:
            direction = 'outbound'
        elif 'ServeControl' in scope or 'if remote /' in site:
            direction = 'inbound'
        else:
            direction = 'local'
        print('added' if row in added else 'existing', added[row] or current[row], path, scope,
              op, direction, purpose, site)
    print('FAIL' if added else 'PASS', f'base={base.total()} candidate={current.total()} added={added.total()}')
    return int(bool(added))


if __name__ == '__main__':
    sys.exit(main())
