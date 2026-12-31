"""Find retired Python calls, registration and environment handling."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from .compatibility import TRANSITIONS
from .factories import DECLARED_FACTORY, check_factories
from .protected import check_protected
from .rules import (
    AGENT_ENTRY, CLAUDE_COMMANDS, CLI, CODEX_PREFIXES, MACHINE, MEMBER_CONFIG, OLD_FIELDS, OLD_FIXTURES,
    OLD_FLAGS, PI_ENTRY, PI_FILES, REGISTRATION, REGISTRY, REQUEST_CALLS, REQUEST_ENTRY, REQUESTS, RETIRED_METHODS,
    ROUTER, Finding, argument, check_entry_counts, dotted, fingerprint, literal, strings, terminal_argv,
)

AGENT_APP = 'mobe.cli.commands.agent.admin.agent_app'
TUI_APP = 'mobe.cli.commands.agent.tui.tui_app'
ORGFS_PACKAGE = 'mobe.core.edge.services.orgfs_web.webserver'
ORGFS_IPC = 'src/mobe/core/edge/services/orgfs_web/webserver/ipc.py'
KERNEL_REQUEST_CLIENTS = ('mobe.kernel', 'mobe.kernel.impl.ipc', 'mobe.kernel.impl.ipc.client',
                          'mobe.gui.adapter.operations.client')
REQUEST_CLIENTS = {
    **{f'{module}.{name}': 0 for module in KERNEL_REQUEST_CLIENTS for name in ('daemon_request', 'daemon_request_once')},
    **{f'{module}.daemon_request': 1 for module in (ORGFS_PACKAGE, f'{ORGFS_PACKAGE}.ipc',
                                                     '_org_network_membership_probes', 'participants')},
}
COMMAND_SINKS = {
    'subprocess.run', 'subprocess.Popen', 'subprocess.call', 'subprocess.check_call', 'subprocess.check_output',
    'asyncio.create_subprocess_exec', 'os.execv', 'os.execve', 'os.posix_spawn', 'os.posix_spawnp',
    'terminal.run', 'terminal.spawn',
}
TERMINAL_ARGV_METHODS = {'terminal_run', 'run_terminal'}
CLI_RUNNERS = {'typer.testing.CliRunner', 'click.testing.CliRunner'}
HISTORICAL_ARGV = 'contract/e2e/_upgrade_continuity/channel_probe.py'



class PythonSurface(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.Module, findings: list[Finding]):
        self.path = path
        self.tree = tree
        self.findings = findings
        self.scope: list[str] = []
        self.signatures: list[str] = []
        self.live: Counter[str] = Counter()
        self.agent_roots: set[tuple[tuple[str, ...], str]] = set()
        self.agent_tuis: set[tuple[tuple[str, ...], str]] = set()
        self.consumed: Counter[tuple[str, str, str]] = Counter()
        self.rejected: Counter[tuple[str, str]] = Counter()
        self.method_sites: list[tuple[ast.Call, ast.expr | None, str, str, str | None]] = []
        self.local_calls: dict[str, list[ast.Call]] = defaultdict(list)
        self.values: list[dict[str, ast.AST]] = [{}]
        self.aliases: dict[str, str] = {}
        self.parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        self.reported: set[tuple[int, str]] = set()
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = defaultdict(list)
        self.visit(tree)
        self.live['agent tui registration'] = len(self.agent_roots & self.agent_tuis)

    def value(self, node: ast.AST | None) -> object:
        names = {name: value for frame in self.values for name, value in frame.items()}
        return literal(node, names)
    def name(self, node: ast.AST | None) -> str:
        name = dotted(node)
        first, sep, rest = name.partition('.')
        return self.aliases.get(first, first) + sep + rest

    def emit(self, node: ast.AST, problem: str, alternative: str) -> None:
        owner = '.'.join(self.scope) or '<module>'
        statement = node
        while not isinstance(statement, ast.stmt) and statement in self.parents:
            statement = self.parents[statement]
        local = (id(statement), problem)
        if local in self.reported:
            return
        self.reported.add(local)
        digest = fingerprint(statement)
        key = owner, digest, problem
        signature = self.signatures[-1] if self.signatures else None
        pinned_signature, allowed = TRANSITIONS.get((self.path, owner), (None, ()))
        if signature == pinned_signature and self.consumed[key] < allowed.count((digest, problem)):
            self.consumed[key] += 1
            return
        self.rejected[owner, problem] += 1
        self.findings.append(Finding(self.path, getattr(node, 'lineno', 1), problem, alternative))
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.values.append({})
        aliases = self.aliases.copy()
        self.generic_visit(node)
        self.aliases = aliases
        self.values.pop()
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.functions['.'.join((*self.scope, node.name))].append(node)
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call):
                self.check_cli(decorator, default=node.name.replace('_', '-'))
        self.scope.append(node.name)
        self.signatures.append(fingerprint(node.args))
        inputs: dict[str, ast.AST] = {arg.arg: ast.Constant(None) for arg in (*node.args.posonlyargs, *node.args.args,
                                                        *node.args.kwonlyargs)}
        aliases = self.aliases.copy()
        self.aliases.update({name: name for name in inputs})
        self.values.append(inputs)
        self.generic_visit(node)
        self.values.pop()
        self.aliases = aliases
        self.signatures.pop()
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def dereference(self, target: ast.AST | None, depth: int = 0) -> ast.AST | None:
        if isinstance(target, ast.Name) and depth < 12:
            bound = next((frame[target.id] for frame in reversed(self.values) if target.id in frame), target)
            if bound is not target:
                return self.dereference(bound, depth + 1)
        return target
    def remember(self, target: ast.AST, value: ast.AST | None) -> None:
        if self.path == REGISTRY and self.scope == ['_build_registry'] and dotted(target) == 'registry' and (
            isinstance(value, ast.Call) and dotted(value.func) == 'MethodRegistry.from_bindings'
            and fingerprint(argument(value, 0, 'bindings') or ast.Constant(None))
            == fingerprint(ast.parse('(*base_bindings, relay_binding)', mode='eval').body)
        ):
            self.live['catalog bindings'] += 1
        if not self.scope and isinstance(target, ast.Name):
            if target.id == 'METHOD_REGISTRY' and isinstance(value, ast.Call) and dotted(value.func) == '_build_registry':
                self.live['catalog assembly'] += 1
            if (target.id == 'PI_TERMINAL_EXTENSION' and
                    (isinstance(value, ast.Call) and any(self.value(arg) == 'pi_mobe.ts' for arg in value.args)
                     or isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div)
                     and self.value(value.right) == 'pi_mobe.ts')):
                self.live['terminal Pi export'] += 1
        if isinstance(target, ast.Subscript) and self.value(target.slice) == MEMBER_CONFIG:
            self.emit(target, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
        if isinstance(target, ast.Name) and value is not None:
            self.values[-1][target.id] = value
            name = self.name(value)
            self.aliases[target.id] = name or target.id
    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for target in node.targets:
            self.remember(target, node.value)
    def visit_Dict(self, node: ast.Dict) -> None:
        if any(self.value(key) == MEMBER_CONFIG for key in node.keys):
            self.emit(node, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
        self.generic_visit(node)
    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        self.remember(node.target, node.value)

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            local = item.asname or item.name.partition('.')[0]
            self.aliases[local] = item.name if item.asname else local
            self.check_symbol(node, item.name)
    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        package = node.module or ''
        if node.level and self.path.startswith('src/'):
            parent = PurePosixPath(self.path.removeprefix('src/')).parts[:-node.level]
            package = '.'.join((*parent, package)).rstrip('.')
        self.check_fixture(node, package)
        for item in node.names:
            qualified = f'{package}.{item.name}'
            self.aliases[item.asname or item.name] = qualified
            if not OLD_FIXTURES.intersection(package.split('.')):
                self.check_symbol(node, qualified)

    def check_fixture(self, node: ast.AST, value: str) -> None:
        if self.path.startswith('src/') and OLD_FIXTURES.intersection(value.split('.')):
            self.emit(node, f'legacy harness fixture imported by production: {value}', AGENT_ENTRY)
    def check_symbol(self, node: ast.AST, value: str) -> None:
        name = value.rsplit('.', 1)[-1]
        self.check_fixture(node, value)
        if name == 'PI_HARNESS_ATTACH_EXTENSION':
            self.emit(node, 'retired Pi attach export PI_HARNESS_ATTACH_EXTENSION', PI_ENTRY)
        if (name == 'CodexInteractiveAppServer' or any(
            value == prefix or value.startswith(prefix + '.') for prefix in CODEX_PREFIXES
        )):
            self.emit(node, f'legacy Codex import/export {value}', 'the Codex terminal interface')
    def visit_Attribute(self, node: ast.Attribute) -> None:
        name = dotted(node)
        if name.startswith('mobe.') or name.endswith('.PI_HARNESS_ATTACH_EXTENSION'):
            self.check_symbol(node, self.name(node))
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == MEMBER_CONFIG and isinstance(node.ctx, ast.Store):
            self.emit(node, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
        if node.id == 'PI_HARNESS_ATTACH_EXTENSION':
            self.check_symbol(node, node.id)
    def check_value(self, node: ast.expr) -> None:
        value = self.value(node)
        if not isinstance(value, str):
            return
        if value in CLAUDE_COMMANDS and self.path == MACHINE:
            self.emit(node, f'legacy Claude machine selector {value}', 'agent-channel')
        if PurePosixPath(value).name in PI_FILES:
            self.emit(node, f'retired Pi resource reference {PurePosixPath(value).name}', PI_ENTRY)
        self.check_symbol(node, value)

    visit_Constant = check_value

    def visit_BinOp(self, node: ast.BinOp | ast.JoinedStr) -> None:
        self.check_value(node)
        self.generic_visit(node)

    visit_JoinedStr = visit_BinOp

    def check_agent_mount(self, node: ast.Call, receiver: str) -> None:
        statement = self.parents.get(node)
        owner = self.parents.get(statement) if statement is not None else None
        if (receiver != 'runtime' or not isinstance(statement, ast.Expr)
                or not isinstance(owner, ast.FunctionDef) or owner.name != 'build_app'
                or len(node.args) > 1 or any(kw.arg is None for kw in node.keywords)):
            return
        family = self.name(argument(node, 0, 'family'))
        name = self.value(argument(node, len(node.args), 'name'))
        parent = argument(node, len(node.args), 'parent')
        site = tuple(self.scope), receiver
        if family == AGENT_APP and name == 'agent' and (parent is None or
                                                        isinstance(parent, ast.Constant) and parent.value is None):
            self.agent_roots.add(site)
        if family == TUI_APP and name == 'tui' and self.name(parent) == AGENT_APP:
            self.agent_tuis.add(site)

    def check_cli(self, node: ast.Call, *, default: str | None = None) -> None:
        receiver, _, operation = self.name(node.func).rpartition('.')
        if self.path == REGISTRATION and operation == 'add_family':
            self.check_agent_mount(node, receiver)
        if self.path.startswith(CLI) and operation in ('command', 'add_typer', 'add_command', 'add_family'):
            parent = self.name(argument(node, 2, 'parent')) or receiver
            if parent.rsplit('.', 1)[-1] == 'agent_app':
                target = argument(node, 0 if operation == 'command' else 1, 'name')
                name = self.value(target) if target is not None else default
                aliases = next((kw.value for kw in node.keywords if kw.arg == 'aliases'), None)
                retired_names = {'attach', 'detach'} & {name, *strings(self.value(aliases))}
                for retired_name in sorted(retired_names):
                    self.emit(node, f'legacy agent CLI registration {retired_name}', AGENT_ENTRY)
                if (target is not None or default is not None) and (not isinstance(name, str) or not name):
                    self.emit(node, 'unresolved agent CLI registration', 'register a literal command name')
        if ((operation == 'Option' and self.path.startswith(CLI + 'commands/agent/'))
                or (operation == 'add_argument' and self.path.startswith(CLI))):
            flags = set(strings(tuple(self.value(arg) for arg in node.args)))
            model_scope = '/model/' in self.path or any('model' in scope for scope in (*self.scope, receiver))
            forbidden = OLD_FLAGS | ({'--mode'} if model_scope else set())
            for flag in sorted(flags & forbidden):
                self.emit(node, f'legacy agent CLI option {flag}', AGENT_ENTRY)

    def argparse_group(self, parser: ast.AST | None, depth: int = 0) -> tuple[str, ...] | None:
        parser = self.dereference(parser)
        if not isinstance(parser, ast.Call) or depth > 12:
            return None
        name = self.name(parser.func).rsplit('.', 1)[-1]
        if name == 'ArgumentParser':
            return ()
        if isinstance(parser.func, ast.Attribute):
            group = self.argparse_group(parser.func.value, depth + 1)
            if name == 'add_subparsers':
                return group
            if name == 'add_parser':
                command = self.value(argument(parser, 0, 'name'))
                if isinstance(command, str):
                    return (*(group or ()), command)
        return None

    def request_index(self, call: str, operation: str, subscript: object) -> int | None:
        if operation in {'daemon_request', 'daemon_request_once'}:
            if self.path == ORGFS_IPC and call == 'daemon_request':
                return 1
            return REQUEST_CLIENTS.get(call)
        if operation in REQUEST_CALLS or operation.endswith('_request') or subscript == 'ipc':
            return int(operation == 'report' or call.rpartition('.')[0].endswith('REGISTRY') or subscript == 'ipc')
        return None

    def command_sink(self, node: ast.Call, call: str, subscript: object) -> bool:
        if call in COMMAND_SINKS:
            return True
        if self.path.startswith('contract/e2e/'):
            if call in {'cli.command', 'daemon.command', 'peer.command'}:
                return True
            if subscript == 'mobe' and isinstance(node.func, ast.Subscript) and dotted(node.func.value) == '_entry':
                return True
        if isinstance(node.func, ast.Attribute) and node.func.attr == 'invoke':
            receiver = self.dereference(node.func.value)
            return isinstance(receiver, ast.Call) and self.name(receiver.func) in CLI_RUNNERS
        return False

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Call) and self.name(node.func.func).endswith('.command'):
            handler = self.name(argument(node, 0, 'f')).rsplit('.', 1)[-1]
            self.check_cli(node.func, default=handler.replace('_', '-'))
        if not isinstance(self.parents.get(node), (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.check_cli(node)
        self.check_value(node)
        call = self.name(node.func)
        operation = call.rsplit('.', 1)[-1]
        subscript = self.value(node.func.slice) if isinstance(node.func, ast.Subscript) else None
        if operation in TERMINAL_ARGV_METHODS:
            argvs = (self.value(argument(node, 0, 'argv')),)
        elif self.command_sink(node, call, subscript):
            args = tuple(self.value(arg) for arg in node.args)
            argv_keyword = tuple(self.value(kw.value) for kw in node.keywords if kw.arg in {'argv', 'args', 'command'})
            argvs = (args, *(value for value in (*args, *argv_keyword) if isinstance(value, tuple)))
        elif self.path.startswith('contract/e2e/') and isinstance(node.func, ast.Attribute) and node.func.attr == 'command':
            args = tuple(self.value(arg) for arg in node.args)
            receiver = self.dereference(node.func.value)
            daemon = isinstance(receiver, ast.Call) and self.name(receiver.func) == '_daemon_runner.IsolatedDaemon'
            argvs = (args,) if daemon or args[:1] in (('agent',), ('mcp',)) else ()
        else:
            argvs = ()
        for argv in argvs:
            for problem, alternative in terminal_argv(argv):
                self.emit(node, problem, alternative)
        if operation == 'MethodSpec' or call == DECLARED_FACTORY:
            target = argument(node, 0, 'name')
            self.method_sites.append((node, target, self.name(target), '.'.join(self.scope) or '<module>',
                                      self.signatures[-1] if self.signatures else None))
        if call.isidentifier():
            self.local_calls[call].append(node)
        spec = self.dereference(argument(node, 0, 'spec')) if operation == 'BoundMethod' else None
        if isinstance(spec, (ast.Call, ast.BinOp, ast.JoinedStr)) and not (
            isinstance(spec, ast.Call) and self.name(spec.func).endswith('MethodSpec')
        ):
            self.emit(node, 'unresolved BoundMethod target', 'use an explicit request catalog declaration')
        if operation in {'dict', 'update', 'setdefault', '__setitem__', 'setenv', 'putenv'}:
            key = self.value(argument(node, 0, 'key'))
            if key == MEMBER_CONFIG or MEMBER_CONFIG in {kw.arg for kw in node.keywords}:
                self.emit(node, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
        if operation == 'add_parser':
            aliases = next((kw.value for kw in node.keywords if kw.arg == 'aliases'), None)
            names = set(strings((self.value(argument(node, 0, 'name')), self.value(aliases))))
            group = self.argparse_group(node.func.value) if isinstance(node.func, ast.Attribute) else None
            if self.path.startswith(CLI) and (group is None or group[-1:] == ('agent',)):
                for name in sorted(names & {'attach', 'detach'}):
                    self.emit(node, f'legacy CLI parser {name}', AGENT_ENTRY)
            for name in sorted(names & CLAUDE_COMMANDS):
                self.emit(node, f'legacy Claude parser {name}', 'agent-channel')
        index = self.request_index(call, operation, subscript)
        if index is not None:
            method = self.value(argument(node, index, 'method'))
            if isinstance(method, str):
                self.check_method(node, method)
                if method in REQUESTS:
                    payload = next((kw.value for kw in node.keywords if kw.arg == 'json'),
                                   argument(node, index + 1, 'params'))
                    self.check_payload(node, method, self.dereference(payload))
            if self.path == ROUTER and self.scope == ['_IpcDispatchMixin', 'handle'] and (
                dotted(node.func) == 'METHOD_REGISTRY.invoke' and isinstance(self.parents[node], ast.Return)
                and [dotted(arg) for arg in node.args[:3]] == ['self', 'method', 'params']
            ):
                self.live['catalog dispatch'] += 1
        self.generic_visit(node)
    def check_method(self, node: ast.AST, value: str) -> None:
        if value in RETIRED_METHODS:
            self.emit(node, f'retired RPC {value}', REQUEST_ENTRY)

    def visit_Return(self, node: ast.Return) -> None:
        value = self.value(node.value)
        if self.path == HISTORICAL_ARGV and self.scope == ['channel_spawn'] and isinstance(value, tuple):
            for item in value:
                for problem, alternative in terminal_argv(item):
                    self.emit(node, problem, alternative)
        self.generic_visit(node)
    def payload_fields(self, payload: ast.AST | None, depth: int = 0):
        if depth >= 12:
            return
        payload = self.dereference(payload)
        if isinstance(payload, ast.Dict):
            for key, value in zip(payload.keys, payload.values, strict=True):
                if key is None:
                    yield from self.payload_fields(value, depth + 1)
                else:
                    name = self.value(key)
                    if isinstance(name, str):
                        yield name, value
        elif isinstance(payload, ast.Call) and self.name(payload.func) in {'dict', 'builtins.dict'}:
            for mapping in payload.args:
                yield from self.payload_fields(mapping, depth + 1)
            for kw in payload.keywords:
                if kw.arg is None:
                    yield from self.payload_fields(kw.value, depth + 1)
                else:
                    yield kw.arg, kw.value

    def check_payload(self, call: ast.Call, method: str, payload: ast.AST | None) -> None:
        fields = dict(self.payload_fields(payload))
        if method == 'agent.model.configure':
            fields.update(self.payload_fields(fields.get('configuration')))
        for name in fields:
            if name in OLD_FIELDS:
                self.emit(call, f'legacy {method} parameter {name}', REQUEST_ENTRY)

    def visit_If(self, node: ast.If) -> None:
        if self.path == ROUTER and isinstance(node.test, ast.Compare) and not isinstance(node.body[-1], ast.Raise):
            operands = (node.test.left, *node.test.comparators)
            known = {'method', '_RESTORE_GATE_LIGHT_METHODS', 'METHOD_REGISTRY'}
            if any(dotted(item) == 'method' for item in operands):
                for target in operands:
                    value = self.value(target)
                    if value is None and dotted(target) not in known:
                        self.emit(node, 'unresolved direct IPC dispatch', 'use the request catalog')
                    for method in strings(value):
                        self.check_method(node, method)
        self.generic_visit(node)


def python_file(path: str, text: str, findings: list[Finding]) -> None:
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as error:
        findings.append(Finding(path, error.lineno or 1, f'cannot parse Python: {error.msg}', 'restore valid syntax'))
        return
    visitor = PythonSurface(path, tree, findings)
    check_entry_counts(path, visitor.live, findings)
    check_protected(path, visitor, findings)
    check_factories(visitor)
    for (source, owner), (_, allowed) in TRANSITIONS.items():
        if path != source:
            continue
        remaining = Counter(allowed)
        remaining.subtract({(digest, problem): count for (scope, digest, problem), count in visitor.consumed.items()
                            if scope == owner})
        missing = Counter()
        for (_, problem), count in (+remaining).items():
            missing[problem] += count
        if missing - Counter({problem: count for (scope, problem), count in visitor.rejected.items() if scope == owner}):
            findings.append(Finding(path, 1, f'unused compatibility allowance in {owner}',
                                    'remove the retired compatibility allowance'))
