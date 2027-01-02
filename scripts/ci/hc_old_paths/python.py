"""Find retired Python calls, registration and environment handling."""

from __future__ import annotations

import ast
import re
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .compatibility import TRANSITIONS
from .factories import DECLARED_FACTORY, check_factories
from .protected import check_protected
from .rules import (
    AGENT_ENTRY, CLAUDE_COMMANDS, CLI, CODEX_PREFIXES, MACHINE, MEMBER_CONFIG, OLD_FIELDS, OLD_FIXTURES,
    OLD_FLAGS, PI_ENTRY, PI_FILES, REGISTRATION, REGISTRY, REQUEST_CALLS, REQUEST_ENTRY, REQUESTS, RETIRED_METHODS,
    ROUTER, UNKNOWN_SPREAD, Finding, argument, check_entry_counts, dotted, expanded_args, fingerprint, literal,
    local_nodes, mobe_argv, strings, terminal_argv,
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
PROCESS_SINKS = {'subprocess.run', 'subprocess.Popen', 'subprocess.call',
                 'subprocess.check_call', 'subprocess.check_output'}
EXEC_SINKS = {'os.execv', 'os.execve', 'os.posix_spawn', 'os.posix_spawnp'}
TERMINAL_ARGV_METHODS = {'terminal_run', 'run_terminal'}
CLI_RUNNERS = {'typer.testing.CliRunner', 'click.testing.CliRunner'}
MOBE_CLI_APPS = {
    'mobe.cli.commands.common.root.app', 'mobe.cli.runtime.entry.app', 'mobe.cli.runtime.registration.build_app',
}
E2E_DAEMONS = {'_daemon_runner.IsolatedDaemon', '_service_grant_runtime.ServiceGrantDaemon'}
UNTYPED_E2E_COMMANDS = {
    ('contract/e2e/product/participants.py', 'start_worker', 'peer.command'),
    ('contract/e2e/product/suite_3179.py', 'start_profile', 'peer.command'),
    ('contract/e2e/run-group-members.py', 'start_agent', 'daemon.command'),
}
HISTORICAL_ARGV = 'contract/e2e/_upgrade_continuity/channel_probe.py'
AGENT_CLI = CLI + 'commands/agent/'
UNKNOWN_ITEM = ast.Name()


class Container:
    """Identity of a mutable value independently of its current contents."""

    def __init__(self, kind: type[ast.Tuple] | type[tuple] | type[MappingValue] | None):
        self.kind = kind


Reference = ast.AST | Container | None


@dataclass(frozen=True)
class MappingValue:
    fields: dict[str, Reference] = field(default_factory=dict)
    unknown_keys: bool = False
    optional_keys: frozenset[str] = frozenset()

    def overlay(self, incoming: MappingValue | None) -> MappingValue:
        obscured = incoming is None or incoming.unknown_keys
        fields = dict.fromkeys(self.fields) if obscured else self.fields.copy()
        optional = self.optional_keys
        if incoming is not None:
            for key in fields.keys() & incoming.optional_keys:
                fields[key] = None
            fields.update(incoming.fields)
            optional = (optional | incoming.optional_keys).difference(fields)
        return MappingValue(fields, self.unknown_keys or obscured, optional)

    def write(self, key: str, value: Reference, *, delete: bool = False) -> MappingValue:
        fields = self.fields.copy()
        if delete:
            fields.pop(key, None)
        else:
            fields[key] = value
        return MappingValue(fields, self.unknown_keys, self.optional_keys - {key})


Contents = tuple | MappingValue | None


def common_reference(left: Reference, right: Reference) -> Reference:
    if left is right or (isinstance(left, ast.Constant) and isinstance(right, ast.Constant)
                         and type(left.value) is type(right.value) and left.value == right.value):
        return left
    if isinstance(left, ast.Name) and isinstance(right, ast.Name) and left.id == right.id:
        return left
    return None


def common_contents(left: Contents, right: Contents, join_reference) -> Contents:
    if isinstance(left, MappingValue) and isinstance(right, MappingValue):
        fields = {key: join_reference(left.fields[key], right.fields[key]) for key in left.fields.keys() & right.fields.keys()}
        optional = left.optional_keys.union(right.optional_keys, left.fields, right.fields).difference(fields)
        return MappingValue(fields, left.unknown_keys or right.unknown_keys, optional)
    if isinstance(left, tuple) and isinstance(right, tuple):
        common = []
        for a, b in zip(left, right):
            if a is UNKNOWN_ITEM or b is UNKNOWN_ITEM:
                return (*common, UNKNOWN_ITEM)
            common.append(join_reference(a, b))
        return tuple(common) if len(left) == len(right) else (*common, UNKNOWN_ITEM)
    return None


class LiteralNames(dict[str, object]):
    """Resolve a binding only when the literal evaluator asks for it."""

    def __init__(self, surface: PythonSurface):
        super().__init__()
        self.surface = surface

    def get(self, key: str, default=None):
        for frame in reversed(self.surface.values):
            if key in frame:
                reference, value = frame[key]
                return self.surface.resolved(reference) if isinstance(reference, Container) else value
        return default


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
        self.values: list[dict[str, tuple[Reference, object]]] = [{}]
        self.aliases: dict[str, str] = {}
        self.origins: dict[ast.AST, Container] = {}
        self.contents: dict[Container, Contents] = {}
        self.possible_aliases: dict[Container, set[Container]] = {}
        self.classes: list[tuple[tuple[str, ...], dict[str, ast.AnnAssign]]] = []
        self.parsers: dict[ast.Call, tuple[str, ...] | None] = {}
        self.instances: dict[ast.AST, str] = {}
        self.parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        self.reported: set[tuple[int, str]] = set()
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = defaultdict(list)
        self.visit(tree)
        self.live['agent tui registration'] = len(self.agent_roots & self.agent_tuis)

    def value(self, node: ast.AST | None) -> object:
        if node is None or isinstance(node, ast.Constant):
            return node.value if node is not None else None
        if isinstance(node, ast.Subscript):
            return self.resolved(self.dereference(node))
        if isinstance(node, (ast.List, ast.Tuple)):
            return self.resolved(self.reference(node))
        if isinstance(node, ast.Call) and (not isinstance(node.func, ast.Attribute) or node.func.attr not in {'join', 'format'}):
            return None
        return literal(node, LiteralNames(self))

    def annotation_name(self, node: ast.AST | None) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.strip()
            if re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', text):
                first, sep, rest = text.partition('.')
                return self.aliases.get(first, first) + sep + rest
        return self.name(node)

    def name(self, node: ast.AST | None) -> str:
        name = dotted(node)
        first, sep, rest = name.partition('.')
        return self.aliases.get(first, first) + sep + rest

    def emit(self, node: ast.AST, problem: str, alternative: str, *, compatibility_key: str | None = None) -> None:
        owner = '.'.join(self.scope) or '<module>'
        match = compatibility_key if compatibility_key is not None else problem
        statement = node
        while not isinstance(statement, ast.stmt) and statement in self.parents:
            statement = self.parents[statement]
        local = (id(statement), match)
        if local in self.reported:
            return
        self.reported.add(local)
        digest = fingerprint(statement)
        key = owner, digest, match
        signature = self.signatures[-1] if self.signatures else None
        pinned_signature, allowed = TRANSITIONS.get((self.path, owner), (None, ()))
        if signature == pinned_signature and self.consumed[key] < allowed.count((digest, match)):
            self.consumed[key] += 1
            return
        self.rejected[owner, match] += 1
        self.findings.append(Finding(self.path, getattr(node, 'lineno', 1), problem, alternative))

    def instance_receiver(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
        positional = (*node.args.posonlyargs, *node.args.args)
        special = {'staticmethod', 'classmethod', 'builtins.staticmethod', 'builtins.classmethod'}
        return positional[0].arg if positional and not any(self.name(item) in special for item in node.decorator_list) else None

    def daemon_fields(self, body: list[ast.stmt]) -> dict[str, ast.AnnAssign]:
        if not self.path.startswith('contract/e2e/'):
            return {}
        annotations: dict[str, dict[str, ast.AnnAssign]] = defaultdict(dict)
        for statement in body:
            if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
                annotations[statement.target.id][self.annotation_name(statement.annotation)] = statement
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and (receiver := self.instance_receiver(statement)):
                for item in local_nodes(statement.body):
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Attribute) and dotted(item.target.value) == receiver:
                        annotations[item.target.attr][self.annotation_name(item.annotation)] = item
        fields = {}
        for name, types in annotations.items():
            if len(types) == 1 and (annotation := next(iter(types))) in E2E_DAEMONS:
                fields[name] = types[annotation]
                self.instances[types[annotation]] = annotation
        return fields

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.classes.append((tuple(self.scope), self.daemon_fields(node.body)))
        self.values.append({})
        aliases = self.aliases.copy()
        self.generic_visit(node)
        self.aliases = aliases
        self.values.pop()
        self.classes.pop()
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.functions['.'.join((*self.scope, node.name))].append(node)
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call):
                self.check_cli(decorator, default=node.name.replace('_', '-'))
        positional = (*node.args.posonlyargs, *node.args.args)
        parameters = (*positional, *node.args.kwonlyargs, node.args.vararg, node.args.kwarg)
        inputs: dict[str, tuple[Reference, object]] = {}
        if self.classes and tuple(self.scope) == self.classes[-1][0] and (receiver := self.instance_receiver(node)):
            inputs.update({f'{receiver}.{name}': (field, None) for name, field in self.classes[-1][1].items()})
        self.scope.append(node.name)
        self.signatures.append(fingerprint(node.args))
        for parameter in parameters:
            if parameter is not None:
                inputs[parameter.arg] = (parameter, None)
                self.instances[parameter] = self.annotation_name(parameter.annotation)
        outer = self.snapshot()
        self.aliases.update({name: name for name in inputs})
        self.values.append(inputs)
        self.generic_visit(node)
        self.restore(outer)
        self.signatures.pop()
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def dereference(self, target: Reference) -> Reference:
        if isinstance(target, (ast.Name, ast.Attribute)):
            name = dotted(target)
            return next((frame[name][0] for frame in reversed(self.values) if name in frame), None)
        if isinstance(target, ast.Subscript):
            base = self.reference(target.value)
            items = self.contents.get(base) if isinstance(base, Container) else None
            key = self.value(target.slice)
            if isinstance(items, MappingValue) and isinstance(key, str):
                return items.fields.get(key)
            if isinstance(items, tuple) and (index := self.sequence_index(items, key)) is not None:
                return items[index]
            return None
        if isinstance(target, ast.IfExp) and isinstance(condition := self.value(target.test), bool):
            return self.dereference(target.body if condition else target.orelse)
        if isinstance(target, ast.AST):
            origin = self.origins.get(target)
            if origin in self.contents:
                return origin
        return target

    @staticmethod
    def sequence_index(items: tuple, key: object) -> int | None:
        if type(key) is not int or not -len(items) <= key < len(items):
            return None
        if UNKNOWN_ITEM in items and (key < 0 or key >= items.index(UNKNOWN_ITEM)):
            return None
        return key % len(items)

    def reference(self, node: ast.AST | None) -> Reference:
        if isinstance(node, ast.IfExp) and isinstance(condition := self.value(node.test), bool):
            return self.reference(node.body if condition else node.orelse)
        origin = self.dereference(node)
        if isinstance(node, ast.Subscript):
            return origin
        if isinstance(origin, (Container, ast.Constant)) or isinstance(origin, ast.Name) and self.name(origin) in MOBE_CLI_APPS:
            return origin
        if isinstance(node, (ast.List, ast.Tuple)):
            return self.allocate(node, self.expand(node.elts))
        if isinstance(node, ast.Dict) or isinstance(node, ast.Call) and self.name(node.func) in {'dict', 'builtins.dict'}:
            return self.allocate(node, self.mapping_value(node))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.reference(node.left), self.reference(node.right)
            if isinstance(left, Container) and isinstance(right, Container) and left.kind is right.kind:
                first, second = self.contents[left], self.contents[right]
                if isinstance(first, tuple) and isinstance(second, tuple):
                    kind = ast.Tuple if left.kind is ast.Tuple else tuple
                    return self.allocate(node, first + second, kind=kind)
        name = self.name(node.func if isinstance(node, ast.Call) else node)
        if name in MOBE_CLI_APPS:
            return ast.Name(id=name)
        value = self.value(node)
        return ast.Constant(value) if value is not None else None

    def expand(self, nodes: list[ast.expr]) -> tuple:
        items = []
        for node in nodes:
            if isinstance(node, ast.Starred):
                reference = self.reference(node.value)
                contents = self.contents.get(reference) if isinstance(reference, Container) else None
                if isinstance(contents, tuple):
                    items.extend(contents)
                elif isinstance(reference, ast.Constant) and isinstance(reference.value, str):
                    items.extend(ast.Constant(char) for char in reference.value)
                else:
                    items.append(UNKNOWN_ITEM)
            else:
                items.append(self.reference(node))
        return tuple(items)

    def resolved(self, reference: Reference, depth: int = 0) -> object:
        if reference is UNKNOWN_ITEM:
            return UNKNOWN_SPREAD
        if isinstance(reference, ast.Constant):
            return reference.value
        if isinstance(reference, Container) and depth < 12:
            items = self.contents.get(reference)
            if isinstance(items, tuple):
                return tuple(self.resolved(item, depth + 1) for item in items)
        return None

    def allocate(self, node: ast.AST, contents: Contents, *, kind=None) -> Container:
        if kind is None:
            kind = ast.Tuple if isinstance(node, ast.Tuple) else tuple if isinstance(node, ast.List) else MappingValue
        origin = self.origins.setdefault(node, Container(kind))
        self.contents[origin] = contents
        return origin

    def state(self):
        return self.values, self.aliases, self.contents, self.possible_aliases

    def snapshot(self):
        return [frame.copy() for frame in self.values], self.aliases.copy(), self.contents.copy(), self.possible_aliases

    def restore(self, state) -> None:
        self.values, self.aliases, self.contents, self.possible_aliases = state

    def merge(self, other) -> None:
        values, aliases, contents, possible_aliases = other
        joined: dict[tuple[Reference, Reference], Container] = {}
        heap: dict[Container, Contents] = {}
        left_groups: dict[Container, set[Container]] = defaultdict(set)
        right_groups: dict[Container, set[Container]] = defaultdict(set)

        pending: list[tuple[Container, Reference, Reference]] = []

        def join(left: Reference, right: Reference) -> Reference:
            if not isinstance(left, Container) and not isinstance(right, Container):
                return common_reference(left, right)
            pair = (left, right)
            if pair in joined:
                return joined[pair]
            kinds = {value.kind for value in pair if isinstance(value, Container)}
            kind = kinds.pop() if len(kinds) == 1 else None
            origin = left if left is right and isinstance(left, Container) else Container(kind)
            joined[pair] = origin
            pending.append((origin, left, right))
            if isinstance(left, Container):
                left_groups[left].add(origin)
            if isinstance(right, Container):
                right_groups[right].add(origin)
            return origin

        for alternative, current in zip(values, self.values, strict=True):
            for name in alternative.keys() | current.keys():
                left, left_value = alternative.get(name, (None, None))
                right, right_value = current.get(name, (None, None))
                current[name] = (join(left, right), left_value if left_value == right_value else None)
        while pending:
            origin, left, right = pending.pop()
            left_value = contents.get(left) if isinstance(left, Container) else None
            right_value = self.contents.get(right) if isinstance(right, Container) else None
            heap[origin] = common_contents(left_value, right_value, join)
        self.aliases = {name: value for name, value in self.aliases.items() if aliases.get(name) == value}
        self.contents = heap
        right_aliases = self.possible_aliases
        self.possible_aliases = defaultdict(set)
        for groups, previous in ((left_groups, possible_aliases), (right_groups, right_aliases)):
            for reference, group in groups.items():
                related = group.union(*(groups.get(alias, ()) for alias in previous.get(reference, ())))
                for origin in group:
                    self.possible_aliases[origin].update(related - {origin})

    def mutate(self, origin: Reference, transform) -> None:
        if not isinstance(origin, Container):
            return
        self.contents[origin] = transform(self.contents.get(origin))
        for alias in self.possible_aliases.get(origin, ()):
            current = self.contents.get(alias)
            self.contents[alias] = common_contents(current, transform(current), common_reference)

    def write_subscript(self, target: ast.Subscript, value: ast.AST | None) -> None:
        key = self.value(target.slice)
        reference = self.reference(value)
        replacement = () if value is None else (reference,)

        def write(items: Contents) -> Contents:
            if isinstance(items, MappingValue):
                if not isinstance(key, str):
                    return MappingValue(unknown_keys=True) if value is None else items.overlay(None)
                return items.write(key, reference, delete=value is None)
            if isinstance(items, tuple) and (index := self.sequence_index(items, key)) is not None:
                return (*items[:index], *replacement, *items[index + 1:])
            return (None,) * len(items) if isinstance(items, tuple) and value is not None and not isinstance(target.slice, ast.Slice) else None

        self.mutate(self.dereference(target.value), write)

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
        if isinstance(target, ast.Subscript):
            if self.value(target.slice) == MEMBER_CONFIG:
                self.emit(target, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
            self.write_subscript(target, value)
        if isinstance(target, (ast.Name, ast.Attribute)) and (binding := dotted(target)):
            origin = self.dereference(value)
            self.values[-1][binding] = (origin, None if isinstance(origin, Container) else self.value(value))
            if isinstance(target, ast.Name):
                name = self.name(value)
                if isinstance(origin, ast.Call) and self.instances.get(origin) in MOBE_CLI_APPS:
                    name = self.instances[origin]
                self.aliases[binding] = name or binding

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for target in node.targets:
            self.remember(target, node.value)
    def visit_Dict(self, node: ast.Dict) -> None:
        if any(self.value(key) == MEMBER_CONFIG for key in node.keys):
            self.emit(node, f'retired Pi member config {MEMBER_CONFIG}', PI_ENTRY)
        self.generic_visit(node)
        self.allocate(node, self.mapping_value(node))

    def visit_List(self, node: ast.List) -> None:
        self.generic_visit(node)
        self.reference(node)

    visit_Tuple = visit_List

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        if node.value is not None:
            self.remember(node.target, node.value)
        annotation = self.annotation_name(node.annotation)
        if self.path.startswith('contract/e2e/') and annotation in E2E_DAEMONS and (name := dotted(node.target)):
            self.instances[node] = annotation
            self.values[-1][name] = (node, None)

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            self.remember(target, None)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.generic_visit(node)
        origin = self.dereference(node.target)
        expression = ast.BinOp(left=node.target, op=node.op, right=node.value)
        if isinstance(origin, Container) and origin.kind is not ast.Tuple:
            source = self.expand([ast.Starred(value=node.value)])
            if isinstance(node.op, ast.BitOr):
                self.update_mapping(origin, [node.value], [])
            else:
                self.mutate(origin, lambda items: (*items, *source) if isinstance(items, tuple)
                            and isinstance(node.op, ast.Add) else None)
        elif isinstance(node.target, ast.Subscript):
            self.write_subscript(node.target, expression)
        elif isinstance(node.target, (ast.Name, ast.Attribute)):
            self.reference(expression)
            self.remember(node.target, expression)

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            local = item.asname or item.name.partition('.')[0]
            self.values[-1][local] = (None, None)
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
            local = item.asname or item.name
            self.values[-1][local] = (None, None)
            self.aliases[local] = qualified
            if not OLD_FIXTURES.intersection(package.split('.')):
                self.check_symbol(node, qualified)

    def check_fixture(self, node: ast.AST, value: str) -> None:
        fixtures = OLD_FIXTURES.intersection(value.split('.'))
        if self.path.startswith('src/') and fixtures:
            rule = 'legacy harness fixture imported by production'
            self.emit(node, f'{rule}: {", ".join(sorted(fixtures))}', AGENT_ENTRY,
                      compatibility_key=f'{rule}: {value}')

    def check_symbol(self, node: ast.AST, value: str) -> None:
        name = value.rsplit('.', 1)[-1]
        self.check_fixture(node, value)
        if name == 'PI_HARNESS_ATTACH_EXTENSION':
            self.emit(node, 'retired Pi attach export PI_HARNESS_ATTACH_EXTENSION', PI_ENTRY)
        prefix = next((prefix for prefix in CODEX_PREFIXES if value == prefix or value.startswith(prefix + '.')), None)
        symbol = 'CodexInteractiveAppServer' if name == 'CodexInteractiveAppServer' else prefix
        if symbol is not None:
            rule = 'legacy Codex import/export'
            self.emit(node, f'{rule} {symbol}', 'the Codex terminal interface', compatibility_key=f'{rule} {value}')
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

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self.check_value(node)
        self.generic_visit(node)
        if isinstance(node.op, ast.Add):
            self.reference(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self.check_value(node)
        self.generic_visit(node)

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
        if self.path.startswith(CLI):
            group = self.argparse_group(node.func.value) if operation == 'add_argument' and isinstance(node.func, ast.Attribute) else None
            option = self.name(node.func) if self.path.startswith(AGENT_CLI) else ''
            if option in {'typer.Option', 'click.option'} or (group and group[0] == 'agent'):
                args = expanded_args(node.args, self.value)
                if option == 'typer.Option' and not self.annotated_option(node):
                    args = () if args[:1] == (UNKNOWN_SPREAD,) else args[1:]
                flags = {flag for flag in args if isinstance(flag, str)}
                if option in {'typer.Option', 'click.option'}:
                    declarations = (flag.partition(';' if flag.startswith('/') else '/') for flag in flags)
                    flags = {part for left, sep, right in declarations
                             for part in ((left.rstrip(), right.lstrip()) if sep else (left,))}
                model = self.path.startswith(AGENT_CLI + 'model/') or bool(group and group[1:2] == ('model',))
                for flag in sorted(flags & (OLD_FLAGS | ({'--mode'} if model else set()))):
                    self.emit(node, f'legacy agent CLI option {flag}', AGENT_ENTRY)

    def annotated_option(self, node: ast.Call) -> bool:
        metadata = self.parents.get(node)
        annotation = self.parents.get(metadata)
        return (isinstance(metadata, ast.Tuple) and node in metadata.elts[1:] and isinstance(annotation, ast.Subscript)
                and annotation.slice is metadata and self.name(annotation.value) in {'typing.Annotated', 'typing_extensions.Annotated'})

    def argparse_group(self, expression: ast.AST | None, depth: int = 0) -> tuple[str, ...] | None:
        parser = self.dereference(expression)
        if not isinstance(parser, ast.Call) or depth > 12:
            return None
        if parser in self.parsers:
            return self.parsers[parser]
        name = self.name(parser.func)
        if name == 'argparse.ArgumentParser':
            return ()
        if isinstance(parser.func, ast.Attribute):
            group = self.argparse_group(parser.func.value, depth + 1)
            if group is not None:
                if parser.func.attr in {'add_subparsers', 'add_argument_group', 'add_mutually_exclusive_group'}:
                    return group
                if parser.func.attr == 'add_parser':
                    command = self.value(argument(parser, 0, 'name'))
                    if isinstance(command, str):
                        return (*group, command)
        return None

    def request_index(self, call: str, operation: str, subscript: object) -> int | None:
        if operation in {'daemon_request', 'daemon_request_once'}:
            if self.path == ORGFS_IPC and call == 'daemon_request':
                return 1
            return REQUEST_CLIENTS.get(call)
        if operation in REQUEST_CALLS or operation.endswith('_request') or subscript == 'ipc':
            return int(operation == 'report' or call.rpartition('.')[0].endswith('REGISTRY') or subscript == 'ipc')
        return None

    def command_argv(self, node: ast.Call, call: str, subscript: object) -> object:
        operation = call.rsplit('.', 1)[-1]
        positional = self.expand(node.args)
        args = tuple(self.resolved(item) for item in positional)
        keywords = self.mapping_updates(MappingValue(), [], node.keywords)

        def actual(index: int, key: str, default: Reference = None) -> Reference:
            if UNKNOWN_ITEM in positional[:index + 1]:
                return None
            if index < len(positional):
                return positional[index]
            uncertain = keywords.unknown_keys or key in keywords.optional_keys
            return keywords.fields.get(key, None if uncertain else default)

        if operation in TERMINAL_ARGV_METHODS or call in {'terminal.run', 'terminal.spawn'}:
            return mobe_argv(self.resolved(actual(0, 'argv')))
        if call in PROCESS_SINKS:
            shell = actual(8, 'shell', ast.Constant(False))
            if not self.false_value(shell):
                return ()
            argv = self.resolved(actual(0, 'args'))
            executable = actual(2, 'executable', ast.Constant(None))
            if not isinstance(executable, ast.Constant) or executable.value is not None:
                return mobe_argv((self.resolved(executable), *argv[1:])) if isinstance(argv, tuple) else ()
            return mobe_argv(argv)
        if call in EXEC_SINKS:
            return mobe_argv((args[0], *args[1][1:])) if len(args) > 1 and isinstance(args[1], tuple) else ()
        if call == 'asyncio.create_subprocess_exec':
            return mobe_argv(args)
        if isinstance(node.func, ast.Attribute):
            receiver = self.dereference(node.func.value)
            owner = self.instances.get(receiver) if isinstance(receiver, ast.AST) else None
            if owner is None and isinstance(receiver, ast.Call):
                owner = self.name(receiver.func)
            if node.func.attr == 'invoke' and owner in CLI_RUNNERS:
                if self.name(actual(0, 'cli')) in MOBE_CLI_APPS:
                    return self.resolved(actual(1, 'args'))
            if self.path.startswith('contract/e2e/') and node.func.attr == 'command':
                site = (self.path, '.'.join(self.scope), call)
                if owner in E2E_DAEMONS or (isinstance(receiver, ast.arg) and site in UNTYPED_E2E_COMMANDS):
                    return args
        if self.path.startswith('contract/e2e/') and subscript == 'mobe' and isinstance(node.func, ast.Subscript):
            if dotted(node.func.value) == '_entry' and len(args) > 1:
                return args[1]
        return ()

    def false_value(self, reference: Reference) -> bool:
        if isinstance(reference, ast.Constant):
            return not reference.value
        if isinstance(reference, Container):
            contents = self.contents.get(reference)
            return contents == () or isinstance(contents, MappingValue) and not (
                contents.fields or contents.unknown_keys or contents.optional_keys
            )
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
        if (call in PROCESS_SINKS | EXEC_SINKS | {'asyncio.create_subprocess_exec', 'terminal.run', 'terminal.spawn'}
                or operation in TERMINAL_ARGV_METHODS | {'invoke', 'command'} or subscript == 'mobe'):
            for problem, alternative in terminal_argv(self.command_argv(node, call, subscript)):
                self.emit(node, problem, alternative)
        if call in CLI_RUNNERS | E2E_DAEMONS | MOBE_CLI_APPS:
            self.instances[node] = call
        if operation in {'ArgumentParser', 'add_parser', 'add_subparsers', 'add_argument_group', 'add_mutually_exclusive_group'}:
            self.parsers[node] = self.argparse_group(node)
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
            if self.path.startswith(CLI) and group == ('agent',):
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
                    self.check_payload(node, method, payload)
            if self.path == ROUTER and self.scope == ['_IpcDispatchMixin', 'handle'] and (
                dotted(node.func) == 'METHOD_REGISTRY.invoke' and isinstance(self.parents[node], ast.Return)
                and [dotted(arg) for arg in node.args[:3]] == ['self', 'method', 'params']
            ):
                self.live['catalog dispatch'] += 1
        self.generic_visit(node)
        if call in {'dict', 'builtins.dict'}:
            self.allocate(node, self.mapping_updates(MappingValue(), node.args, node.keywords))
        if isinstance(node.func, ast.Attribute):
            origin = self.dereference(node.func.value)
            if isinstance(origin, Container):
                self.mutate_call(origin, node, node.func.attr)

    def mutate_call(self, origin: Container, node: ast.Call, operation: str) -> None:
        if operation == 'update':
            self.update_mapping(origin, node.args, node.keywords)
        elif operation == 'clear' and not (node.args or node.keywords):
            self.mutate(origin, lambda items: MappingValue() if isinstance(items, MappingValue) or origin.kind is MappingValue else ())
        elif operation in {'append', 'extend', 'insert', 'pop', 'popitem', 'remove', 'reverse', 'sort',
                           'setdefault', '__setitem__', '__delitem__'}:
            arg = self.value(node.args[0]) if node.args else None
            reference = self.reference(node.args[1]) if len(node.args) > 1 else None

            def change(items: Contents) -> Contents:
                if isinstance(items, MappingValue):
                    if operation == 'popitem' or operation in {'pop', '__delitem__'} and not isinstance(arg, str):
                        return MappingValue(unknown_keys=True)
                    if isinstance(arg, str):
                        if operation in {'pop', '__delitem__', '__setitem__'}:
                            return items.write(arg, reference, delete=operation != '__setitem__')
                        if operation == 'setdefault' and arg not in items.fields:
                            uncertain = items.unknown_keys or arg in items.optional_keys
                            return items.write(arg, None if uncertain else reference)
                    elif operation == '__setitem__':
                        return items.overlay(None)
                    return items
                if isinstance(items, tuple):
                    if operation == 'append' and len(node.args) == 1:
                        return (*items, self.reference(node.args[0]))
                    if operation == 'extend' and len(node.args) == 1:
                        return (*items, *self.expand([ast.Starred(value=node.args[0])]))
                    if operation == 'reverse':
                        return items[::-1]
                return None

            self.mutate(origin, change)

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
    def mapping_value(self, payload: Reference, depth: int = 0) -> MappingValue | None:
        if depth >= 12:
            return None
        payload = self.dereference(payload)
        if isinstance(payload, Container):
            contents = self.contents.get(payload)
            return contents if isinstance(contents, MappingValue) else None
        if isinstance(payload, ast.Call) and self.name(payload.func) in {'dict', 'builtins.dict'}:
            return self.mapping_updates(MappingValue(), payload.args, payload.keywords, depth + 1)
        if isinstance(payload, ast.Dict):
            current = MappingValue()
            for key, value in zip(payload.keys, payload.values, strict=True):
                if key is None:
                    current = current.overlay(self.mapping_value(value, depth + 1))
                else:
                    name = self.value(key)
                    current = current.overlay(MappingValue({name: self.reference(value)}) if isinstance(name, str) else None)
            return current
        return None

    def mapping_pairs(self, source: ast.expr) -> MappingValue | None:
        reference = self.dereference(source)
        if isinstance(reference, (ast.List, ast.Tuple, ast.BinOp)):
            reference = self.reference(reference)
        pairs = self.contents.get(reference) if isinstance(reference, Container) else None
        if not isinstance(pairs, tuple):
            return None
        current = MappingValue()
        for pair in pairs:
            items = self.contents.get(pair) if isinstance(pair, Container) else None
            if not isinstance(items, tuple) or len(items) != 2 or UNKNOWN_ITEM in items:
                return None
            key, value = items
            name = self.resolved(key)
            current = current.overlay(MappingValue({name: value}) if isinstance(name, str) else None)
        return current

    def mapping_updates(self, current: MappingValue, positional: list[ast.expr], keywords: list[ast.keyword],
                        depth: int = 0) -> MappingValue:
        for source in positional:
            incoming = self.mapping_value(source, depth) or self.mapping_pairs(source)
            current = current.overlay(incoming)
        for kw in keywords:
            incoming = MappingValue({kw.arg: self.reference(kw.value)}) if kw.arg is not None else self.mapping_value(kw.value, depth)
            current = current.overlay(incoming)
        return current

    def update_mapping(self, origin: Container, positional: list[ast.expr], keywords: list[ast.keyword]) -> None:
        def write(items: Contents) -> Contents:
            if isinstance(items, MappingValue):
                return self.mapping_updates(items, positional, keywords)
            if items is None and origin.kind is MappingValue:
                return self.mapping_updates(MappingValue(unknown_keys=True), positional, keywords)
            return None

        self.mutate(origin, write)

    def check_payload(self, call: ast.Call, method: str, payload: ast.AST | None) -> None:
        mapping = self.mapping_value(payload)
        if mapping is None:
            return
        keys = set(mapping.fields)
        if method == 'agent.model.configure' and (config := self.mapping_value(mapping.fields.get('configuration'))) is not None:
            keys.update(config.fields)
        for name in sorted(keys & OLD_FIELDS):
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
        self.visit(node.test)
        condition = self.value(node.test)
        initial = self.snapshot()
        for statement in node.body:
            self.visit(statement)
        body = self.state()
        self.restore(initial)
        for statement in node.orelse:
            self.visit(statement)
        if condition is True:
            self.restore(body)
        elif condition is not False:
            self.merge(body)

    def visit_loop(self, node: ast.For | ast.AsyncFor | ast.While) -> None:
        if isinstance(node, ast.While):
            self.visit(node.test)
        else:
            self.visit(node.iter)
        initial = self.snapshot()
        if isinstance(node, (ast.For, ast.AsyncFor)):
            for target in ast.walk(node.target):
                if isinstance(target, ast.Name) and isinstance(target.ctx, ast.Store):
                    self.remember(target, None)
        for statement in node.body:
            self.visit(statement)
        self.merge(initial)
        before_else = self.snapshot()
        for statement in node.orelse:
            self.visit(statement)
        if node.orelse and any(isinstance(child, ast.Break) for statement in node.body for child in ast.walk(statement)):
            self.merge(before_else)

    visit_For = visit_AsyncFor = visit_While = visit_loop


def parse_python(path: str, text: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        return ast.parse(text, filename=path)


def python_file(path: str, text: str, findings: list[Finding]) -> None:
    try:
        tree = parse_python(path, text)
    except SyntaxError as error:
        findings.append(Finding(path, error.lineno or 1, 'cannot parse Python', 'restore valid syntax'))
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
