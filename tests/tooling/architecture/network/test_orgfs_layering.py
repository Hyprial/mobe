"""Exercise the real Git comparison, including Go parsing, without a running sidecar."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[4]
CHECK = ROOT / "scripts/ci/check_orgfs_layering.py"
PY = "src/mobe/core/app/client.py"
SERVICE = "src/mobe/core/edge/services/tailnet/lifecycle/service.py"
WIRE = "src/mobe/core/edge/services/forwarding/membership/wire.py"
GO = "sidecar/mobe-tailcat/internal"
RUNTIME = f"{GO}/membership/runtime.go"
LOCAL = f"{GO}/membership/operations.go"
BROKER = f"{GO}/serve/serve.go"
ENGINE = f"{GO}/engine/clients.go"
CALL = "def read(port):\n    return port.fetch_dm_roster(target)\n"


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def snapshot(root):
    git(root, "add", "-A")
    return git(root, "-c", "user.email=test@example.invalid", "-c", "user.name=fixture",
               "commit-tree", git(root, "write-tree"), "-m", "fixture")


@pytest.fixture
def tree(tmp_path):
    git(tmp_path, "init", "-q")
    for path in (PY, WIRE, SERVICE, LOCAL, RUNTIME, BROKER, ENGINE):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("package p\n" if path.endswith(".go") else "pass\n")
    (tmp_path / LOCAL).write_text('package p\nconst renamed = "dm-" + "roster"\n')
    (tmp_path / PY).write_text(CALL)
    return tmp_path, snapshot(tmp_path)


def check(root, base, expected):
    result = subprocess.run([sys.executable, str(CHECK), "--root", str(root), "--base-ref", base, "--list"],
                            text=True, capture_output=True)
    output = result.stdout + result.stderr
    assert result.returncode == expected, output
    assert ("PASS", "added", "scan failed")[expected] in output, output
    return output


def test_current_sources():
    output = check(ROOT, git(ROOT, "rev-parse", "HEAD"), 0)
    assert "dm-roster" in output and "fetch_dm_roster" in output
    assert "ServeControl" in output and "dm-roster-read" in output
    assert '"status"' not in output and '"map-peer"' not in output


def test_network_actions_and_line_drift(tree):
    root, base = tree
    (root / PY).write_text("\n\n" + CALL + '''
def network(port):
    send = port.membership_request
    for_status = "membership-status"
    send(for_status, {})
    port.request("status", {})
    port._rpc.request("map-peer", {})
    port._rpc.request("dm-seal", {})
    port._rpc.request("roster-fetch", {})
    port._rpc.request("invite-confirm-v1", {})
''')
    (root / RUNTIME).write_text('''package p
func network() {
    switch r.Op { case "status", "map-peer": port(Request{Op: r.Op}) }
    m.exchange(ctx, pin, Request{Op: "roster-fetch"}, self)
}
''')
    check(root, base, 0)


@pytest.mark.parametrize("body", [
    "port.fetch_dm_roster(other)",
    "port.fetch_admission_description(target, space)",
    "alias = port.fetch_dm_roster; alias(target)",
    "f = getattr(port, 'fetch_' + 'dm_roster'); f(target)",
    "from app import read_dm_roster as load; load(app, net, space)",
    "calls = {'x': port.fetch_dm_roster}; calls[key](target)",
    "op = 'dm-' + 'roster'; send = port.membership_request; send(op, {})",
    "port._rpc.request(op='org-admission-fetch', params={})",
    "port.membership_request(dynamic(), {})",
    "port._rpc.request('new-business-op', {})",
    "port._dm_roster_source(*args)",
    "port._send({'op': 'org-directory-query'})",
    "send = port._rpc.request; send('org-directory-query', params)",
    "self.fetch = port.fetch_dm_roster; self.fetch(target)",
    "alias = port; alias.request('dm-roster', {})",
    "fn = port.fetch_dm_roster; executor.submit(fn, target)",
    "handlers = {'go': port.fetch_dm_roster}; handlers.get(key)(target)",
    "port._rpc.request('dm-' + 'roster', {})",
    "port._send({'op': 'org-admission-description'})",
])
def test_python_bypass(tree, body):
    root, base = tree
    (root / PY).write_text(CALL + f"def other(port):\n    {body}\n")
    assert "other" in check(root, base, 1)


def test_deleted_allowance_cannot_return(tree):
    root, base = tree
    (root / PY).write_text("pass\n")
    check(root, base, 0)
    reduced = snapshot(root)
    (root / PY).write_text(CALL)
    assert "dm-roster" in check(root, reduced, 1)


@pytest.mark.parametrize("replacement", [CALL.replace("read(", "moved("), CALL.replace("target", "other"),
                                        CALL.replace("return", "if ok: return"),
                                        CALL.replace("return", "port.fetch_dm_roster(target)\n    return")])
def test_site_not_total(tree, replacement):
    root, base = tree
    (root / PY).write_text(replacement)
    check(root, base, 1)


@pytest.mark.parametrize("body", [
    'switch r.Op { case renamed: route() }',
    'key := renamed; if r.Op == key { route() }',
    'table := map[string]func(){renamed: route}; table[r.Op]()',
    'switch r.Op { case "new-business-op": route() }',
    'issue := m.exchange; issue(ctx, pin, r, self)',
    'fn := client.DialTCPPort; fn(ctx, port)',
    'm.exchange(ctx, pin, Request{Op: renamed}, self)',
    'cb := "dm-roster-read"; w.Write(Event{Event: cb})',
    'if header.Op == "org-admission-description" { reply() }',
    'call := m.publishDMRoster; call(ctx, r, peer)',
    'action := r.Op; switch action { case "business-next": route() }',
    'dispatch := map[string]func(){"business-next": run}; dispatch[r.Op]()',
    'm.exchange(ctx, pin, op, self)',
    'w.Write(Event{Event: "org-directory-read"})',
    'calls := map[int]func(){1: m.exchange}; calls[k](ctx,pin,r,self)',
])
def test_go_bypass(tree, body):
    root, base = tree
    (root / RUNTIME).write_text(f"package p\nfunc moved() {{ {body} }}\n")
    assert "moved" in check(root, base, 1)


def test_go_one_for_one_relocation(tree):
    root, _ = tree
    code = 'package p\nfunc old() { if r.Op == renamed { run() } }\n'
    (root / RUNTIME).write_text(code)
    base = snapshot(root)
    (root / RUNTIME).write_text(code.replace("old", "newSite"))
    assert "dm-roster" in check(root, base, 1)


@pytest.mark.parametrize("path", [PY, RUNTIME, WIRE, BROKER])
@pytest.mark.parametrize("bad_base", [True, False])
def test_incomplete_scan(tree, path, bad_base):
    root, base = tree
    file = root / path
    before = file.read_text()
    if path in (PY, RUNTIME):
        file.write_text("invalid !!!")
    else:
        file.unlink()
    if bad_base:
        base = snapshot(root)
        file.write_text(before)
    check(root, base, 2)


def test_pruning_shared_dispatch(tree):
    root, _ = tree
    before = '''OPS = frozenset({"dm-roster", "org-admission-fetch"})
def reply(roster):
    return {"op": "dm-roster-description" if roster else "org-admission-description"}
'''
    (root / WIRE).write_text(before)
    base = snapshot(root)
    (root / WIRE).write_text(before.replace(', "org-admission-fetch"', '').replace(
        ' if roster else "org-admission-description"', ''))
    check(root, base, 0)
    reduced = snapshot(root)
    (root / WIRE).write_text(before)
    assert 'org-admission' in check(root, reduced, 1)


@pytest.mark.parametrize('path,code', [
    (PY, 'def fn():\n    first = port.fetch_dm_roster(target)\n'),
    (RUNTIME, 'package p\nfunc fn() { if first { m.exchange(ctx,pin,r,self) } }\n'),
    (RUNTIME, 'package p\nfunc fn() { if first { switch r.Op { case renamed: run() } } }\n'),
])
def test_move_inside_function(tree, path, code):
    root, _ = tree
    (root / path).write_text(code)
    base = snapshot(root)
    (root / path).write_text(code.replace('first', 'second'))
    check(root, base, 1)


@pytest.mark.parametrize('body', [
    'partial(port.fetch_dm_roster, target)()',
    'port._rpc.request("status" if ok else dynamic(), {})',
    'request = _MembershipSidecar(uid, "dm-roster", data, wait, limit)',
    'match event:\n        case "dm-roster-read": handle()',
])
def test_python_indirect(tree, body):
    root, base = tree
    (root / PY).write_text(CALL + f'def indirect():\n    {body}\n')
    check(root, base, 1)


def test_prune_shared_callback_without_moving_roster(tree):
    root, _ = tree
    (root / WIRE).write_text('''def reply(self, roster):
    if roster:
        description = self._dm_roster_source(query)
    else:
        description = self._admission_source(params)
''')
    (root / BROKER).write_text('''package p
func reply() {
    event := "org-admission-read"
    if roster { event = "dm-roster-read" }
    w.Write(Event{Event: event})
}
''')
    base = snapshot(root)
    (root / WIRE).write_text('def reply(self, roster):\n    description = self._dm_roster_source(query)\n')
    (root / BROKER).write_text('package p\nfunc reply() { w.Write(Event{Event: "dm-roster-read"}) }\n')
    check(root, base, 0)


def test_bad_go_manifest(tree, monkeypatch):
    root, base = tree
    fake = root / 'go'
    fake.write_text("#!/bin/sh\nprintf '{}\\n'\n")
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', str(root) + os.pathsep + os.environ['PATH'])
    assert 'manifest' in check(root, base, 2)


def test_only_full_commit_sha(tree):
    root, base = tree
    for ref in (base[:10], "0" * 40, "z" * 40, git(root, "write-tree")):
        check(root, ref, 2)
