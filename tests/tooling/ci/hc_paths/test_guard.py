"""Exercise the installed guard against offline mirrors using only the standard library."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
GUARD = ROOT / 'scripts/ci/check_hc_old_paths.py'
GUARD_API = runpy.run_path(str(GUARD))
PINNED = GUARD_API['TRANSITIONS']
FACTORY_PINNED = GUARD_API['FACTORY_TRANSITIONS']
CORE = 'src/mobe/core/'
API = CORE + 'edge/api/'
PI = CORE + 'edge/adapters/harness/pi/resources/'
CLI = 'src/mobe/cli/'
REGISTRATION = CLI + 'runtime/registration.py'
AGENT_MODEL = CLI + 'commands/agent/model/__init__.py'
ORG_COMMANDS = CLI + 'commands/org/commands.py'
OPENAPI = 'contract/daemon-request/openapi.json'
DECLARATIONS = 'src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json'
MOCK = 'gui/src/dev/contract-mock/contract.generated.json'
TRANSPORT = CORE + 'app/application/wiring/transport.py'
STORE = CORE + 'runtime/agent/desired_state/store.py'
MEMBER = API + 'request_catalog/agent/connector/member.py'
ROUTER = API + 'ipc/router.py'
REGISTRY = API + 'request_catalog/registry.py'
LAUNCHER = CORE + 'runtime/harness/runtime/launcher.py'
STORE_IO = CORE + 'runtime/agent/desired_state/store_io.py'
GUI = 'gui/src/client/transport-fixture.ts'
PARTICIPANTS = 'contract/e2e/product/participants.py'
SERVICE = API + 'request_catalog/service/__init__.py'
LIFECYCLE = API + 'request_catalog/agent/lifecycle.py'
START = API + 'request_catalog/agent/start.py'
DECLARED_FACTORY = API + 'request_catalog/daemon/declared.py'
PYTHON_FIXTURE = 'src/mobe/history.py'


def put(root: Path, path: str, content: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding='utf-8')


def closed(properties: dict) -> dict:
    return {'type': 'object', 'properties': properties, 'additionalProperties': False}


def mirror(root: Path) -> None:
    files = {
        REGISTRATION: '''import argparse
from mobe.cli.commands.agent.admin import agent_app
from mobe.cli.commands.agent.tui import tui_app
alias = agent_app
def build_app(runtime):
    runtime.add_family(tui_app, name='tui', parent=alias)
    runtime.add_family(agent_app, name='agent')
parser = argparse.ArgumentParser()
agent_parser = parser.add_subparsers().add_parser('agent').add_subparsers()
tui_parser = agent_parser.add_parser('tui').add_subparsers()
tui_parser.add_parser('attach')
@tui_app.command('attach')
def attach():
    pass
''',
        ROUTER: '''class _IpcDispatchMixin:
    def handle(self, method, params):
        if method in METHOD_REGISTRY:
            return METHOD_REGISTRY.invoke(self, method, params)
        if method == "agent.attach":
            logger.info("agent.attach")
            raise ValueError("agent.attach")
        raise ValueError(f"unknown method: {method}")
''',
        REGISTRY: '''def _build_registry():
    base_bindings = (MethodSpec(name="agent.start"),)
    registry = MethodRegistry.from_bindings((*base_bindings, relay_binding))
    return registry
METHOD_REGISTRY = _build_registry()
''',
        PI + 'pi_mobe.ts': '''import { current } from "./ordinary.ts";
const qualifier = "read";
pi.registerTool({label: "Current", name: `harness_${qualifier}`});
pi.registerTool({name: "harness_other"});
// invoke("agent.member.turn.started") appeared in the old protocol.
invoke("message.pending.batch", {});
invoke("identity.whoami", {});
const options = {name: "harness_read"};
pi.registerTool(options);
const independent = "harness_route";
{
  let independent = "harness_read";
  independent = "harness_send";
  pi.registerTool({name: independent});
}
export const historical = ["agent.attach", "harness_route"];
''',
        CORE + 'edge/adapters/harness/pi/__init__.py': 'PI_TERMINAL_EXTENSION = Path("pi_mobe.ts")\n',
        PI + 'ordinary.ts': '''import {callDaemon as ipc} from "./pi_daemon_ipc.js";
import * as daemon from "./pi_daemon_ipc.ts";
const renderer = {invoke: (number: number) => number};
export const displayed = renderer.invoke(42);
export const current = "ordinary tool";
export const BACKOFF_CAP_MS = 2000;
ipc("identity.whoami", {});
daemon.callDaemon("identity.whoami", {});
''',
        PI + 'pi_daemon_ipc.ts': 'export function callDaemon() { return connectLocalIpc(daemonSocketPath()); }\n',
        GUI: 'export const rejected = ["agent.attach", "session.heartbeat"];\n',
        PYTHON_FIXTURE: '''from mobe.kernel import daemon_request, daemon_request_once as once
from mobe.core.edge.services.orgfs_web.webserver.ipc import daemon_request as orgfs_request
from mobe.core.edge.services.orgfs_web.webserver import daemon_request as orgfs_package
from mobe.kernel.impl.ipc import daemon_request as kernel_package, daemon_request_once as kernel_once
historical = {"agent.attach", "session.heartbeat"}
history = ["agent", "attach"]
class Audit:
    def invoke(self, events):
        return list(events)
Audit().invoke(history)
client.invoke("message.echo", "agent.attach")
daemon_request("agent.start", {"name": "worker"}, socket_path=endpoint)
once("message.echo", "agent.attach", socket_path=endpoint)
orgfs_request("agent.attach", "agent.start", {"name": "worker"})
orgfs_package("agent.attach", "agent.start", dict(name="worker"))
kernel_package("agent.start", dict(name="worker"), socket_path=endpoint)
kernel_once("message.echo", "agent.attach", socket_path=endpoint)
''',
        PI + 'pi_local_ipc.ts': 'export function connectLocalIpc() {}\n',
        'contract/e2e/current.py': '''from _daemon_runner import IsolatedDaemon

def start(cli: IsolatedDaemon):
    browser.launch(headless=True)
    cli.command('agent', 'start', 'agy', '--args', '--mode', 'fast')
    cli.command('message', 'history', '--mode', 'tail')
    cli.command('agent', 'start', 'pi', '--name', 'worker', '--detach')
    terminal.run(['agent-channel'])
    raise ValueError('The old --headless option is no longer supported.')
''',
        PARTICIPANTS: '''def start_worker(peer, name, *, create=True):
    started = peer.command('agent', 'start', 'pi', '--name', name, '--headless', '--cwd', str(work),
                           '--provider', PROVIDER, '--model', MODEL, '--approve', '--json', timeout=100)
''',
        'scripts/standalone.py': '"""Historical proof of agent.attach rejection."""\n',
        'sidecar/router.go': 'package main\nfunc route(op string) {\n switch op {\n case "connect": return\n }\n}\n',
        'gui/src/client/generated/index.ts': '''function start(params: AgentStartParams) {
  return transport.invoke < AgentStartResult > (
    'agent.start', params);
}
function configure(params: AgentModelConfigureParams) {
  return transport.invoke<AgentModelConfigureResult>('agent.model.configure', params);
}
''',
        'gui/src/client/generated/types.ts': '''export interface AgentStartParams {
  name: string;
}
export interface AgentModelConfigureParams {
  configuration: { harness: string; model: string };
}
''',
    }
    params = {
        'agent.start': closed({'name': {'type': 'string'}}),
        'agent.model.configure': closed({'configuration': closed({'harness': {}, 'model': {}})}),
    }
    rows = [{'name': name, 'paramsSchema': shape} for name, shape in params.items()]
    paths = {
        f'/daemon/request/{name}': {
            'post': {'operationId': name, 'requestBody': {'content': {'application/json': {'schema': shape}}}},
        }
        for name, shape in params.items()
    }
    files[OPENAPI] = json.dumps({'paths': paths, 'x-mobe-methods': rows}, indent=2)
    files[DECLARATIONS] = json.dumps({'methods': rows}, indent=2)
    files[MOCK] = json.dumps({'methods': {
        name: {'path': f'/daemon/request/{name}', 'paramsSchema': shape} for name, shape in params.items()
    }}, indent=2)
    live_sources = {TRANSPORT, LAUNCHER, STORE, STORE_IO, MEMBER, SERVICE, LIFECYCLE, START, AGENT_MODEL, ORG_COMMANDS}
    sources = live_sources | {path for path, _ in PINNED} | {row[0] for row in FACTORY_PINNED}
    for path in sources - files.keys():
        files[path] = (ROOT / path).read_text(encoding='utf-8')
    for path, content in files.items():
        put(root, path, content)


class TestGuard(unittest.TestCase):
    def run_guard(self, root: Path) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, '-I', '-S', '-B', str(GUARD), '--root', str(root)],
            capture_output=True, text=True, check=False, timeout=30,
        )
        self.assertEqual(result.stderr, '')
        return result

    def test_live_surface_and_exact_history_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            result = self.run_guard(root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertRegex(result.stdout, r'^hc-old-paths PASS \([1-9]\d* files checked, 0 findings\)\n$')

    def test_each_regression_has_one_diagnostic(self) -> None:
        cases = [
            (PYTHON_FIXTURE, 'orgfs_package("agent.attach", "agent.start", dict(name="worker"))',
             'orgfs_package(endpoint, "agent.attach", {})', 'retired RPC agent.attach'),
            (PYTHON_FIXTURE, 'kernel_package("agent.start", dict(name="worker"),',
             'kernel_package("agent.start", {"headless": True},', 'legacy agent.start parameter headless'),
            (PYTHON_FIXTURE, 'kernel_once("message.echo", "agent.attach",',
             'kernel_once("agent.attach", {},', 'retired RPC agent.attach'),
            (PYTHON_FIXTURE, 'daemon_request("agent.start", {"name": "worker"},',
             'daemon_request("agent.start", params=dict(headless=True),', 'legacy agent.start parameter headless'),
            (PYTHON_FIXTURE, 'daemon_request("agent.start", {"name": "worker"},',
             'daemon_request("agent.model.configure", params=dict(configuration=dict(mode="old")),',
             'legacy agent.model.configure parameter mode'),
            (PYTHON_FIXTURE, 'Audit().invoke(history)', 'terminal.run(["mobe", *history])', 'legacy agent attach argv'),
            (PYTHON_FIXTURE, 'Audit().invoke(history)', 'import subprocess as command\ncommand.run(["mobe", *history])',
             'legacy agent attach argv'),
            (PYTHON_FIXTURE, 'Audit().invoke(history)',
             'from typer.testing import CliRunner as Runner\nfrom mobe.cli.commands.common.root import app\n'
             'runner = Runner()\nrunner.invoke(app, args=history)',
             'legacy agent attach argv'),
            (PI + 'ordinary.ts', 'ipc("identity.whoami", {});', 'ipc("agent.attach", {});', 'retired RPC agent.attach'),
            (PI + 'ordinary.ts', 'daemon.callDaemon("identity.whoami", {});', 'daemon.callDaemon(chooseMethod(), {});',
             'unresolved Pi tool invocation'),
            (LAUNCHER, '        self._python_delivery_gate = python_delivery_gate',
             '        if worker_channel_factory is not None:\n            python_delivery_gate = gate_for_tests\n'
             '        self._python_delivery_gate = python_delivery_gate', 'original python_delivery_gate parameter'),
            (LAUNCHER, '        self._python_worker_uses_observer =',
             '        if worker_channel_factory is not None:\n            (_, python_worker_factory) = choice\n'
             '        self._python_worker_uses_observer =', 'original python_worker_factory parameter'),
            (REGISTRATION, "runtime.add_family(tui_app", "runtime.add_family(alternate_app",
             'missing effective agent tui registration'),
            (REGISTRATION, 'pass', 'pass\nagent_parser.add_parser("tui", aliases=["attach"])',
             'legacy CLI parser attach'),
            (LIFECYCLE, 'AGENT_START = "agent.start"', 'AGENT_START = "agent.attach"',
             'AGENT_START must resolve to agent.start'),
            (PI + 'pi_mobe.ts', 'independent = "harness_send"', 'independent = "harness_route"',
             'retired Pi tool harness_route'),
            (PI + 'pi_mobe.ts', 'invoke("identity.whoami", {});',
             'let method = "identity.whoami";\nmethod = "agent.attach";\ninvoke(method, {});', 'retired RPC agent.attach'),
            (PI + 'pi_mobe.ts', 'independent = "harness_send";', 'if (maybe) independent = "harness_send";',
             'unresolved Pi tool registration'),
            (PI + 'pi_mobe.ts', 'invoke("identity.whoami", {});',
             'const method = "identity.whoami";\nfunction caller(method: string): void { invoke(method, {}); }',
             'unresolved Pi tool invocation'),
            (PI + 'pi_mobe.ts', 'invoke("identity.whoami", {});',
             'let method = "identity.whoami";\nfunction request() { invoke(method, {}); }\nmethod = "agent.attach";\nrequest();',
             'unresolved Pi tool invocation'),
            (PI + 'pi_mobe.ts', 'const options = {name: "harness_read"};',
             'let name = "harness_route";\nconst options = {name};\nname = "harness_read";',
             'retired Pi tool harness_route'),
            (PI + 'pi_mobe.ts', 'pi.registerTool(options);', 'options.name = "harness_route";\npi.registerTool(options);',
             'retired Pi tool harness_route'),
            (PI + 'pi_mobe.ts', 'invoke("identity.whoami", {});',
             'const key = "MOBE_PI_" + "MEMBER_CONFIG";\nconst config = process.env[key];', 'retired Pi member config'),
            (PI + 'pi_daemon_ipc.ts', 'export function',
             'let key = "MOBE_CURRENT";\nkey = "MOBE_PI_MEMBER_CONFIG";\nprocess.env[key] = value;\nexport function',
             'retired Pi member config'),
            (PI + 'ordinary.ts', 'export const current', 'pi.registerTool({name: "harness_route"});\nexport const current',
             'retired Pi tool harness_route'),
            (PYTHON_FIXTURE, 'historical =', 'env = dict(os.environ, MOBE_PI_MEMBER_CONFIG=path)\nhistorical =',
             'retired Pi member config'),
            (PYTHON_FIXTURE, '"agent.start", {"name": "worker"}, socket_path',
             '"agent.start", params={"headless": True}, socket_path', 'legacy agent.start parameter headless'),
            (PYTHON_FIXTURE, 'once("message.echo", "agent.attach",', 'once("agent.attach", {},', 'retired RPC agent.attach'),
            (PYTHON_FIXTURE, '"agent.attach", "agent.start", {"name": "worker"}',
             '"agent.attach", "agent.start", {"headless": True}', 'legacy agent.start parameter headless'),
            (PYTHON_FIXTURE, '"agent.attach", "agent.start", {"name": "worker"}',
             'endpoint, "agent.detach", {}', 'retired RPC agent.detach'),
            (GUI, 'export const rejected',
             'const headless = true; transport.invoke("agent.start", {headless});\nexport const rejected',
             'legacy agent.start parameter headless'),
            (TRANSPORT, 'python_delivery_gate=python_worker_delivery_gate,',
             'python_delivery_gate=python_worker_delivery_gate, python_worker_factory=other_worker,',
             'missing the default Jev worker factory in production'),
            (TRANSPORT, 'from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate',
             'from unrelated import python_worker_delivery_gate', 'missing the production python_worker_delivery_gate import'),
            (TRANSPORT, '        return _StartupGraph(', '        harnesses = alternate_port\n        return _StartupGraph(',
             'missing the wired launcher in the harness port'),
            (TRANSPORT, '        return _StartupGraph(', '        harness_actor = alternate_actor\n        return _StartupGraph(',
             'missing the Jev delivery gate injection'),
            (LAUNCHER, '        self._connectors =', '        self._python_worker_factory = other\n        self._connectors =',
             'missing the default Jev process factory binding'),
            (LAUNCHER, '        self._connectors =', '        self._python_delivery_gate = other\n        self._connectors =',
             'missing the Jev delivery gate binding'),
            (MEMBER, 'not isinstance(port, _Verified)\n            or port.call.action != action',
             'port.call.action != action\n            or not isinstance(port, _Verified)', 'condition order and exact set'),
            (MEMBER, 'or params != _arguments(port.call)):', 'or params != _arguments(port.call) or True):',
             'condition order and exact set'),
            (MEMBER, '    if (trusted_message_origin',
             '    if True: raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "alternate")\n    if (trusted_message_origin',
             'missing the verified external connector refusal'),
            (REGISTRATION, 'pass', 'pass\nalias.add_typer(tui_app, name="at" + "tach")',
             'legacy agent CLI registration attach'),
            (REGISTRATION, 'pass', 'pass\nalias.command()(attach)', 'legacy agent CLI registration attach'),
            (REGISTRATION, 'pass', 'pass\nalias.command()(choose_handler())', 'unresolved agent CLI registration'),
            (REGISTRATION, 'pass', 'pass\nagent_parser.add_parser("start").add_argument("--" + "headless")',
             'legacy agent CLI option --headless'),
            (AGENT_MODEL, 'typer.Option(..., "--model"', 'typer.Option(..., "--mode"', 'legacy agent CLI option --mode'),
            (ROUTER, '        if method == "agent.attach":',
             '        if method == "agent." + "detach": return bypass()\n        if method == "agent.attach":',
             'retired RPC agent.detach'),
            (ROUTER, '        if method == "agent.attach":',
             '        if method == get_method(): return bypass()\n        if method == "agent.attach":',
             'unresolved direct IPC dispatch'),
            (REGISTRY, 'METHOD_REGISTRY =',
             'def dynamic(name): return MethodSpec(name=name)\nMETHOD_REGISTRY =', 'unresolved MethodSpec target'),
            (REGISTRY, 'METHOD_REGISTRY =',
             'dynamic = MethodSpec(name=get_method())\nMETHOD_REGISTRY =', 'unresolved MethodSpec target'),
            (REGISTRY, 'METHOD_REGISTRY =',
             'def build(name): return MethodSpec(name=name)\nbuild(name="agent." + "detach")\nMETHOD_REGISTRY =',
             'retired RPC agent.detach'),
            (DECLARATIONS, '"harness": {}', '"harness": {}, "mode": {"type": "string"}',
             'legacy agent.model.configure parameter mode'),
            (OPENAPI, '"additionalProperties": false', '"additionalProperties": true',
             'agent.start parameters must be closed'),
            (PI + 'pi_mobe.ts', '"message.pending.batch"', '"agent.member." + "turn.refresh"',
             'retired RPC agent.member.turn.refresh'),
            (PI + 'pi_mobe.ts', '"message.pending.batch"', '"agent.member." + chooseMethod()',
             'unresolved Pi tool invocation'),
            (PI + 'pi_mobe.ts', '"message.pending.batch"', 'chooseMethod()', 'unresolved Pi tool invocation'),
            (PI + 'pi_mobe.ts', 'invoke("message.pending.batch", {});',
             'const suffix = "turn.refresh";\ninvoke("agent.member." + suffix, {});', 'retired RPC agent.member.turn.refresh'),
            (PI + 'pi_mobe.ts', 'const qualifier = "read"', 'const qualifier = "route"', 'retired Pi tool harness_route'),
            (PI + 'pi_mobe.ts', 'pi.registerTool({name: "harness_other"});',
             'const routed = "harness_route";\npi.registerTool({label: "Late name", name: routed});',
             'retired Pi tool harness_route'),
            (PI + 'pi_mobe.ts', '`harness_${qualifier}`', '`${getPrefix()}_route`', 'unresolved Pi tool registration'),
            (PI + 'pi_mobe.ts', '`harness_${qualifier}`', 'chooseName()', 'unresolved Pi tool registration'),
            (PI + 'pi_mobe.ts', '`harness_${qualifier}`', 'retiredName', 'unresolved Pi tool registration'),
            (PI + 'pi_mobe.ts', '"message.pending.batch"', '`agent.member.${turn}`', 'unresolved Pi tool invocation'),
            (PI + 'ordinary.ts', 'export const current', 'export class InboxWatch {}\nexport const current',
             'retired Pi inbox-watch export'),
            (PI + 'pi_daemon_ipc.ts', 'export function', 'const config = process.env["MOBE_PI_MEMBER_CONFIG"];\nexport function',
             'retired Pi member config MOBE_PI_MEMBER_CONFIG'),
            ('src/mobe/history.py', 'historical', 'MOBE_PI_MEMBER_CONFIG = config\nhistorical',
             'retired Pi member config MOBE_PI_MEMBER_CONFIG'),
            ('src/mobe/history.py', 'historical', 'env["MOBE_PI_MEMBER_CONFIG"] = config\nhistorical',
             'retired Pi member config MOBE_PI_MEMBER_CONFIG'),
            ('src/mobe/history.py', 'historical', 'env = {"MOBE_PI_MEMBER_CONFIG": config}\nhistorical',
             'retired Pi member config MOBE_PI_MEMBER_CONFIG'),
            ('src/mobe/history.py', 'historical', 'from tests.fixtures.harnesses.fake_pi_rpc import main\nhistorical',
             'legacy harness fixture imported by production'),
            ('src/mobe/history.py', 'historical', 'client.request("agent.start", params={"headless": True})\nhistorical',
             'legacy agent.start parameter headless'),
            ('src/mobe/history.py', 'historical', 'client.request("agent.attach", params={})\nhistorical',
             'retired RPC agent.attach'),
            (GUI, 'export const rejected', 'transport.invoke<Result>("agent.start", {headless: true});\nexport const rejected',
             'legacy agent.start parameter headless'),
            (GUI, 'export const rejected', 'transport.invoke("agent.attach", {});\nexport const rejected',
             'retired RPC agent.attach'),
            ('scripts/standalone.py', '"""', 'exports = {"old": ("mobe.core.edge.adapters.harness.codex."'
             ' + "app_server", "Runner")}\n"""', 'legacy Codex import/export'),
            ('scripts/standalone.py', '"""', 'from mobe.core.edge.adapters.harness.pi import '
             'PI_HARNESS_ATTACH_EXTENSION as path\n"""', 'retired Pi attach export'),
            (PI + 'pi_harness_attach.ts', '', 'export default function old() {}\n', 'retired Pi resource'),
            (TRANSPORT, 'python_delivery_gate=python_worker_delivery_gate', 'python_delivery_gate=other_gate',
             'missing the Jev delivery gate injection'),
            (TRANSPORT, '            HarnessLauncher(', '            OtherConstructor(',
             'missing the Jev delivery gate injection'),
            (TRANSPORT, 'harnesses=harnesses,', 'harnesses=other,', 'missing the wired harness port'),
            (TRANSPORT, 'def _startup_compose_delivery_plane(self,', 'def _startup_compose_delivery_plane(self, unused,',
             'changed protected function or signature'),
            (LAUNCHER, 'return self._start_python_worker(spec, on_created)', 'return self._start_interactive(spec, on_created)',
             'missing the Jev-only worker selection'),
            (LAUNCHER, 'return self._start_python_worker(spec, on_created)', 'return self._start_python_worker(other, on_created)',
             'missing the Jev-only worker selection'),
            (LAUNCHER, 'return PythonHarnessProcess(', 'return AlternateWorker(', 'missing the Jev worker delivery gate'),
            (LAUNCHER, 'delivery_gate=self._python_delivery_gate', 'delivery_gate=other', 'missing the Jev worker delivery gate'),
            (LAUNCHER, '_factory or self._make_python_process', '_factory or self._other_process',
             'missing the default Jev process factory binding'),
            (STORE, 'self._end_retired_runs()', 'pass', 'missing startup migration of retired runs'),
            (STORE_IO, 'remember_replaced_sessions(self.state_db)', 'remember_replaced_sessions(other)',
             'missing the retired session migration'),
            (MEMBER, 'preauthorize=partial(_admit, action)', 'preauthorize=another',
             'missing the external admission binding'),
            (MEMBER, 'trusted_message_origin != "connector" or ', '', 'missing the verified external connector source'),
            (MEMBER, ' or not isinstance(port, _Verified)', '', 'missing the verified external connector port'),
            (MEMBER, 'or port.call.action != action ', '', 'missing the verified external connector action'),
            (MEMBER, 'params != _arguments(port.call)', 'params != _arguments(other)',
             'missing the verified external connector parameter'),
            (MEMBER, 'raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED,',
             'return DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED,', 'missing the verified external connector refusal'),
            (MEMBER, 'raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED,',
             'raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT,', 'refusal with CALLER_NOT_AUTHORIZED'),
            (PARTICIPANTS, 'timeout=100', 'timeout=101', 'legacy agent start flag --headless'),
            (PARTICIPANTS, 'create=True', 'create=True, extra=None', 'legacy agent start flag --headless'),
            (PARTICIPANTS, 'create=True', 'create=False', 'legacy agent start flag --headless'),
            ('contract/e2e/current.py', "'--detach'", "'--headless=True'", 'legacy agent start flag --headless'),
            ('sidecar/router.go', '"connect"', '"agent.attach"', 'retired Go dispatch agent.attach'),
            ('gui/src/client/generated/types.ts', '  name: string;', '  name: string;\n  replaceInteractive?: boolean;',
             'legacy generated AgentStartParams parameter replaceInteractive'),
        ]
        for path, old, new, message in cases:
            with self.subTest(path=path, message=message), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                if old:
                    original = (root / path).read_text(encoding='utf-8')
                    self.assertIn(old, original)
                    put(root, path, original.replace(old, new, 1))
                else:
                    put(root, path, new)
                result = self.run_guard(root)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(len(result.stdout.splitlines()), 2, result.stdout)
                diagnostic, summary = result.stdout.splitlines()
                self.assertTrue(diagnostic.startswith(f'{path}:'), diagnostic)
                self.assertIn(message, diagnostic)
                self.assertIn(' → ', diagnostic)
                self.assertIn('1 findings', summary)

    def test_service_factory_diagnoses_each_new_caller_at_its_source(self) -> None:
        for source, expected in [
            ('(_spec("agent.attach"), _handle),', 'retired RPC agent.attach'),
            ('(_spec(choose_method()), _handle),', 'unresolved MethodSpec target'),
            ('*((_spec(name), _handle) for name in ("service.list", "agent.detach")),', 'retired RPC agent.detach'),
        ]:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                target = root / SERVICE
                original = target.read_text(encoding='utf-8')
                anchor = 'SERVICE_BINDINGS = (\n'
                self.assertIn(anchor, original)
                line = original[:original.index(anchor)].count('\n') + 2
                put(root, SERVICE, original.replace(anchor, f'{anchor}    {source}\n', 1))
                result = self.run_guard(root)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f'{SERVICE}:{line}: {expected}', result.stdout)
                self.assertIn('1 findings', result.stdout)

    def test_forwarding_allowance_is_consumed_once_and_checks_imported_callers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            path = DECLARED_FACTORY
            text = (root / path).read_text(encoding='utf-8')
            start = text.index('    return MethodSpec(')
            end = text.index('\n    )', start) + len('\n    )')
            put(root, path, text[:end] + '\n' + text[start:end] + text[end:])
            copied = self.run_guard(root)
            self.assertEqual(copied.returncode, 1, copied.stdout)
            self.assertIn('unresolved MethodSpec target', copied.stdout)
            self.assertIn('1 findings', copied.stdout)

            put(root, path, text[:start] + '    return another(name)' + text[end:])
            unused = self.run_guard(root)
            self.assertEqual(unused.returncode, 1, unused.stdout)
            self.assertIn('unused factory compatibility allowance in declared_spec', unused.stdout)

            put(root, path, text)
            put(root, 'src/mobe/new_binding.py',
                'from mobe.core.edge.api.request_catalog.daemon.declared import declared_spec as factory\n'
                'factory(choose_method())\n')
            imported = self.run_guard(root)
            self.assertEqual(imported.returncode, 1, imported.stdout)
            self.assertIn('src/mobe/new_binding.py:2: unresolved MethodSpec target', imported.stdout)

    def test_terminal_and_e2e_argv_at_real_call_sites(self) -> None:
        cases = (
            (CORE + 'app/terminals/supervisor/supervisor.py',
             'client.terminal_run(\n                    argv,',
             'client.terminal_run(\n                    ["mobe", "agent", "attach", member],'),
            ('contract/e2e/run-peer-restart-relearn.py',
             'daemon_a.command("agent", "create",', 'daemon_a.command("agent", "attach",'),
            ('contract/e2e/run-peer-restart-relearn.py',
             'daemon_b.command("agent", "create",', 'daemon_b.command("agent", "attach",'),
            ('contract/e2e/_terminal_checks.py',
             'self.daemon.command("agent", "create",', 'self.daemon.command("agent", "attach",'),
            ('scripts/verify/check_cli_help_inventory.py',
             'invoke(cli.app, ["help", "--json"])', 'invoke(cli.app, ["agent", "attach"])'),
        )
        for path, current, retired in cases:
            with self.subTest(path=path, current=current), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                original = (ROOT / path).read_text(encoding='utf-8')
                self.assertIn(current, original)
                put(root, path, original)
                result = self.run_guard(root)
                self.assertEqual(result.returncode, 0, result.stdout)
                line = original[:original.index(current)].count('\n') + 1
                put(root, path, original.replace(current, retired, 1))
                result = self.run_guard(root)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f'{path}:{line}: legacy agent attach argv', result.stdout)
                self.assertIn('1 findings', result.stdout)

    def test_terminal_checks_only_argv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            original = (root / PYTHON_FIXTURE).read_text(encoding='utf-8')
            call = 'client.run_terminal(argv=["mobe", "agent", "start"], labels=history, command=history)\n'
            put(root, PYTHON_FIXTURE, original + call)
            result = self.run_guard(root)
            self.assertEqual(result.returncode, 0, result.stdout)
            put(root, PYTHON_FIXTURE, original + call.replace('["mobe", "agent", "start"]', '["mobe", *history]'))
            result = self.run_guard(root)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('legacy agent attach argv', result.stdout)
            self.assertIn('1 findings', result.stdout)

    def test_service_factory_reviews_unprovable_iterable_writes(self) -> None:
        cases = (
            ('names = []\nnames.append("agent.attach")', True),
            ('names = []\nnames.extend(["agent.attach"])', True),
            ('names = ()\nnames += ("agent.attach",)', True),
            ('names = []\nif chosen: names.append("agent.attach")', True),
            ('names = []\nalias = names\nfill(alias)', True),
            ('names = []\nselected = names\nif enabled:\n    selected += ["agent.attach"]', True),
            ('names = []\nif enabled:\n    selected = names\n    selected.append("agent.attach")', True),
            ('names = []\nif enabled:\n    selected = names\n    selected.extend(["agent.attach"])', True),
            ('names = []\nif enabled:\n    selected = names\n    selected += ["agent.attach"]', True),
            ('names = []\nselected = names\nfor item in choices:\n    if enabled:\n        selected += ["agent.attach"]', True),
            ('names = []\nselected = []\nif enabled:\n    selected = names\nselected.append("agent.attach")', True),
            ('names = []', False),
            ('names = []\nselected = names\nselected = []\nif enabled:\n    selected += ["agent.attach"]', False),
            ('names = []\nselected = names\nif enabled:\n    selected = []\n    selected.append("agent.attach")', False),
            ('names = []\nselected = names\nif enabled:\n    selected = []\nelse:\n    selected.append("agent.attach")', True),
        )
        for setup, rejected in cases:
            with self.subTest(setup=setup), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                original = (root / SERVICE).read_text(encoding='utf-8')
                anchor = 'SERVICE_BINDINGS = (\n'
                call = '    *((_spec(name), _handle) for name in names),'
                line = original[:original.index(anchor)].count('\n') + setup.count('\n') + 3
                put(root, SERVICE, original.replace(anchor, f'{setup}\n{anchor}{call}\n', 1))
                result = self.run_guard(root)
                self.assertEqual(result.returncode, int(rejected), result.stdout)
                if rejected:
                    self.assertIn(f'{SERVICE}:{line}: unresolved MethodSpec target', result.stdout)
                    self.assertIn('1 findings', result.stdout)

    def test_pi_invoke_method_declarations_and_bare_calls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            path = PI + 'pi_mobe.ts'
            original = (root / path).read_text(encoding='utf-8')
            declarations = ('const renderer = { invoke(n: number) { return n; } };\n'
                            'renderer.invoke(42);\n'
                            'class Renderer { public invoke<T>(value: T): T { return value; } }\n'
                            'interface Invoker { invoke<T>(method: string): Promise<T> }\n'
                            'type InvokerShape = { invoke(method: string): void };\n'
                            'abstract class Base { abstract invoke(method: string): void }\n'
                            'interface A {} interface B {} interface Port extends A, B { invoke(x: string): void }\n'
                            'type Mix = First & { id: string } & { invoke(x: string): void };\n'
                            'class Worker { value = 1\n public invoke(x: string): void {} }\n'
                            'class Current { value = [1, invoke("identity.whoami", {}, false)] }\n')
            put(root, path, original + declarations)
            result = self.run_guard(root)
            self.assertEqual(result.returncode, 0, result.stdout)
            for call in ('invoke(chooseMethod(), {});\n', 'invoke(chooseMethod(), {})\n{ render(); }\n',
                         'if (enabled) invoke(chooseMethod(), {})\n{ render(); }\n',
                         'const nested = { invoke(n: number) { return invoke(chooseMethod(), {}); } };\n'):
                with self.subTest(call=call):
                    put(root, path, original + declarations + call)
                    result = self.run_guard(root)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    line = (original + declarations).count('\n') + 1
                    self.assertIn(f'{path}:{line}: unresolved Pi tool invocation', result.stdout)
                    self.assertIn('1 findings', result.stdout)

    def assert_source_findings(self, path: str, source: str, expected: list[tuple[int, str]]) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            target = root / path
            existing = target.read_text(encoding='utf-8') if target.exists() else ''
            put(root, path, existing + source)
            result = self.run_guard(root)
        self.assertEqual(result.returncode, int(bool(expected)), result.stdout)
        diagnostics = [line.split(' → ')[0] for line in result.stdout.splitlines()[:-1]]
        offset = existing.count('\n')
        self.assertEqual(diagnostics, [f'{path}:{offset + line}: {message}' for line, message in expected], result.stdout)

    def test_python_captures_request_values_before_rebinding(self) -> None:
        for first, second in [('agent.attach', 'agent.start'), ('agent.start', 'agent.attach')]:
            with self.subTest(first=first):
                source = (
                    f'method = {first!r}\n'
                    'captured = method\n'
                    'client.request(captured, {})\n'
                    f'method = {second!r}\n'
                    'client.request(captured, {})\n'
                    'client.request(method, {})\n'
                    'field = "headless"\n'
                    'payload = {field: True}\n'
                    'alias_payload = payload\n'
                    'field = "name"\n'
                    'payload = {field: "worker"}\n'
                    'client.request("agent.start", alias_payload)\n'
                    'client.request("agent.start", payload)\n'
                    'if enabled:\n'
                    '    method = "agent.attach"\n'
                    'else:\n'
                    '    method = "agent.start"\n'
                    'client.request(method, {})\n'
                    'if enabled:\n'
                    '    method = "agent.attach"\n'
                    'else:\n'
                    '    method = "agent.attach"\n'
                    'client.request(method, {})\n'
                    'field = "headless"\n'
                    'payload = {}\n'
                    'alias_payload = payload\n'
                    'alias_payload[field] = True\n'
                    'client.request("agent.start", payload)\n'
                    'del alias_payload[field]\n'
                    'client.request("agent.start", payload)\n'
                )
                retired = 'retired RPC agent.attach'
                sites = [(3, retired), (5, retired)] if first == 'agent.attach' else [(6, retired)]
                legacy = 'legacy agent.start parameter headless'
                self.assert_source_findings(PYTHON_FIXTURE, source, [*sites, (12, legacy), (23, retired), (28, legacy)])

    def test_python_argv_checks_the_command_owner_and_expands_arguments(self) -> None:
        source = '''import asyncio
import os
import subprocess
from typer.testing import CliRunner
from mobe.cli.commands.common.root import app as mobe_app
from _daemon_runner import IsolatedDaemon
prefix = ("agent",)
flag = "--headless"
argv = ["mobe", *prefix, "start", flag]
flag = "--json"
runner = CliRunner()
isolated = IsolatedDaemon(path)
subprocess.run(["mobe", "agent", "start", "--headless"])
subprocess.run(args=argv)
asyncio.create_subprocess_exec("mobe", *prefix, "start", "--headless")
os.execv("/bin/mobe", ["process-label", *prefix, "start", "--headless"])
runner.invoke(mobe_app, [*prefix, "start", "--headless"])
isolated.command(*prefix, "start", "--headless")
subprocess.run(["other", *prefix, "start", "--headless"])
subprocess.run(["mobe", "message", "send", "agent", "start", "--headless"])
subprocess.run(["mobe", "agent", "start", ["--headless"]])
subprocess.run(["mobe", "agent", "start", "--", "--headless"])
subprocess.run(["mobe", "agent", "start", flag])
os.execv("/bin/other", ["mobe", *prefix, "start", "--headless"])
runner.invoke(other_app, [*prefix, "start", "--headless"])
other.command(*prefix, "start", "--headless")
subprocess.run(["mobe", "agent", "start", *options, "--headless"])
subprocess.run(["python3", "-m", "mobe", *prefix, "start", "--headless"])
subprocess.run(["python3", "-m", "other", *prefix, "start", "--headless"])
subprocess.run(["other", *prefix, "start", "--headless"], executable="mobe")
subprocess.run(["mobe", *prefix, "start", "--headless"], executable="other")
prefix_list = ["mobe", "agent", "start"]
list_alias = prefix_list
list_alias.append("--headless")
subprocess.run(prefix_list)
list_alias[-1] = "--json"
subprocess.run(prefix_list)
captured_argv = (*prefix_list,)
list_alias += ["--headless"]
subprocess.run(captured_argv)
subprocess.run(prefix_list)
'''
        diagnostic = 'legacy agent start flag --headless'
        sites = (*range(13, 19), 28, 30, 35, 41)
        self.assert_source_findings('contract/e2e/argv_fixture.py', source, [(line, diagnostic) for line in sites])

    def test_python_container_identity_survives_joins_and_concatenation(self) -> None:
        legacy = 'legacy agent attach argv'
        for setup in ('argv = {items} + []\n', 'if choice:\n    argv = {items}\nelse:\n    argv = {items}\n'):
            for old, new in (('list', 'attach'), ('attach', 'list')):
                source = 'import subprocess\n' + setup.format(items=['mobe', 'agent', old])
                source += f'alias = argv\nalias[2] = {new!r}\nsubprocess.run(argv)\nalias[unknown] = value\nsubprocess.run(argv)\n'
                with self.subTest(setup=setup, new=new):
                    self.assert_source_findings(PYTHON_FIXTURE, source, [(source.count('\n') - 2, legacy)] if new == 'attach' else [])
        source = '''if choice:
    p = {"configuration": {"mode": "old"}}
    q = p
else:
    q = {"configuration": {"mode": "old", "model": "current"}}
    p = q
client.request("agent.model.configure", p)
q.update(headless=True)
client.request("agent.start", p)
p.clear()
client.request("agent.start", q)
q.update({"configuration": {"mode": "old"}})
client.request("agent.model.configure", p)
q.update(unknown)
client.request("agent.model.configure", p)
'''
        model = 'legacy agent.model.configure parameter mode'
        self.assert_source_findings(PYTHON_FIXTURE, source, [(7, model), (9, 'legacy agent.start parameter headless'), (13, model)])

    def test_python_expands_runner_argv_and_distinguishes_shell_execution(self) -> None:
        source = '''import subprocess
from typer.testing import CliRunner
from mobe.cli.runtime.entry import app
from other.runtime.entry import app as other
from _daemon_runner import IsolatedDaemon
argv = ["agent", "attach"]
CliRunner().invoke(app, *(argv,))
CliRunner().invoke(other, *(argv,))
subprocess.run(["mobe", *argv])
subprocess.run(["mobe", *argv], shell=True)
class Unrelated:
    daemon: OtherDaemon
    def run(self):
        self.daemon.command(*argv)
class Real:
    def __init__(self):
        self.daemon: IsolatedDaemon = get_daemon()
    def run(self):
        self.daemon.command(*argv)
        self.daemon.command("agent", "list")
'''
        self.assert_source_findings('contract/e2e/argv_fixture.py', source, [(line, 'legacy agent attach argv')
                                                                           for line in (7, 9, 19)])

    def test_only_agent_subparsers_and_typer_options_are_guarded(self) -> None:
        source = '''other = parser.add_subparsers().add_parser("other")
other.add_argument("--headless")
other.add_subparsers().add_parser("attach")
agent_parser.add_parser("model").add_argument("--mode")
agent_parser.add_parser("start").add_argument("--replace-interactive")
start = agent_parser.add_parser("start")
start.add_argument_group("startup").add_argument("--headless")
start.add_mutually_exclusive_group().add_argument("--headless")
other.add_argument_group("startup").add_mutually_exclusive_group().add_argument("--headless")
'''
        self.assert_source_findings(REGISTRATION, source, [(4, 'legacy agent CLI option --mode'),
                                                            (5, 'legacy agent CLI option --replace-interactive'),
                                                            *((line, 'legacy agent CLI option --headless') for line in (7, 8))])
        self.assert_source_findings(AGENT_MODEL, 'import click\na = typer.Option("--mode", "--model")\n'
                                    'b = typer.Option("--model", "--mode")\nclick.option("--mode", default="--model")\n',
                                    [(line, 'legacy agent CLI option --mode') for line in (3, 4)])
        self.assert_source_findings(ORG_COMMANDS, '\nimport typer\nmode = typer.Option(None, "--mode", "--headless")\n', [])

    def test_typescript_tool_aliases_and_object_spread(self) -> None:
        source = '''const fixture = {name: "harness_read"};
const currentAlias = fixture;
pi.registerTool(currentAlias);
const retired = {name: "harness_route"};
const retiredAlias = retired;
pi.registerTool({name: "harness_route"});
pi.registerTool(retiredAlias);
pi.registerTool({...retiredAlias});
pi.registerTool({...retiredAlias, ...currentAlias});
pi.registerTool({...currentAlias, ...retiredAlias});
const changed = {name: "harness_read"};
const changedAlias = changed;
pi.registerTool(changed);
const snapshot = {...changedAlias};
changedAlias.label = "Display name";
pi.registerTool(changed);
changedAlias["name"] = "harness_";
changedAlias.name += "route";
pi.registerTool(snapshot);
pi.registerTool({...changed});
changedAlias.name = "harness_read";
pi.registerTool(changed);
class Retired { value = [1, invoke("agent.attach", {}, false)] }
'''
        retired = 'retired Pi tool harness_route'
        self.assert_source_findings(PI + 'pi_mobe.ts', source, [
            *((line, retired) for line in (6, 7, 8, 10, 20)), (23, 'retired RPC agent.attach'),
        ])
        source = '''const old = {headless: true};
const legacy = {mode: "old"};
const settings = {configuration: {...legacy}};
transport.invoke("agent.start", {headless: true});
transport.invoke("agent.start", {...old});
transport.invoke("agent.model.configure", {configuration: {mode: "old"}});
transport.invoke("agent.model.configure", {...settings});
transport.invoke("agent.model.configure", {...settings, configuration: {model: "current"}});
transport.invoke("agent.model.configure", {configuration: {...legacy, model: "current"}, ...{configuration: {}}});
old.name = "worker";
transport.invoke("agent.start", {...old});
const copy = {...settings};
settings["configuration"] = {model: "current"};
transport.invoke("agent.model.configure", settings);
transport.invoke("agent.model.configure", copy);
transport.invoke("agent.model.configure", {...settings, ["configuration"]: {mode: "old"}});
transport.invoke("agent.model.configure", {...copy, ["configuration"]: {model: "current"}});
const nested = {...copy}; delete copy.configuration.mode; transport.invoke("agent.model.configure", nested);
'''
        start = 'legacy agent.start parameter headless'
        configure = 'legacy agent.model.configure parameter mode'
        self.assert_source_findings(GUI, source, [(4, start), (5, start), (6, configure), (7, configure),
                                                  (11, start), (15, configure), (16, configure)])

    def test_contract_diagnostics_locate_each_openapi_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            path = root / OPENAPI
            original = path.read_text(encoding='utf-8')
            for http, catalog in ((True, False), (False, True), (True, True)):
                with self.subTest(http=http, catalog=catalog):
                    doc = json.loads(original)
                    http_schema = doc['paths']['/daemon/request/agent.start']['post']['requestBody']['content']
                    http_schema = http_schema['application/json']['schema']
                    catalog_schema = doc['x-mobe-methods'][0]['paramsSchema']
                    http_schema['additionalProperties'] = http
                    catalog_schema['additionalProperties'] = catalog
                    text = json.dumps(doc, indent=2)
                    put(root, OPENAPI, text)
                    result = self.run_guard(root)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    lines = [line for line, text_line in enumerate(text.splitlines(), 1)
                             if '"additionalProperties": true' in text_line]
                    expected = [f'{OPENAPI}:{line}: agent.start parameters must be closed' for line in lines]
                    self.assertEqual([line.split(' → ')[0] for line in result.stdout.splitlines()[:-1]], expected)
                    if http and catalog:
                        put(root, OPENAPI, json.dumps(doc))
                        compact = self.run_guard(root)
                        self.assertEqual(compact.returncode, 1, compact.stdout)
                        self.assertEqual(compact.stdout.count(f'{OPENAPI}:1: agent.start parameters must be closed'), 2,
                                         compact.stdout)
                        self.assertIn('2 findings', compact.stdout)

    def test_diagnostics_do_not_echo_raw_exception_or_import_location(self) -> None:
        sentinel = 'private-location-sentinel'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            put(root, DECLARATIONS, json.dumps({'methods': [{'name': {sentinel: True}}]}))
            path = PI + 'ordinary.ts'
            text = (root / path).read_text(encoding='utf-8')
            put(root, path, text + f'import {{old}} from "./{sentinel}/pi_inbox_watch.ts";\n')
            put(root, PYTHON_FIXTURE, '\x00')
            module_sentinel = sentinel.replace('-', '_')
            put(root, 'src/mobe/diagnostic_fixture.py',
                f'ref = "mobe.core.edge.adapters.harness.codex.process./{sentinel}"\n'
                f'from {module_sentinel}.fake_pi_rpc import start\n'
                f'from {module_sentinel} import CodexInteractiveAppServer\n')
            result = self.run_guard(root)
        self.assertEqual(result.returncode, 1, result.stdout)
        for private in (sentinel, module_sentinel, directory):
            self.assertNotIn(private, result.stdout)
            self.assertNotIn(private, result.stderr)
        self.assertIn('legacy Codex import/export mobe.core.edge.adapters.harness.codex.process →', result.stdout)
        self.assertIn('legacy Codex import/export CodexInteractiveAppServer →', result.stdout)
        self.assertIn('legacy harness fixture imported by production: fake_pi_rpc →', result.stdout)
        self.assertIn('incomplete request contract →', result.stdout)
        self.assertIn('retired Pi resource reference pi_inbox_watch.ts', result.stdout)
        self.assertIn('cannot parse Python →', result.stdout)

    def test_declared_factory_must_forward_the_original_parameter(self) -> None:
        for change, diagnostic in [
            ('    if name == "user.device.list":\n        name = "agent.attach"\n', 'unresolved MethodSpec target'),
            ('    name = "agent.attach"\n', 'retired RPC agent.attach'),
        ]:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                original = (root / DECLARED_FACTORY).read_text(encoding='utf-8')
                put(root, DECLARED_FACTORY, original.replace('    return MethodSpec(', change + '    return MethodSpec(', 1))
                result = self.run_guard(root)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(diagnostic, result.stdout)
                self.assertIn('unused factory compatibility allowance in declared_spec', result.stdout)
                self.assertIn('2 findings', result.stdout)

    def test_pi_callback_parameters_shadow_outer_literals(self) -> None:
        for parameter, outer, source, finding in (
            ('method', 'identity.whoami', 'const send = (method: string) => invoke(method, {}, false);', 'invocation'),
            ('method', 'identity.whoami',
             'async function send(method: string): Promise<Result<unknown>> { return invoke(method, {}); }', 'invocation'),
            ('name', 'harness_read', 'const register = name => pi.registerTool({name});', 'registration'),
        ):
            for shadow in ('', f'const {parameter} = "{outer}";\n'):
                with self.subTest(source=source, shadow=bool(shadow)), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    mirror(root)
                    path = PI + 'pi_mobe.ts'
                    original = (root / path).read_text(encoding='utf-8')
                    put(root, path, original + shadow + source + '\n')
                    result = self.run_guard(root)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(f'unresolved Pi tool {finding}', result.stdout)
                    self.assertIn('1 findings', result.stdout)

    def test_real_cli_family_keyword_needs_the_matching_agent_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            path = REGISTRATION
            text = (ROOT / path).read_text(encoding='utf-8')
            positive = text.replace('runtime.add_family(tui_app,', 'runtime.add_family(family=tui_app,', 1)
            self.assertNotEqual(text, positive)
            put(root, path, positive)
            result = self.run_guard(root)
            self.assertEqual(result.returncode, 0, result.stdout)
            for replacement in ('runtime.add_family(agent_app, name="operators")',
                                'other_runtime.add_family(agent_app, name="agent")',
                                'runtime.add_family(agent_app, name="agent", parent=org_app)'):
                with self.subTest(replacement=replacement):
                    altered = positive.replace('runtime.add_family(agent_app, name="agent")', replacement, 1)
                    self.assertNotEqual(positive, altered)
                    put(root, path, altered)
                    result = self.run_guard(root)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn('missing effective agent tui registration', result.stdout)
                    self.assertIn('1 findings', result.stdout)

    def test_exact_retained_statement_cannot_be_copied(self) -> None:
        path = 'contract/e2e/product/participants.py'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            text = (root / path).read_text(encoding='utf-8')
            put(root, path, text + text.split('\n', 1)[1])
            result = self.run_guard(root)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f'{path}:4: legacy agent start flag --headless', result.stdout)
        self.assertIn('1 findings', result.stdout)

    def test_removed_allowance_cannot_be_reintroduced_later(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            put(root, PARTICIPANTS, 'def start_worker(peer, name, *, create=True): pass\n')
            result = self.run_guard(root)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('unused compatibility allowance in start_worker', result.stdout)

    def test_renamed_watch_is_detected_through_a_live_reexport(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            put(root, PI + 'ordinary.ts', 'export { InboxWatch as current } from "./watch.js";\n')
            put(root, PI + 'watch.ts', 'export class InboxWatch {}\n')
            result = self.run_guard(root)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f'{PI}watch.ts:1: retired Pi inbox-watch export', result.stdout)
        self.assertIn('1 findings', result.stdout)

    def test_required_files_must_have_effective_entry_points(self) -> None:
        for path, message in [
            (REGISTRATION, 'agent tui registration'), (ROUTER, 'catalog dispatch'),
            (REGISTRY, 'catalog assembly'), (PI + 'pi_mobe.ts', 'Pi tool registration'),
            (PI + 'pi_daemon_ipc.ts', 'daemon IPC connection'),
        ]:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                put(root, path, '')
                empty = self.run_guard(root)
                self.assertEqual(empty.returncode, 1, empty.stdout)
                self.assertIn(f'{path}:1: empty required source', empty.stdout)
                put(root, path, '// Historical entry.\n' if path.endswith('.ts') else '# Historical entry.\n')
                comments = self.run_guard(root)
                self.assertEqual(comments.returncode, 1, comments.stdout)
                self.assertIn(f'{path}:1: missing effective {message}', comments.stdout)

    def test_walk_errors_fail_closed(self) -> None:
        scan = runpy.run_path(str(GUARD))['scan']
        walk = os.walk

        def partially_unreadable(path, *, onerror):
            if path.name == 'sidecar':
                onerror(PermissionError(13, 'permission denied', path / 'private'))
            yield from walk(path, onerror=onerror)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mirror(root)
            with patch.object(os, 'walk', partially_unreadable):
                findings, _ = scan(root)
        self.assertEqual(len(findings), 1)
        self.assertIn('sidecar/private:1: cannot traverse scan root (PermissionError)', str(findings[0]))

    def test_removed_and_malformed_inputs_fail_closed(self) -> None:
        for path, invalid, message in [
            (REGISTRATION, 'def broken(', 'cannot parse Python'),
            (MOCK, '{', 'invalid JSON contract'),
            (MEMBER, None, 'cannot read required source'),
        ]:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                mirror(root)
                if invalid is None:
                    (root / path).unlink()
                else:
                    put(root, path, invalid)
                result = self.run_guard(root)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stdout)


if __name__ == '__main__':
    unittest.main()
