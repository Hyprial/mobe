"""Guarded entry points, diagnostics and shared AST helpers."""

from __future__ import annotations

import ast
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import takewhile
from pathlib import PureWindowsPath

CORE = 'src/mobe/core/'
API = CORE + 'edge/api/'
HARNESS = CORE + 'edge/adapters/harness/'
CODEX = HARNESS + 'codex/'
PI = HARNESS + 'pi/resources/'
PI_INIT = HARNESS + 'pi/__init__.py'
PI_EXTENSION = PI + 'pi_mobe.ts'
CLI = 'src/mobe/cli/'
REGISTRATION = CLI + 'runtime/registration.py'
GUARD = 'scripts/ci/check_hc_old_paths.py'
OPENAPI = 'contract/daemon-request/openapi.json'
DECLARATIONS = 'src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json'
MOCK = 'gui/src/dev/contract-mock/contract.generated.json'
CLIENT = 'gui/src/client/generated/index.ts'
TYPES = 'gui/src/client/generated/types.ts'

RETIRED_METHODS = frozenset({
    'agent.attach', 'agent.detach', 'agent.member.carrier.hello',
    'agent.member.turn.started', 'agent.member.turn.ended', 'agent.member.turn.refresh',
    'session.register', 'session.register_guarded', 'session.refresh', 'session.heartbeat',
    'session.unregister', 'session.turn.started', 'session.turn.ended', 'session.turn.refresh',
    'lifecycle.start', 'lifecycle.resume.preflight', 'agent.start.preflight', 'agent.resume.restore',
    'agent.runtime-launch.acquire', 'agent.runtime-launch.custody', 'agent.runtime-launch.release',
})
OLD_FIELDS = {'mode', 'headless', 'replaceInteractive', 'replace_interactive'}
OLD_FLAGS = {'--headless', '--replace-interactive'}
UNKNOWN_SPREAD = object()
PI_FILES = {'pi_harness_attach.ts', 'pi_inbox_watch.ts'}
CLAUDE_COMMANDS = {'claude-channel', 'claude-channel-recover'}
CODEX_MODULE = 'mobe.core.edge.adapters.harness.codex.'
CODEX_PREFIXES = tuple(CODEX_MODULE + name for name in ('app_server', 'process', 'transport'))
PI_ENTRY = 'mobe agent start pi --name <name> and the terminal Pi tools'
OLD_FIXTURES = {'fake_pi_rpc', 'fake_codex_app_server', '_pi_attach_support'}
AGENT_ENTRY = 'mobe agent start, agent tui attach, or agent connector commands'
REQUEST_ENTRY = 'the existing request catalog and agent-channel'

TRANSPORT = CORE + 'app/application/wiring/transport.py'
LAUNCHER = CORE + 'runtime/harness/runtime/launcher.py'
STORE = CORE + 'runtime/agent/desired_state/store.py'
STORE_IO = CORE + 'runtime/agent/desired_state/store_io.py'
MEMBER = API + 'request_catalog/agent/connector/member.py'
ROUTER = API + 'ipc/router.py'
REGISTRY = API + 'request_catalog/registry.py'
MACHINE = CLI + 'runtime/machine_argv.py'
CRITICAL = {
    REGISTRATION: ('agent tui registration',), ROUTER: ('catalog dispatch',), REGISTRY: ('catalog assembly', 'catalog bindings'),
    PI_INIT: ('terminal Pi export',), PI_EXTENSION: ('Pi tool registration', 'Pi tool invocation'),
    PI + 'pi_daemon_ipc.ts': ('daemon IPC export', 'daemon IPC connection'), PI + 'pi_local_ipc.ts': ('local IPC export',),
}
MEMBER_CONFIG = 'MOBE_PI_MEMBER_CONFIG'
API_START_CONSTANT = 'mobe.core.edge.api.request_catalog.agent.lifecycle.AGENT_START'
LIFECYCLE = API + 'request_catalog/agent/lifecycle.py'
REQUEST_CALLS = {'invoke', 'request', 'call', 'handle', 'frame', 'daemon_request', 'daemon_request_once', 'dispatch', 'callDaemon', 'report', '_ipc_lifecycle_start', 'declared_spec'}

PROTECTED_SIGNATURES = {
    (TRANSPORT, '_WiringTransportMixin._startup_compose_delivery_plane'): '73dbec122860a369eb67fdb4',
    (LAUNCHER, 'HarnessLauncher.__init__'): '50c6d978a3b5ad6e3cbb5170',
    (LAUNCHER, 'HarnessLauncher._make_python_process'): '9833bf3b51c7d8422e45b1e4',
    (LAUNCHER, 'HarnessLauncher.start_with_observer'): '1d96d6e5b35dfe9c7656890b',
    (STORE, 'DesiredStateStore.__init__'): 'c55f0e386e657c53ec158f78',
    (STORE_IO, '_DesiredStateStoreIoMixin._end_retired_runs'): '47998014b26ae31da7a4fc6a',
    (MEMBER, '_binding'): 'f7f04da651452c4cc7bd4df8',
    (MEMBER, '_admit'): '1075a8ab32574c91136501ce',
}

SCAN_ROOTS = ('src/mobe', 'contract/e2e', 'scripts', 'gui/src', 'sidecar')
SKIP_DIRS = {'.git', '.venv', '__pycache__', 'node_modules'}
SKIP_PATHS = {'scripts/archived', 'scripts/ci/hc_old_paths', 'src/mobe/_gui'}
REQUESTS = {'agent.start': 'AgentStartParams', 'agent.model.configure': 'AgentModelConfigureParams'}


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    problem: str
    alternative: str
    offset: int = field(default=0, repr=False)

    def __str__(self) -> str:
        return f'{self.path}:{self.line}: {self.problem} → {self.alternative}'


def dotted(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f'{dotted(node.value)}.{node.attr}'
    return ''


def argument(call: ast.Call, index: int, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name),
                call.args[index] if index < len(call.args) else None)


def expanded_args(nodes: list[ast.expr], resolve) -> tuple:
    values = []
    for node in nodes:
        value = resolve(node)
        if isinstance(node, ast.Starred):
            values.extend(value if isinstance(value, (tuple, str)) else (UNKNOWN_SPREAD,))
        else:
            values.append(value)
    return tuple(values)


def literal(node: ast.AST | None, names: dict[str, object], depth: int = 0) -> object:
    if depth > 12:
        return None

    def resolve(part: ast.AST) -> object:
        return literal(part, names, depth + 1)

    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        value = names.get(node.id)
        return resolve(value) if isinstance(value, ast.AST) else value
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return expanded_args(node.elts, resolve)
    if isinstance(node, (ast.Starred, ast.FormattedValue, ast.keyword)):
        return resolve(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        operand = resolve(node.operand)
        if type(operand) is int:
            return -operand if isinstance(node.op, ast.USub) else operand
    if isinstance(node, ast.IfExp):
        condition = resolve(node.test)
        if isinstance(condition, bool):
            return resolve(node.body if condition else node.orelse)
    if isinstance(node, ast.JoinedStr):
        pieces = [resolve(value) for value in node.values]
        parts = [value for value in pieces if isinstance(value, str)]
        if len(parts) == len(pieces):
            return ''.join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = resolve(node.left), resolve(node.right)
        if isinstance(left, str) and isinstance(right, str):
            return left + right
        if isinstance(left, tuple) and isinstance(right, tuple):
            return left + right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        base = resolve(node.func.value)
        args = [resolve(arg) for arg in node.args]
        if isinstance(base, str) and not node.keywords:
            if node.func.attr == 'join' and len(args) == 1 and isinstance(args[0], tuple):
                if all(isinstance(part, str) for part in args[0]):
                    return base.join(args[0])
            if node.func.attr == 'format' and all(isinstance(part, (str, int)) for part in args):
                if re.fullmatch(r'[^{}]*(?:\{(?:\d+)?\}[^{}]*)*', base):
                    try:
                        return base.format(*args)
                    except (ValueError, IndexError):
                        return None
    return None


def strings(value: object):
    if isinstance(value, str):
        yield value
    if isinstance(value, tuple):
        for item in value:
            yield from strings(item)


def mobe_executable(value: object) -> bool:
    return isinstance(value, str) and PureWindowsPath(value).name.lower() in {'mobe', 'mobe.exe'}


def mobe_argv(values: object) -> tuple:
    if not isinstance(values, tuple) or not values:
        return ()
    program, *args = values
    if mobe_executable(program):
        return tuple(args)
    if isinstance(program, str) and re.fullmatch(r'pythonw?(?:\d+(?:\.\d+)?)?(?:\.exe)?',
                                                 PureWindowsPath(program).name.lower()):
        if args[:2] == ['-m', 'mobe'] or args[:2] == ['-m', 'mobe.cli']:
            return tuple(args[2:])
    return ()


def terminal_argv(values: object):
    if not isinstance(values, tuple) or len(values) < 2:
        return
    family, command, *args = values
    if family == 'mcp' and command in ('claude-channel', 'claude-channel-recover'):
        yield 'legacy Claude machine argv', AGENT_ENTRY
    if family != 'agent':
        return
    if command in ('attach', 'detach'):
        yield f'legacy agent {command} argv', AGENT_ENTRY
    options = takewhile(lambda item: item not in ('--', '--args', UNKNOWN_SPREAD), args)
    flags = {item.split('=', 1)[0] for item in options if isinstance(item, str)}
    if command == 'start':
        for flag in sorted(flags & OLD_FLAGS):
            yield f'legacy agent start flag {flag}', AGENT_ENTRY
    if command == 'model' and '--mode' in flags:
        yield 'legacy agent model --mode argv', AGENT_ENTRY


def fingerprint(node: ast.AST) -> str:
    def shape(value):
        if isinstance(value, ast.AST):
            return type(value).__name__, tuple(
                (field, shape(child)) for field, child in ast.iter_fields(value)
                if child is not None and child != []
            )
        if isinstance(value, list):
            return tuple(map(shape, value))
        return value

    return hashlib.sha256(repr(shape(node)).encode()).hexdigest()[:24]


def local_nodes(body):
    for node in body:
        yield node
        if isinstance(node, ast.comprehension):
            yield from local_nodes((node.iter, *node.ifs))
        elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from local_nodes(ast.iter_child_nodes(node))


def bindings(body, name: str):
    return [node for node in local_nodes(body) if (
        isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)) and dotted(node) == name
        or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)) and node.name == name
        or isinstance(node, ast.alias) and (node.asname or node.name.split('.')[0]) == name
        or isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name
        or isinstance(node, ast.MatchMapping) and node.rest == name
    )]


def check_entry_counts(path: str, counts: Counter[str], findings: list[Finding]) -> None:
    for entry in CRITICAL.get(path, ()):
        if not counts[entry]:
            findings.append(Finding(path, 1, f'missing effective {entry}', 'restore the current entry point'))


TOKEN = re.compile(
    r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|'
    r'`(?:\\.|[^`\\])*`|[\w$]+|[^\s]', re.DOTALL,
)


def source_tokens(text: str):
    for match in TOKEN.finditer(text):
        token = match[0]
        if not token.startswith(('//', '/*')):
            yield token, match.start()


def line_at(text: str, offset: int) -> int:
    return text.count('\n', 0, max(0, offset)) + 1


def ts_parts(tokens: list[str], separators: str) -> list[list[str]]:
    parts: list[list[str]] = [[]]
    stack: list[str] = []
    closing = {'(': ')', '[': ']', '{': '}'}
    for token in tokens:
        if stack and token == stack[-1]:
            stack.pop()
        elif not stack and token in separators:
            parts.append([])
            continue
        elif token in closing:
            stack.append(closing[token])
        parts[-1].append(token)
    return parts


def ts_argument_lists(tokens: list[str], start: int) -> list[list[str]]:
    if tokens[start:start + 1] == ['<']:
        level = 0
        for index in range(start, len(tokens)):
            level += (tokens[index] == '<') - (tokens[index] == '>')
            if not level:
                start = index + 1
                break
    if tokens[start:start + 1] != ['(']:
        return []
    level = 1
    for end in range(start + 1, len(tokens)):
        level += (tokens[end] == '(') - (tokens[end] == ')')
        if not level:
            return ts_parts(tokens[start + 1:end], ',')
    return []
