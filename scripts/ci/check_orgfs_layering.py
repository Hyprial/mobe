"""已知限制：防误接线，不追踪间接别名、跨函数或既有动态站点上游赋值变化；同形同层站点按次数比。

ROSTER_EXCHANGE 是名单交换的六个操作，逐个写精确名字，不用通配。名单决定谁能连进来，要在 zenoh 建立之前就有，
属于网络层的成员表，是 #1928 所说 Tailcat 应保留的部分；对话和业务数据仍只走 zenoh。R3 切换时同时删掉 dm-roster
和旧的 roster-fetch 名单读取，这里的总数最终要减少。ROSTER_DIAL 是名单交换唯一一处拨号，文件、函数和表达式都要相同。

ADDRESS_NOTICE 是设备换地址后通知其他成员的两个操作，也逐个写精确名字。地址是连上对方的前提，不能走 zenoh；R3 之后保留。
通知和回拨都用 ROSTER_DIAL 那一处拨号。ADDRESS_DIALS 是地址簿包装引擎拨号函数的两处：openAddresses 仍调用引擎给的同一个函数，
Try 依次换用学到的地址和记录的地址，对方身份仍由隧道按服务公钥核对。只登记这两处，多一处就要重新评审。
每条拨号登记只放行一次，同一函数里再写一遍同样的拨号仍会被报出。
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

PY, GO = 'src/mobe', 'sidecar/mobe-tailcat'
NETWORK = set('''up down status map-peer unmap-peer expose unexpose map-service unmap-service service-status mobile-expose mobile-unexpose
mailbox-open mailbox-seal derive-client-key peer-key membership-init membership-status roster-fetch member-announce member-revoke authority-repin
authority-set replica-allow replica-offer tailnet-shutdown tailnet-forget dm-seal dm-open invite-create invite-redeem invite-preview-v1
invite-confirm-v1 invite-project-v1 invite-invalidate-v1 invite-decisions invite-withdraw invite-proof invite-challenge signing-key-set'''.split())
ROSTER_EXCHANGE = {'signed-roster-put', 'signed-roster-get', 'roster-exchange', 'roster-proof', 'roster-pull', 'roster-push'}
ADDRESS_NOTICE = {'address-notice', 'address-proof'}
NETWORK |= ROSTER_EXCHANGE | ADDRESS_NOTICE
ROSTER_DIAL = (f'{GO}/internal/membership/validation.go', 'rosterHost.Dial', '<dial>', 'dial', 'h.dial(ctx, Authority{…})')
ADDRESS_DIALS = {
    (f'{GO}/internal/membership/runtime.go', '*Manager.openAddresses/if:m.addresses != nil && dial != nil', '<dial>', 'dial', 'dial(ctx, a)'),
    (f'{GO}/internal/membership/addressbook/book.go', '*Book.Try/loop', '<dial>', 'dial', 'dial(attempt, address)'),
}
PORTS = {name: op for op, names in {
    'dm-roster': 'fetch_dm_roster read_dm_roster _dm_roster start_roster_read',
    'org-admission-fetch': 'fetch_admission_description refresh_org_admission',
    'dm-roster-read': '_dm_roster_source set_dm_roster_source _serve_dm_roster serve_dm_roster',
    'org-admission-read': '_admission_source set_admission_description_source _serve_org_admission serve_org_admission',
}.items() for name in names.split()}
OPS = set(PORTS.values()) | {'dm-roster-description', 'org-admission-description'}
LOCAL_ROSTER = {'org-roster-evidence', 'org-roster-seal', 'org-roster-open'}

UPPER = (f'{PY}/core/domain/', f'{PY}/core/edge/adapters/storage/replicated_spaces/')
CONCRETE = re.compile(r'(?:^|\.)(?:edge\.services\.(?:forwarding|tailnet)|edge\.adapters\.transport\.network)(?:\.|$)')
DIRECT = set('''ForwardingSidecarController ForwardingSidecarSupervisor ForwardingController SidecarRpc
_forwarding_supervisor _start_forwarding_supervisor membership_request _start_membership
SlotAssignments bind_peer_slot unbind_peer_slot reconcile_slot_bindings slot_store_for_app slot_locators
slot_endpoint slot_endpoints slot_locator slot_socket_path slot_socket_paths slot_specs map_peer unmap_peer'''.split())

def mesh_site(node, receivers, path):
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        prefix = (node.module or '') + '.' if isinstance(node, ast.ImportFrom) else ''
        if isinstance(node, ast.ImportFrom) and node.level:
            package = path.split('/')[1:-node.level]
            prefix = '.'.join(package) + '.' + prefix.lstrip('.')
        if any(CONCRETE.search(prefix + item.name) or item.name in DIRECT for item in node.names):
            return 'import'
    if isinstance(node, ast.Name) and node.id in DIRECT and isinstance(node.ctx, ast.Load):
        return node.id
    if isinstance(node, ast.Attribute):
        owner, name = node.value, node.attr
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr' and len(node.args) >= 2:
        owner, key = node.args[:2]
        name = key.value if isinstance(key, ast.Constant) else None
    else:
        return None
    if name in DIRECT:
        return name
    if name in {'request', '_send', 'slots', 'controller', '_controller'}:
        source = ast.unparse(owner)
        if 'SidecarRpc(' in source or source.split('.')[-1] in receivers | {
            'sidecar', 'supervisor', 'forwarding', '_forwarding_supervisor', 'controller', '_controller',
        }:
            return name

def sources(root, sha):
    def git(*args, data=None):
        return subprocess.check_output(['git', '--no-replace-objects', *args], cwd=root, input=data)
    def wanted(path):
        if path.startswith(UPPER):
            return '/__pycache__/' not in path and not path.endswith(('.pyc', '.pyo'))
        return path.endswith('.py') if path.startswith(PY + '/') else path.endswith('.go') and not path.endswith('_test.go')
    def decode(path, data):
        return data.decode(errors='replace' if path.startswith(UPPER) and not path.endswith('.py') else 'strict')
    if sha is not None:
        if not re.fullmatch('[0-9a-f]{40}', sha) or git('cat-file', '-t', sha) != b'commit\n':
            raise ValueError('expected full base commit SHA')
        blobs = {}
        for entry in git('ls-tree', '-rz', sha, '--', PY, GO).decode().split('\0')[:-1]:
            info, path = entry.split('\t', 1)
            if not info.startswith('100'):
                raise ValueError(path)
            if wanted(path):
                blobs[path] = info.split()[2]
        stream = io.BytesIO(git('cat-file', '--batch', data=''.join(f'{oid}\n' for oid in blobs.values()).encode()))
        for path, oid in blobs.items():
            actual, kind, size = stream.readline().decode().split()
            text = decode(path, stream.read(int(size)))
            if actual != oid or kind != 'blob' or stream.read(1) != b'\n':
                raise ValueError(path)
            yield path, text
        return
    def fail(error):
        raise error
    for folder in (PY, GO):
        start = root / folder
        if any(p.is_symlink() or not p.is_dir() for p in (root, start.parent, start)):
            raise ValueError(f'missing or symlink: {start}')
        for directory, dirs, files in os.walk(start, onerror=fail):
            for name in dirs + files:
                path = Path(directory) / name
                if path.is_symlink():
                    raise ValueError(path)
                if name not in dirs and wanted(rel := path.relative_to(root).as_posix()):
                    yield rel, decode(rel, path.read_bytes())

def python_sites(node, add, scope, receivers, forwarding, upper, call=None, branch='', backends=frozenset({'backend'})):
    if upper and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        backends = backends - {arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg) and arg.annotation
                               and not re.search('Forwarding|Sidecar|Tailnet', ast.unparse(arg.annotation))}
    if upper and (purpose := mesh_site(node, receivers | backends, upper)):
        add(scope + branch, 'mesh', purpose, ast.unparse(call or node))
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        scope += '.' + node.name
        receivers = receivers.copy()
        if not isinstance(node, ast.ClassDef):
            receivers.update(a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg) and a.annotation and 'SidecarRpc' in ast.unparse(a.annotation))
    elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        scope += '/' + type(node).__name__
    elif isinstance(node, (ast.Assign, ast.AnnAssign)):
        if isinstance(node.value, ast.Attribute) and node.value.attr in PORTS:
            add(scope, PORTS[node.value.attr], 'bind', ast.unparse(node))
        if (isinstance(node.value, ast.Call) and ast.unparse(node.value.func).endswith('SidecarRpc')
                or isinstance(node, ast.AnnAssign) and 'SidecarRpc' in ast.unparse(node.annotation)):
            receivers.update(ast.unparse(t).split('.')[-1] for t in (node.targets if isinstance(node, ast.Assign) else [node.target]))
    elif isinstance(node, ast.Call):
        owner, _, method = ast.unparse(node.func).rpartition('.')
        if method in PORTS:
            add(scope, PORTS[method], method, ast.unparse(node))
        elif (method in {'membership_request', '_start_membership'} or (forwarding and method == '_send' and len(node.args) == 1 and not node.keywords)
              or method == 'request' and (owner.split('.')[-1] in receivers or 'SidecarRpc(' in owner)):
            action = next((k.value for k in node.keywords if k.arg == 'op'), node.args[0] if node.args else None)
            if method == '_send':
                action = next((v for k, v in zip(action.keys, action.values) if isinstance(k, ast.Constant) and k.value == 'op'), None) if isinstance(action, ast.Dict) else None
            add(scope, action.value if isinstance(action, ast.Constant) and isinstance(action.value, str) else '<dynamic>', method, ast.unparse(node))
    elif isinstance(node, ast.Constant) and node.value in OPS:
        add(scope, node.value, 'wire', node.value)
    for child in ast.iter_child_nodes(node):
        position = scope
        if isinstance(node, ast.If) and not (ast.unparse(node.test) == 'roster' and '_admission_source' in ast.unparse(node)):
            position += '/test' if child is node.test else ('/if:' if child in node.body else '/else:') + ast.unparse(node.test)
        if not (isinstance(node, ast.Subscript) and child is node.slice and isinstance(child, ast.Constant)):
            parent = node if isinstance(node, ast.Call) and child is node.func else None
            context = branch
            if upper and isinstance(node, (ast.Try, ast.TryStar)):
                context += '/' + next(key for key, nodes in ast.iter_fields(node) if child in nodes)
            if upper and isinstance(child, ast.ExceptHandler):
                context += ':' + (ast.unparse(child.type) if child.type else '*')
            if upper and isinstance(child, ast.match_case):
                context += '/case:' + ast.unparse(child.pattern) + (ast.unparse(child.guard) if child.guard else '')
            python_sites(child, add, position, receivers, forwarding, upper, parent, context, backends)

def scan(files):
    required = {f'{PY}/core/edge/services/forwarding/membership/wire.py', f'{PY}/core/edge/services/tailnet/lifecycle/service.py',
                *(f'{GO}/internal/{p}.go' for p in ['membership/runtime', 'membership/operations', 'serve/serve', 'engine/clients'])}
    if required - files.keys() or any(not any(p.startswith(root) and p.endswith('.py') for p in files)
                                      for root in (*UPPER, f'{PY}/core/app/')):
        raise ValueError('missing scan sources')
    rows, dials = Counter(), {ROSTER_DIAL} | ADDRESS_DIALS
    go = {p: text for p, text in files.items() if p.startswith(GO + '/') and p.endswith('.go')}
    manifest = json.loads(subprocess.check_output(['go', 'run', Path(__file__).with_name('orgfs_layering.go')], input=json.dumps(go), text=True))
    if not isinstance(manifest, dict) or manifest.keys() != go.keys():
        raise ValueError('incomplete Go manifest')
    for path, text in files.items():
        def add(scope, op, purpose, site):
            function = scope.split('/', 1)[0]
            if op in LOCAL_ROSTER and (path not in go or (
                path.startswith(f'{GO}/internal/proto/') and purpose in {'switch', 'compare', 'frame', 'assign'}
                and function in {'ParseCommand', 'parseOrgRead', 'OrgReadPrefix', 'Command.OrgReadResult', 'validMembershipResult'}
            )):
                return
            if op == '<local-roster>' and (
                (path == f'{GO}/internal/serve/serve.go' and function == 'handle' and purpose == 'OrgRead')
                or (path == f'{GO}/internal/engine/clients.go' and function == '*Engine.OrgRead'
                    and purpose in {'RosterEvidence', 'WithRosterPeer', 'SealRoster', 'OpenRoster'})
                or (path == f'{GO}/internal/membership/runtime.go' and function == '*Manager.WithRosterPeer'
                    and purpose == 'RosterEvidence')
            ):
                return
            if (path, scope, op, purpose, site) in dials:
                dials.discard((path, scope, op, purpose, site))
            elif op not in NETWORK:
                direction = 'callback' if op.endswith(('-read', '-description', '<callback>')) else 'request'
                rows[path, scope, op, direction, purpose, site] += 1
        if path not in go:
            upper = path if path.startswith(UPPER) else None
            if upper:
                if 'tailcat' in path.lower():
                    add('<module>', 'mesh', 'path', path)
                for line in text.splitlines():
                    for _ in range(line.lower().count('tailcat')):
                        add('<module>', 'mesh', 'text', line.strip())
            if path.endswith('.py'):
                python_sites(ast.parse(text, path), add, '<module>', {'rpc', '_rpc'},
                             path.startswith(f'{PY}/core/edge/services/forwarding/'), upper)
        else:
            if not isinstance(manifest[path], list):
                raise ValueError(path)
            for row in manifest[path]:
                if not isinstance(row, list) or len(row) != 4 or not all(isinstance(s, str) and s for s in row):
                    raise ValueError(path)
                add(*row)
    return rows

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--base-ref', required=True)
    parser.add_argument('--list', action='store_true')
    args = parser.parse_args()
    try:
        base = scan(dict(sources(args.root, args.base_ref)))
        current = scan(dict(sources(args.root, None)))
    except (OSError, SyntaxError, ValueError, subprocess.SubprocessError) as error:
        print('scan failed:', error, file=sys.stderr)
        return 2
    added = current - base
    for row in sorted(current if args.list else added):
        print('added' if row in added else 'existing', added[row] or current[row], *row)
    print('FAIL: register unknown network actions explicitly' if added else 'PASS', f'base={base.total()} candidate={current.total()} added={added.total()}')
    return int(bool(added))

if __name__ == '__main__':
    sys.exit(main())
