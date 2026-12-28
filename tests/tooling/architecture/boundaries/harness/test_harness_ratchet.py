"""A11: synthetic source only. The temporary Git commit, not HEAD or a waiver file, sets the ceiling."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[5] / 'scripts/ci/check_module_boundaries.py'
SPEC = importlib.util.spec_from_file_location('harness_boundary_gate', SCRIPT)
assert SPEC and SPEC.loader
GATE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GATE
SPEC.loader.exec_module(GATE)

CORE = 'src/mobe/core/'
APP = CORE + 'app/example.py'
ADAPTER = CORE + 'edge/adapters/harness/claude/example.py'
MAGPIE = CORE + 'edge/adapters/provider/magpie/example.py'
CARRIER = CORE + 'runtime/harness/carrier/old.py'
DIRECTORY = 'KEY = "CLAUDE_CONFIG_DIR"\nROOT = "old"\ndef project():\n    env[KEY] = ROOT\n'
PROCESS = 'import subprocess as sp\nCMD = ["codex", "start"]\ndef launch():\n    sp.Popen(CMD)\n'
WRITE = 'import subprocess as sp\nsp.run(["magpie", "settings", "set", "proxy", "PRIVATE_MARKER"])\n'


class Checkout:
    def __init__(self, root):
        self.root = root
        self.git('init', '-q')
        for name, body in GATE.mrules.SCAFFOLD.items():
            self.write(name, body)
        self.write(GATE.mrules.LEDGER_RELATIVE_PATH, GATE.mrules.render_ledger([]))
        self.write(APP, DIRECTORY)
        self.write(ADAPTER, PROCESS)
        self.base = self.snapshot()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True).strip()

    def snapshot(self):
        self.git('add', '.')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding='utf-8')

    def findings(self):
        report = GATE.scan(self.root, self.base)
        rows = [row for row in report['violations'] if row['kind'] == 'A11']
        if rows:
            assert report['status'] == 'FAIL'
        return rows


@pytest.fixture
def checkout(tmp_path):
    return Checkout(tmp_path)


@pytest.mark.parametrize('path,source', [
    (APP, WRITE),
    (APP, 'from subprocess import run as invoke\nargs = ("config", "reset", "proxy")\ninvoke(["magpie", *args])'),
    (APP, 'import os\nos.system("magpie settings set proxy PRIVATE_MARKER")'),
    (APP, 'from mobe.core.edge.adapters.provider.magpie.service import command as cmd\ncmd("settings", "set", "other", value)'),
    (MAGPIE, 'command("config", "reset")'),
    (MAGPIE, 'op = session.request\nop("settings", {"proxy": address})'),
    (MAGPIE, 'management.request("provider/save", body={"proxy": value})'),
    (APP, 'route = "/v1/magpie/admin/" + "settings"\nclient.request("PATCH", route, data=body)'),
    (APP, 'gateway.request("/v1/magpie/admin/proxy", payload={})'),
    (APP, 'requests.post(f"{url}/v1/magpie/admin/config", json=values)'),
    (APP, 'file = Path.home() / ".config" / "magpie" / "settings.json"\nfile.write_text(text)'),
    (APP, 'from pathlib import Path as P\nP(".magpie/config.toml").unlink()'),
    (APP, 'write_private_file_atomic(root / "magpie" / "settings.json", data)'),
    (APP, 'open(".config/magpie/settings.json", mode="w")'),
    (MAGPIE, '_send_change(session, "provider/save", {"proxyUrl": address})'),
    (APP, 'subprocess.run(["hc", "run", "magpie", "settings", "set", "proxy", address])'),
    (APP, 'import os\nos.replace(tmp, root / "magpie/config.json")'),
    (APP, 'from mobe.core.edge.adapters.provider.magpie.admin import ManagementSession as M\n'
          'admin = M()\nadmin.request("settings", body={})'),
])
def test_magpie_persistent_writes_are_forbidden(checkout, path, source):
    checkout.write(path, source)
    assert any(row['detail'].startswith('A11-M') for row in checkout.findings())


@pytest.mark.parametrize('in_base', [False, True])
@pytest.mark.parametrize('source', [
    'import os\nos.unlink(".config/magpie/settings.json")',
    'from os import unlink as discard\ndiscard(root / ".magpie" / "config.toml")',
])
def test_magpie_positional_unlink_has_zero_ceiling(checkout, source, in_base):
    checkout.write(APP, source)
    if in_base:
        checkout.base = checkout.snapshot()
    rows = checkout.findings()
    assert [(row['path'], row['line'], row['detail'].split(':')[0]) for row in rows] == [(APP, 2, 'A11-M')]


def test_magpie_has_no_grandfathered_writes_and_never_echoes_values(checkout, capsys, monkeypatch):
    checkout.write(MAGPIE, WRITE)
    checkout.base = checkout.snapshot()
    rows = checkout.findings()
    assert any(row['path'] == MAGPIE and row['line'] == 2 for row in rows)
    assert 'PRIVATE_MARKER' not in json.dumps(rows)
    checkout.write(APP, 'api.post("/v1/magpie/admin/settings", json={"proxy": "PRIVATE_MARKER"})')
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), '--root', str(checkout.root), '--base-ref', checkout.base])
    assert GATE.main() == 1
    out, err = capsys.readouterr()
    assert 'A11-M' in err and 'PRIVATE_MARKER' not in out + err


@pytest.mark.parametrize('source', [
    'env["PI_CODING_AGENT_DIR"] = native',
    'os.environ.update(CODEX_HOME=str(home))',
    'env.setdefault("CLAUDE_CONFIG_DIR", str(root))',
    'env = {**base, "PI_CODING_AGENT_DIR": native}',
    'names = {"pi": "PI_CODING_AGENT_DIR"}\nkey = names.get(program)\nenv[key] = str(root)',
    'from os import putenv as put\nput("CODEX_HOME", home)',
    'hc.terminal_run(argv, cwd=cell.cwd, env={"CLAUDE_CONFIG_DIR": root})',
    'hc.terminal_run(["pi", "--agent-dir", private], cwd=cell.cwd)',
    'env["ANTHROPIC_AUTH_TOKEN"] = value',
    'env = {key: source[key] for key in ("HOME", "PI_CODING_AGENT_DIR")}',
    'from mobe.core.edge.adapters.harness.claude.interface import gateway_environment as project\nproject(spec, launch, base)',
    'secure_private_directory(home / ".claude" / "projects", create=True)',
    'base = home / "model-launch" / model\nbase.mkdir()',
    'path = root / ".claude.json"\nwrite_private_file_atomic(path, body)',
    'LINK = "projects"\nlink = home / ".claude" / LINK\nlink.symlink_to(old)',
    'from os import symlink as link\nlink(source, root / "claude/projects")',
    'from mobe.kernel import link_directory as link\nlink(store, native_root / "sessions")',
    'manysys.link_directory(session_root, path)',
    '_ensure_session_link(native_root / "projects", store)',
    'from mobe.core.runtime.ports.interface import binding_directory as private\nprivate(spec, home)',
    'answer_first_run(environment, cwd)',
    'shutil.copytree(old, home / ".claude" / "projects")',
    'root = Path(os.environ["CODEX_HOME"])\n(root / "config.toml").write_text(data)',
    'home = Path(env.get("CLAUDE_CONFIG_DIR"))\n(home / "projects").mkdir()',
    'from mobe.core.runtime.ports.interface import write_settings as save\nsave(path, name, settings)',
])
def test_native_directory_and_environment_controls(checkout, source):
    checkout.write(APP, source)
    assert any(row['detail'].startswith('A11-D') for row in checkout.findings())


@pytest.mark.parametrize('path,source', [
    (APP, 'import subprocess as sp\nstart = sp.Popen\nstart(["claude"], cwd=cell.cwd)'),
    (APP, 'from subprocess import run as start\nstart(["/bin/codex", "resume"])'),
    (APP, 'import os\nos.system("pi --model example")'),
    (APP, 'import subprocess\nsubprocess.run(["magpie", "claude", "run"])'),
    (ADAPTER, 'from os import execvpe as replace\nreplace(program, argv, env)'),
    (ADAPTER, 'import subprocess\nsubprocess.Popen(argv, cwd=spec.cwd)'),
    (ADAPTER, 'import asyncio as io\nio.create_subprocess_exec(*spec.command)'),
    (ADAPTER, 'loop.subprocess_exec(factory, *command)'),
    (ADAPTER, 'self._process_group.spawn(command, **options)'),
    (ADAPTER, 'import pty\npty.spawn(argv)'),
    (ADAPTER, 'os.killpg(pid, signal)'),
    (ADAPTER, 'process_birth_identity(process.pid)'),
    (ADAPTER, 'process.terminate()'),
    (CORE + 'app/terminals/launcher.py', 'import os\nos.execvp(command, argv)'),
    (APP, 'from mobe.core.runtime.harness.carrier import InteractiveCarrierRuntime as New'),
    (CORE + 'runtime/harness/extra.py', 'from .carrier import contract as legacy'),
    (APP, 'from importlib import import_module as load\nload("mobe.core.runtime.harness.terminal.carrier")'),
    (APP, 'MemberCarrierReports(binding, epoch, ledger)'),
    (APP, 'launch_pair(supervisor, key, generation, run, connect)'),
    (CARRIER, 'class AnotherState: pass'),
    (CARRIER, 'def recover(): pass'),
    (CARRIER, 'state.transition(command)'),
    (APP, 'import importlib as lib\nlib.import_module(".carrier", package="mobe.core.runtime.harness")'),
    (APP, '__import__("mobe.core.runtime.harness", fromlist=["carrier"])'),
    (APP, 'import subprocess\nsubprocess.run(["sh", "-c", "codex resume"])'),
    (CORE + 'app/example.pyi', 'from mobe.core.runtime.harness.carrier import contract'),
])
def test_non_hc_process_and_carrier_controls(checkout, path, source):
    checkout.write(path, source)
    assert any(row['detail'].startswith('A11-P') for row in checkout.findings())


def test_cell_and_hc_controls_do_not_pay_for_other_operations(checkout):
    controls = '''
import os
import subprocess as sp
from pathlib import Path
KEYS = {"CLAUDE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "CODEX_HOME"}
"""magpie settings set proxy PRIVATE_MARKER"""
workspace = Path("projects")
workspace.mkdir()
cell.cwd = workspace
cell.reset(cwd=workspace)
client.terminal_run([program, "--model", model], cwd=cell.cwd, env={"LANG": lang})
client.terminal_get(terminal_id)
client.terminal_send(terminal_id, notice)
client.terminal_kill(terminal_id)
client.terminal_rm(terminal_id)
sp.run(["hc", "run", "--cwd", str(cell.cwd), "magpie", "claude", "run", "--model", model])
sp.run(["git", "status"], cwd=workspace)
sp.run(["codex", "--version"])
sp.Popen(["magpie", "serve"], env={**env, "HTTPS_PROXY": proxy, "NO_PROXY": bypass})
sp.run(["magpie", "settings", "get", "proxy"])
client.get("/v1/magpie/admin/settings")
client.request("GET", "/v1/magpie/admin/settings")
client.request("/v1/chat/completions", payload=body)
provider.request("keys/import", {"key": value})
provider.request("provider/save", {"models": names})
settings = env.get("PI_CODING_AGENT_DIR")
Path(".config/magpie/settings.json").read_text()
write_private_file_atomic(home / "daemon-proxy.json", body)
os.unlink(home / "daemon-proxy.json")
worker = actors.spawn(spec)
client.terminal_run([program, "--model", other], cwd=cell.cwd or resolve_workspace_path(name))
cell.set_desired_state("stopped")
inbox.notify_unread(member)
settings = Path(os.environ["CODEX_HOME"]) / "config.toml"
settings.read_text()
sp.run(["echo", "magpie", "settings", "set", "proxy"])
sp.run(["magpie", "config", "list"])
session.request("settings", None)
client.request("GET", "/v1/magpie/admin/settings", data=options)
client.post("/v1/chat/completions", json={"proxy": option})
download(url, proxy=local_proxy)
'''
    for path in (MAGPIE, APP, ADAPTER):
        checkout.write(path, controls)
    assert checkout.findings() == []
    checkout.write(MAGPIE, controls + WRITE)
    assert {row['detail'].split(':')[0] for row in checkout.findings()} == {'A11-M'}


@pytest.mark.parametrize('path,original,changed', [
    (APP, DIRECTORY, DIRECTORY.replace('old', 'new')),
    (APP, DIRECTORY, DIRECTORY.replace('project()', 'other()')),
    (APP, DIRECTORY, DIRECTORY + '    env[KEY] = ROOT\n'),
    (ADAPTER, PROCESS, PROCESS.replace('start', 'resume')),
    (ADAPTER, PROCESS, PROCESS + '    sp.Popen(CMD)\n'),
])
def test_same_path_is_not_a_fungible_budget(checkout, path, original, changed):
    checkout.write(path, '\n' + original)
    assert checkout.findings() == []
    checkout.write(path, changed)
    assert checkout.findings()


def test_existing_environment_cannot_be_reused_for_another_launch(checkout):
    original = 'private = {"PI_CODING_AGENT_DIR": root}\n'
    checkout.write(APP, original)
    checkout.base = checkout.snapshot()
    checkout.write(APP, original + 'client.terminal_run(argv, cwd=cell.cwd, env=private)')
    assert any(row['detail'].startswith('A11-D') for row in checkout.findings())


def test_hc_service_config_version_probes_and_unrelated_processes(checkout):
    checkout.write(CORE + 'app/terminals/supervisor/environment.py',
                   'write_private_file_atomic(home / "herdr-core" / "config.toml", settings)')
    checkout.write(ADAPTER, 'import subprocess\nsubprocess.Popen((*command, "--version"))')
    checkout.write(APP, 'import subprocess\nsubprocess.run(argv)\nprocess.terminate()\ncommand("settings", "set")')
    assert checkout.findings() == []


@pytest.mark.parametrize('signature', [
    'member, argv=("codex", "start"), cwd="projects"',
    'member, argv=("codex", "start"), /, *, cwd="projects"',
    '*, member, argv=("codex", "start"), cwd="projects"',
])
def test_default_argv_counts_but_default_business_cwd_does_not(checkout, signature):
    original = f'import subprocess as sp\ndef launch({signature}):\n    sp.Popen(argv, cwd=cwd)\n'
    checkout.write(ADAPTER, original)
    checkout.base = checkout.snapshot()
    checkout.write(ADAPTER, original.replace('projects', 'workspace'))
    assert checkout.findings() == []
    checkout.write(ADAPTER, original.replace('codex', 'claude'))
    rows = checkout.findings()
    assert [(row['path'], row['line'], row['detail'].split(':')[0]) for row in rows] == [(ADAPTER, 3, 'A11-P')]


def test_only_changing_business_cwd_does_not_expand_process_debt(checkout):
    original = PROCESS.replace('Popen(CMD)', 'Popen(CMD, cwd=old)')
    checkout.write(ADAPTER, original)
    checkout.base = checkout.snapshot()
    checkout.write(ADAPTER, original.replace('cwd=old', 'cwd=cell.cwd'))
    assert checkout.findings() == []
    checkout.write(ADAPTER, original.replace('cwd=old', 'cwd=cell.cwd, env={"CODEX_HOME": root}'))
    assert any(row['detail'].startswith('A11-D') for row in checkout.findings())


def test_carrier_transition_in_existing_method_is_counted(checkout):
    original = 'def handle():\n    state.transition("first")\n'
    checkout.write(CARRIER, original)
    checkout.base = checkout.snapshot()
    checkout.write(CARRIER, original + '    state.transition("second")\n')
    assert any(row['detail'].startswith('A11-P') for row in checkout.findings())


def test_move_and_restore_against_next_event_not_head(checkout):
    checkout.write(APP, '')
    checkout.write(ADAPTER, '')
    assert checkout.findings() == []
    cleared = checkout.snapshot()
    checkout.write(CORE + 'app/moved.py', DIRECTORY + PROCESS)
    assert {row['detail'].split(':')[0] for row in checkout.findings()} == {'A11-D', 'A11-P'}
    checkout.write(CORE + 'app/moved.py', '')
    checkout.write(APP, DIRECTORY)
    checkout.write(ADAPTER, PROCESS)
    checkout.snapshot()
    assert checkout.findings() == []
    checkout.base = cleared
    assert {row['detail'].split(':')[0] for row in checkout.findings()} == {'A11-D', 'A11-P'}


def test_unreadable_comparison_fails_closed(checkout):
    for ref in ('HEAD', '0' * 40, 'a' * 40):
        assert GATE.scan(checkout.root, ref)['status'] == 'FAIL'
    checkout.write(APP, 'PRIVATE_MARKER = (')
    checkout.base = checkout.snapshot()
    checkout.write(APP, DIRECTORY)
    rows = checkout.findings()
    assert rows and 'PRIVATE_MARKER' not in json.dumps(rows)
