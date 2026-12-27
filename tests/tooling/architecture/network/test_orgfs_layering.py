from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[4]
PY = 'src/mobe/core/app/client.py'
GO = 'sidecar/mobe-tailcat/internal/membership/runtime.go'
WIRE = 'src/mobe/core/edge/services/forwarding/membership/wire.py'
CALL = 'def read(port):\n    port.fetch_dm_roster(target)\n'
GO_CALL = 'package p\nfunc issue() { m.publishDMRoster(ctx, r, peer) }\n'

def snapshot(root):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=root, text=True).strip()
    git('init', '-q')
    git('add', '-A')
    return git('-c', 'user.email=test@example.invalid', '-c', 'user.name=fixture', 'commit-tree', git('write-tree'), '-m', 'base')

def check(root, base, code=0):
    result = subprocess.run([sys.executable, ROOT / 'scripts/ci/check_orgfs_layering.py', '--root', root,
                             '--base-ref', base, '--list'], text=True, capture_output=True)
    output = result.stdout + result.stderr
    assert result.returncode == code and ('added=0', 'added ', 'scan failed')[code] in output, output
    return output

@pytest.fixture
def tree(tmp_path):
    for name in (PY, WIRE, 'src/mobe/core/edge/services/tailnet/lifecycle/service.py', GO,
                 'src/mobe/core/domain/a.py', 'src/mobe/core/edge/adapters/storage/replicated_spaces/a.py',
                 *(f'sidecar/mobe-tailcat/internal/{p}.go' for p in ['membership/operations', 'serve/serve', 'engine/clients'])):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text({PY: CALL, GO: GO_CALL}.get(name, 'package p\n' if name.endswith('.go') else 'pass\n'))
    return tmp_path, snapshot(tmp_path)

def test_live():
    out = check(ROOT, subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip())
    assert all(name in out for name in ['fetch_dm_roster', 'ServeControl', 'dm-roster-read'])

@pytest.mark.parametrize('code', [
    '# TaIlCaT', 'from mobe.core.edge.services import tailnet as impl',
    'import mobe.core.edge.services.forwarding.slots as impl', 'app._forwarding_supervisor',
    'getattr(backend, "controller")', 'bind_peer_slot(app, peer, address)',
    'rpc.request("status", {})', 'getattr(rpc, "request")("roster-fetch", {})',
    'getattr(x, "membership_request")("org-roster-open", {})', 'client.membership_request("map-peer", {})',
    'def use(client: SidecarRpc): client.request("status", {})', 'backend.controller.map_peer(a, b, c)',
])
def test_mesh_dependency(tree, code):
    root, _ = tree
    file = root / 'src/mobe/core/domain/a.py'
    file.write_text(code + '\n')
    base = snapshot(root)
    file.write_text((code + '\n') * 2)
    assert 'mesh' in check(root, base, 1)
    file.write_text('mesh.status(binding)\nhttp.request(config(), {})')
    check(root, base)
    (root / 'src/mobe/core/edge/adapters/storage/replicated_spaces/a.py').write_text(code)
    assert 'mesh' in check(root, base, 1)

@pytest.mark.parametrize('before,after', [
    ('pass', 'from ....services import tailnet as impl'),
    ('match mode:\n    case "ready": rpc.request("status", {})\n    case _: pass',
     'match mode:\n    case "ready": pass\n    case _: rpc.request("status", {})'),
    ('SidecarRpc(path)', 'SidecarRpc(path).request("status", {})'),
    ('SidecarRpc(path)', 'getattr(SidecarRpc(path), "request")("status", {})'),
    ('try: pass\nexcept OSError: rpc.request("status", {})', 'try: rpc.request("status", {})\nexcept OSError: pass'),
])
def test_mesh_changed_site(tree, before, after):
    root, _ = tree
    file = root / 'src/mobe/core/edge/adapters/storage/replicated_spaces/a.py'
    file.write_text(before)
    base = snapshot(root)
    file.write_text(after)
    assert ' mesh request ' in check(root, base, 1)

def test_mesh_neutral_controller(tree):
    root, base = tree
    (root / 'src/mobe/core/domain/a.py').write_text('def panel(view): return view.controller')
    check(root, base)

@pytest.mark.parametrize('name,text', [('TailCat.toml', 'enabled = true'), ('config.toml', '# TaIlCaT')])
def test_mesh_other_sources(tree, name, text):
    root, base = tree
    (root / 'src/mobe/core/domain' / name).write_text(text)
    assert ' mesh request ' in check(root, base, 1)

def test_mesh_binary(tree):
    root, base = tree
    (root / 'src/mobe/core/domain/blob.bin').write_bytes(b'\xff')
    check(root, base)
    check(root, snapshot(root))

def test_mesh_view(tree):
    root, base = tree
    (root / 'src/mobe/core/domain/a.py').write_text('class View: controller = "dashboard"\ndef panel(backend: View): return backend.controller')
    check(root, base)

def test_mesh_path_and_missing_root(tree):
    root, base = tree
    file = root / 'src/mobe/core/domain/a.py'
    renamed = file.rename(file.with_name('TailCat.py'))
    assert 'TailCat.py' in check(root, base, 1)
    renamed.unlink()
    check(root, base, 2)

def test_network(tree):
    root, base = tree
    (root / PY).write_text('\n' + CALL + '''def network(sidecar: SidecarRpc, http):
    sidecar.request('status', {})
    sidecar.membership_request('map-peer', {})
    sidecar.request('dm-seal', {})
    other = http.read
    other(target)
    http.request(config(), {})
''')
    (root / WIRE).write_text('self._send({"op": "status"})')
    worker = root / 'src/mobe/core/edge/adapters/platform/worker/daemon_link.py'
    worker.parent.mkdir(parents=True)
    worker.write_text('self._send(build_control_frame(payload))\nframe = build_control_frame(payload)\nself._send(frame)')
    (root / GO).write_text(GO_CALL + 'func net() { r.Op = "status"; map[string]func(){"map-peer":run}[r.Op](); '
                           'm.exchange(ctx, pin, Request{Op: "roster-fetch"}, self) }')
    check(root, base)

@pytest.mark.parametrize('path,code', [
    (PY, CALL.replace('port.fetch', 'for target in targets: port.fetch')),
    (PY, 'def f(sidecar: SidecarRpc): sidecar.request(config(), {})'),
    (PY, 'client = SidecarRpc(); client.request(action, {})'),
    (PY, 'op = "status"\nif flag: op = config()\nrpc.request(op, {})'),
    (PY, 'port.membership_request("new-business", {})'),
    (WIRE, 'port._send({"op": "new-business"})'), (WIRE, 'port._send(config())'), (WIRE, 'self._send(frame)'),
    (PY, 'def f(port): reader = port.fetch_dm_roster; reader(target)'),
    (PY, CALL.replace('read(', 'moved(')), (PY, CALL.replace('target', 'other')),
    (PY, CALL.replace('port.fetch', 'if ok: port.fetch')),
    (PY, 'def read(port):\n    if port.fetch_dm_roster(target): pass'),
    (GO, 'package p\nfunc issue() { if m.publishDMRoster(ctx, r, peer) { run() } }'),
    (GO, GO_CALL.replace('m.publish', 'if ok { m.publish').replace(' }', ' } }')),
    (GO, 'package p\nfunc x(){ r.Op = "new-business" }'),
    (GO, 'package p\nfunc x(){ map[string]func(){"new-business": run}[r.Op]() }'),
    (GO, 'package p\nfunc x(){ handlers[r.Op]() }'),
    (GO, GO_CALL.replace('m.publish', 'for { m.publish').replace(' }', ' } }')),
    (GO, 'package p\nfunc x(){ op := "status"; if flag { op = config() }; m.exchange(ctx,pin,Request{Op:op},s) }'),
    (GO, 'package p\nfunc x(){ switch r.Op { case "new-business": run() } }'),
    (GO, 'package p\nfunc x(){ client.DialTCPPort(ctx, port) }'),
    (GO, GO_CALL + 'func remote(){ eng.OrgRead(ctx, cmd) }'),
    (GO, GO_CALL + 'func remote(){ m.RosterEvidence(scope, peer) }'),
    (GO, GO_CALL + 'func remote(){ m.WithRosterPeer(scope, peer, pin, apply) }'),
    (GO, GO_CALL + 'func remote(){ k.SealRoster(self, peer) }'),
    (GO, GO_CALL + 'func remote(){ k.OpenRoster(self, peer) }'),
])
def test_new_site(tree, path, code):
    root, base = tree
    (root / path).write_text(code)
    output = check(root, base, 1)
    if 'config()' in code:
        assert '<dynamic>' in output

@pytest.mark.parametrize('op', ['org-roster-evidence', 'org-roster-seal', 'org-roster-open'])
def test_local_roster_actions_do_not_permit_remote_dispatch(tree, op):
    root, base = tree
    (root / PY).write_text(CALL + f'def local(rpc):\n    rpc.request("{op}", {{}})\n')
    check(root, base)
    (root / GO).write_text(GO_CALL + f'func remote() {{ switch r.Op {{ case "{op}": run() }} }}')
    assert op in check(root, base, 1)


def test_signing_key_set_is_a_local_action(tree):
    root, base = tree
    (root / PY).write_text(CALL + 'def hand_over(rpc):\n    rpc.request("signing-key-set", {})\n')
    check(root, base)

@pytest.mark.parametrize('op', ['signing-key-get', 'signing-keys-set', 'signing-key-set-v2'])
def test_a_similar_new_action_is_still_refused(tree, op):
    root, base = tree
    (root / PY).write_text(CALL + f'def hand_over(rpc):\n    rpc.request("{op}", {{}})\n')
    assert op in check(root, base, 1)

ROSTER_OPS = ['signed-roster-put', 'signed-roster-get', 'roster-exchange', 'roster-proof', 'roster-pull', 'roster-push']
ADDRESS_OPS = ['address-notice', 'address-proof']

def use_op(root, op):
    (root / PY).write_text(CALL + f'def hand_over(rpc):\n    rpc.request("{op}", {{}})\n')
    (root / GO).write_text(GO_CALL + f'func serve() {{ switch r.Op {{ case "{op}": run() }} }}\n'
                           f'func ask() {{ send(Request{{Op: "{op}"}}); if r.Op != "{op}" {{ refuse() }} }}')

@pytest.mark.parametrize('op', ROSTER_OPS + ADDRESS_OPS)
def test_an_exact_network_action_is_registered(tree, op):
    root, base = tree
    use_op(root, op)
    check(root, base)

@pytest.mark.parametrize('op', [f'{op}-v2' for op in ROSTER_OPS + ADDRESS_OPS] + ['address-', 'address-challenge', 'address-saved', 'address', 'signed-roster', 'roster-', 'roster-page', 'roster-send', 'signed-roster-delete'])
def test_a_similar_action_is_still_refused(tree, op):
    root, base = tree
    use_op(root, op)
    assert f' {op} request ' in check(root, base, 1)

ROSTER_DIAL = 'package p\nfunc (h rosterHost) Dial(ctx C) { return h.dial(ctx, Authority{a, b}) }\n'
OPEN_DIAL = 'package p\nfunc (m *Manager) openAddresses(dial D) { if m.addresses != nil && dial != nil { m.x = func() C { return dial(ctx, a) } } }\n'
TRY_DIAL = 'package p\nfunc (b *Book) Try(dial D) { for { dial(attempt, address) } }\n'

@pytest.mark.parametrize('name,code,allowed', [
    ('validation', ROSTER_DIAL, True),
    ('runtime', ROSTER_DIAL, False),
    ('addressbook/notice', ROSTER_DIAL, False),
    ('validation', ROSTER_DIAL.replace(' Dial(', ' Other('), False),
    ('validation', ROSTER_DIAL.replace('Authority{a, b}', 'pin'), False),
    ('validation', ROSTER_DIAL.replace('return h.dial(ctx, Authority{a, b})', 'for { h.dial(ctx, Authority{a, b}) }'), False),
    ('validation', ROSTER_DIAL.replace('return', 'h.dial(ctx, Authority{a, b}); return'), False),
    ('runtime', OPEN_DIAL, True),
    ('validation', OPEN_DIAL, False),
    ('runtime', OPEN_DIAL.replace(' && dial != nil', ''), False),
    ('runtime', OPEN_DIAL.replace('openAddresses', 'other'), False),
    ('runtime', OPEN_DIAL.replace('dial(ctx, a)', 'dial(ctx, b)'), False),
    ('runtime', OPEN_DIAL.replace('return dial(ctx, a)', 'dial(ctx, a); return dial(ctx, a)'), False),
    ('addressbook/book', TRY_DIAL, True),
    ('addressbook/notice', TRY_DIAL, False),
    ('addressbook/book', TRY_DIAL.replace('Try', 'other'), False),
    ('addressbook/book', TRY_DIAL.replace('attempt, address', 'ctx, recorded'), False),
    ('addressbook/book', TRY_DIAL.replace('for { dial(attempt, address) }', 'dial(attempt, address)'), False),
    ('addressbook/book', TRY_DIAL.replace('for {', 'for { dial(attempt, address);'), False),
])
def test_only_the_registered_places_dial(tree, name, code, allowed):
    root, _ = tree
    file = root / f'sidecar/mobe-tailcat/internal/membership/{name}.go'
    file.parent.mkdir(exist_ok=True)
    file.write_text('package p\n')
    base = snapshot(root)
    file.write_text(code)
    output = check(root, base, 0 if allowed else 1)
    assert allowed or ' <dial> request ' in output

def test_prune(tree):
    root, _ = tree
    file = root / WIRE
    header = 'def _reply_to_admission_read(self):\n'
    roster = 'description = self._dm_roster_source(query)\n'
    before = header + '    if roster: ' + roster + '    else: description = self._admission_source(params)\n'
    file.write_text(before)
    base = snapshot(root)
    after = header + '    ' + roster
    file.write_text(after)
    check(root, base)
    reduced = snapshot(root)
    file.write_text(after.replace('_reply_to_admission_read', 'renamed'))
    check(root, base, 1)
    file.write_text(after + '    port.fetch_dm_roster(target)\n')
    assert any(s.startswith('added ') and ' dm-roster ' in s for s in check(root, base, 1).splitlines())
    file.write_text(before)
    check(root, reduced, 1)

@pytest.mark.parametrize('path', ['src', 'src/mobe', 'sidecar', 'sidecar/mobe-tailcat'])
def test_links(tree, path):
    root, base = tree
    folder = root / path
    folder.symlink_to(folder.rename(root / 'real'), target_is_directory=True)
    check(root, base, 2)

def test_fail_closed(tree):
    root, base = tree
    for ref in (base[:10], '0' * 40, 'z' * 40):
        check(root, ref, 2)
    (root / GO).write_text('invalid !!!')
    check(root, base, 2)
    broken = snapshot(root)
    (root / GO).write_text(GO_CALL)
    check(root, broken, 2)
    (root / PY).write_text('invalid !!!')
    check(root, base, 2)
    (root / PY).unlink()
    check(root, base, 2)
