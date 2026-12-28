# Decision record (file header; no inline comments by repository rule):
# - Core restructure step 0 (2026-12-03): the readers of the source AST that
#   the gate's Audit carried as methods moved here, unchanged, so the gate
#   entry file stays under its line budget. They moved with `self` renamed to
#   `audit` and calls between them made direct; nothing else was rewritten.
#   Their decisions (what a supported lazy facade may look like, which
#   reflective calls are resolved, that an unresolved one is a review lead)
#   stay with the gate, which imports this module as `astread` because its own
#   public `scan()` owns the name `scan`.
# - They read the audit the gate built (its root, the parent map and the
#   bindings of one source) and report only through its outlets: `edge`,
#   `error`, the `unknown` list and the covered-call counters. The single
#   write is the memo `type_checking` keeps per module (which names stand for
#   `TYPE_CHECKING` and for the `typing` module); it caches, it decides nothing.
# - The module-name and AST-node helpers (`module_name`, `internal`, `digest`,
#   `literal_strings`, `is_name`, `assigned_names`) are defined here once and
#   imported back by the gate, which still exposes them under those names.
# - `module_level` and `deferred` walk the same parent chain and differ only in
#   what counts as "inside" (a class body is module level for bindings, not
#   for an import). They are kept apart on purpose: merging them would be a
#   rewrite of two long-standing readers, not a move.
# - Reconciliation with #112: a fixed literal import in a lazy facade is
#   provable when every validated export points to that same module.
"""AST readers of the boundary gate: imports, lazy facade shape, node positions, paths.

Loaded by path next to ``check_module_boundaries.py`` (the ``scripts/`` tree
is not a package). Every reader takes the ``Audit`` it reads as its first
argument and is otherwise the method it replaces. In file order:

``digest(data)`` / ``internal(module)`` / ``module_name(relative)`` /
``literal_strings(node)`` / ``is_name(node, name)`` / ``assigned_names(node)``
-> the shared module-name and AST-node helpers;
``type_checking(audit, source, node)`` -> True under `if TYPE_CHECKING`;
``module_level(audit, source, node)`` -> True at module level outside `TYPE_CHECKING`;
``deferred(audit, source, node)`` -> True inside a function or lambda body;
``lazy_call_shape(tree, table, table_name, provider_modules)`` -> the reflective call of a supported facade, else None;
``dynamic_imports(audit, source)`` -> None (records edges and unknown calls);
``literal_source_path(audit, source, node, seen=())`` -> the path a literal expression names, else None.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import hashlib
import importlib.util
from pathlib import Path


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def under(module: str, prefix: str) -> bool:
    """True when ``module`` is ``prefix`` or lies below it, compared by name segment."""

    return module == prefix or module.startswith(prefix + ".")


def ancestors(module: str) -> list[str]:
    """The packages above ``module``, nearest first."""

    parts = module.split(".")
    return [".".join(parts[:index]) for index in range(1, len(parts))]


def version_metadata(audit, target: str, symbol: str | None) -> bool:
    return target == "mobe" and symbol == "__version__" and "__version__" in audit.bindings.get("mobe", {})


def internal(module: str) -> bool:
    return module == "mobe" or module.startswith("mobe.")

def module_name(relative: str) -> str:
    parts = relative.removeprefix("src/").removesuffix(".py").split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)

def literal_strings(node: ast.AST) -> list[str] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    if all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.elts):
        return [item.value for item in node.elts]
    return None

def is_name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def is_docstring(node: ast.AST) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)

def assigned_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [name for item in node.elts for name in assigned_names(item)]
    return []

def type_checking(audit, source, node: ast.AST) -> bool:
    if source.module not in audit.tc_bindings:
        names, modules = {"TYPE_CHECKING"}, {"typing"}
        for item in ast.walk(source.tree):
            if isinstance(item, ast.ImportFrom) and item.module == "typing":
                names.update(alias.asname or alias.name for alias in item.names if alias.name == "TYPE_CHECKING")
            elif isinstance(item, ast.Import):
                modules.update(alias.asname or alias.name for alias in item.names if alias.name == "typing")
        audit.tc_bindings[source.module] = names, modules
    names, modules = audit.tc_bindings[source.module]
    current = node
    while id(current) in audit.parents[source.module]:
        parent = audit.parents[source.module][id(current)]
        if isinstance(parent, ast.If) and current in parent.body:
            test = parent.test
            if (isinstance(test, ast.Name) and test.id in names) or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING" and isinstance(test.value, ast.Name) and test.value.id in modules):
                return True
        current = parent
    return False

def module_level(audit, source, node: ast.AST) -> bool:
    current = node
    while id(current) in audit.parents[source.module]:
        current = audit.parents[source.module][id(current)]
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return False
    return not type_checking(audit, source, node)

def deferred(audit, source, node: ast.AST) -> bool:
    current = node
    while id(current) in audit.parents[source.module]:
        current = audit.parents[source.module][id(current)]
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return True
    return False

def assignments_to(tree: ast.Module, name: str) -> list[ast.Assign | ast.AnnAssign]:
    return [
        node for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
            is_name(target, name) for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        )
    ]


def declares_exports(tree: ast.Module) -> bool:
    return bool(assignments_to(tree, "__all__")) or any(
        isinstance(node, ast.ImportFrom) and any(alias.name == "__all__" for alias in node.names)
        for node in tree.body
    )


CLI_ENTRY_GETTER = ast.parse('''
if name != "main":
    raise AttributeError(name)
from .runtime.entry import main
return main
''').body


def cli_entry_provider(tree: ast.Module) -> dict:
    getters = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "__getattr__"]
    if len(getters) == 1:
        getter = getters[0]
        args = getter.args
        if [arg.arg for arg in args.args] != ["name"] or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or args.defaults:
            return {}
        if not getter.decorator_list and [ast.dump(node) for node in getter.body] == [ast.dump(node) for node in CLI_ENTRY_GETTER]:
            return {"main": {"module": "mobe.cli.runtime.entry", "symbol": "main"}}
    return {}


def lazy_call_shape(tree: ast.Module, table: ast.Dict, table_name: str, provider_modules: set[str]) -> ast.Call | None:
    """Prove that a lazy getter loads the declared providers."""
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "__getattr__"]
    if len(functions) != 1:
        return None
    function = functions[0]
    if len(function.args.args) != 1 or function.args.posonlyargs or function.args.kwonlyargs or function.args.vararg or function.args.kwarg:
        return None
    public_name = function.args.args[0].arg
    body = list(function.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body.pop(0)
    if not body or not isinstance(body[0], ast.Try):
        return None
    guard = body.pop(0)
    if len(guard.body) != 1 or len(guard.handlers) != 1 or guard.orelse or guard.finalbody:
        return None
    lookup, handler = guard.body[0], guard.handlers[0]
    if not isinstance(lookup, ast.Assign) or len(lookup.targets) != 1 or not isinstance(lookup.value, ast.Subscript) or not is_name(lookup.value.value, table_name) or not is_name(lookup.value.slice, public_name):
        return None
    if not is_name(handler.type, "KeyError") or len(handler.body) != 1 or not isinstance(handler.body[0], ast.Raise) or not isinstance(handler.body[0].exc, ast.Call) or not is_name(handler.body[0].exc.func, "AttributeError"):
        return None
    targets = assigned_names(lookup.targets[0])
    pair_values = all(isinstance(value, (ast.Tuple, ast.List)) for value in table.values)
    if len(targets) != (2 if pair_values else 1):
        return None
    module_var, symbol_var = targets[0], targets[1] if pair_values else public_name
    if len(set([public_name, *targets])) != len(targets) + 1:
        return None
    reflect_names = {alias.asname or alias.name for item in tree.body if isinstance(item, ast.ImportFrom) and item.module == "importlib" for alias in item.names if alias.name == "import_module"}
    if body and isinstance(body[0], ast.ImportFrom) and body[0].module == "importlib" and len(body[0].names) == 1 and body[0].names[0].name == "import_module":
        reflect_names = {body.pop(0).names[0].asname or "import_module"}
    if not body or not isinstance(body[0], ast.Assign) or len(body[0].targets) != 1 or not isinstance(body[0].targets[0], ast.Name):
        return None
    assignment = body.pop(0)
    value = assignment.value
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in reflect_names:
        dynamic = value
        provider_var = assignment.targets[0].id
        if not pair_values or not body or not isinstance(body[0], ast.Assign) or len(body[0].targets) != 1 or not isinstance(body[0].targets[0], ast.Name):
            return None
        assignment = body.pop(0)
        selected = assignment.value
        if not isinstance(selected, ast.IfExp) or not isinstance(selected.test, ast.Compare) or not is_name(selected.test.left, symbol_var) or len(selected.test.ops) != 1 or not isinstance(selected.test.ops[0], ast.Is) or len(selected.test.comparators) != 1 or not isinstance(selected.test.comparators[0], ast.Constant) or selected.test.comparators[0].value is not None or not is_name(selected.body, provider_var):
            return None
        access = selected.orelse
        if not isinstance(access, ast.Call) or not is_name(access.func, "getattr") or len(access.args) != 2 or access.keywords or not is_name(access.args[0], provider_var) or not is_name(access.args[1], symbol_var):
            return None
    else:
        if pair_values and any(isinstance(value.elts[1], ast.Constant) and value.elts[1].value is None for value in table.values):
            return None
        if not isinstance(value, ast.Call) or not is_name(value.func, "getattr") or len(value.args) != 2 or value.keywords or not is_name(value.args[1], symbol_var):
            return None
        dynamic = value.args[0]
    if not isinstance(dynamic, ast.Call) or not isinstance(dynamic.func, ast.Name) or dynamic.func.id not in reflect_names or len(dynamic.args) != 1 or dynamic.keywords:
        return None
    target = dynamic.args[0]
    if not is_name(target, module_var):
        if not isinstance(target, ast.Constant) or not isinstance(target.value, str) or provider_modules != {target.value}:
            return None
    result_var = assignment.targets[0].id
    if body and isinstance(body[0], ast.Assign):
        cache = body.pop(0)
        if len(cache.targets) != 1 or not isinstance(cache.targets[0], ast.Subscript) or not isinstance(cache.targets[0].value, ast.Call) or not is_name(cache.targets[0].value.func, "globals") or cache.targets[0].value.args or cache.targets[0].value.keywords or not is_name(cache.targets[0].slice, public_name) or not is_name(cache.value, result_var):
            return None
    if len(body) != 1 or not isinstance(body[0], ast.Return) or not is_name(body[0].value, result_var):
        return None
    return dynamic

def dynamic_imports(audit, source):
    names, modules = {"__import__": "__import__"}, {}
    for node in ast.walk(source.tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in {"importlib", "builtins", "runpy"}:
                    modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in {"importlib", "builtins", "runpy"}:
            for alias in node.names:
                if alias.name in {"import_module", "__import__", "run_module", "run_path"}:
                    names[alias.asname or alias.name] = alias.name
    for node in ast.walk(source.tree):
        if not isinstance(node, ast.Call):
            continue
        callable_name = names.get(node.func.id) if isinstance(node.func, ast.Name) else None
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id in modules:
            owner = modules[node.func.value.id]
            if (owner == "importlib" and node.func.attr == "import_module") or (owner == "builtins" and node.func.attr == "__import__") or (owner == "runpy" and node.func.attr in {"run_module", "run_path"}):
                callable_name = node.func.attr
        if callable_name is None:
            continue
        if (source.module, id(node)) in audit.managed_calls:
            audit.dynamic_covered += 1
            continue
        first = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg in {"name", "mod_name"}), None)
        target = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None
        if target and target.startswith(".") and callable_name == "import_module":
            package = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "package"), None)
            package_name = source.package if is_name(package, "__package__") else package.value if isinstance(package, ast.Constant) and isinstance(package.value, str) else None
            try:
                target = importlib.util.resolve_name(target, package_name) if package_name else None
            except (ImportError, ValueError):
                target = None
        if callable_name == "run_path":
            path = literal_source_path(audit, source, first)
            if path is not None and path.is_relative_to(audit.root / "src/mobe"):
                audit.dynamic_covered += 1
                audit.edge(source, node, module_name(path.relative_to(audit.root).as_posix()), None, "dynamic-source-path")
                continue
        if target is None or callable_name == "run_path":
            audit.unknown.append({**audit.location(source, node), "kind": "unresolved-dynamic-call", "callable": callable_name,
                "callSha256": digest(ast.dump(node, include_attributes=False).encode()),
                "detail": "possible internal runtime import requires callsite review; no dynamic-call waiver"})
        else:
            audit.dynamic_covered += 1
            audit.edge(source, node, target, None, "dynamic")
            if callable_name == "__import__" and internal(target):
                fromlist = node.args[3] if len(node.args) > 3 else next((k.value for k in node.keywords if k.arg == "fromlist"), None)
                if fromlist is not None:
                    members = literal_strings(fromlist)
                    if members is None:
                        audit.unknown.append({**audit.location(source, node), "kind": "unresolved-dynamic-fromlist", "callable": callable_name,
                            "callSha256": digest(ast.dump(node, include_attributes=False).encode()), "detail": "computed fromlist can select internal child modules"})
                    else:
                        for member in members:
                            if member == "*":
                                audit.error("star-import", source, node, target=target)
                                continue
                            child = f"{target}.{member}"
                            audit.edge(source, node, child if child in audit.modules else target, None if child in audit.modules else member, "dynamic-fromlist")

def literal_source_path(audit, source, node: ast.AST | None, seen: tuple = ()) -> Path | None:
    """Only __file__ + pathlib parent/with_name/literal joins; no runtime IO."""
    if is_name(node, "__file__"):
        return audit.root / source.path
    if isinstance(node, ast.Name) and node.id not in seen:
        scope = node
        while id(scope) in audit.parents[source.module]:
            scope = audit.parents[source.module][id(scope)]
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                parameters = scope.args.posonlyargs + scope.args.args + scope.args.kwonlyargs
                if any(argument.arg == node.id for argument in parameters) or any(isinstance(item, ast.Name) and item.id == node.id and isinstance(item.ctx, ast.Store) for item in ast.walk(scope)):
                    return None
        values = [item.value for item in source.tree.body if isinstance(item, ast.Assign) and len(item.targets) == 1 and is_name(item.targets[0], node.id)]
        if len(values) == 1:
            return literal_source_path(audit, source, values[0], (*seen, node.id))
    if isinstance(node, ast.Call) and not node.keywords:
        path_names = {alias.asname or alias.name for item in source.tree.body if isinstance(item, ast.ImportFrom) and item.module == "pathlib" for alias in item.names if alias.name == "Path"}
        if isinstance(node.func, ast.Name) and node.func.id in path_names | {"str"} and len(node.args) == 1:
            return literal_source_path(audit, source, node.args[0], seen)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "with_name" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            base = literal_source_path(audit, source, node.func.value, seen)
            if base is not None:
                try:
                    return base.with_name(node.args[0].value)
                except ValueError:
                    return None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = literal_source_path(audit, source, node.value, seen)
        return base.parent if base is not None else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant) and isinstance(node.right.value, str):
        base = literal_source_path(audit, source, node.left, seen)
        return (base / node.right.value).resolve() if base is not None else None
    return None


HARNESS_REASONS = {
    'A11-M': 'persistent Magpie configuration or proxy mutation',
    'A11-D': 'new native directory mapping or runtime environment injection',
    'A11-P': 'new managed process control or carrier mechanism outside hc',
}
_NATIVE_ENV = {'CLAUDE_CONFIG_DIR', 'PI_CODING_AGENT_DIR', 'CODEX_HOME'}
_RUNTIME_ENV = _NATIVE_ENV | {
    'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_MODEL',
    'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'CODEX_API_KEY', 'GEMINI_API_KEY', 'MAGPIE_API_KEY',
    'ANTHROPIC_SMALL_FAST_MODEL', 'CLAUDE_CODE_SUBAGENT_MODEL', 'CLAUDE_CODE_OAUTH_TOKEN',
    'ANTHROPIC_DEFAULT_FABLE_MODEL', 'ANTHROPIC_DEFAULT_OPUS_MODEL', 'ANTHROPIC_DEFAULT_SONNET_MODEL',
    'ANTHROPIC_DEFAULT_HAIKU_MODEL',
}
_PROGRAMS = {'claude', 'codex', 'pi', 'agy', 'kimi', 'gemini', 'opencode'}
_CARRIERS = {
    'MemberCarrierReports', 'InteractiveCarrierRuntime', 'create_member_carrier', 'TerminalPair',
    'launch_pair', 'observe_pair', '_DaemonCarrier', 'ClaudeAgentSdkProcess', 'CodexAppServerProcess',
    'PiRpcProcess', 'AgyAcpProcess', 'IsolatedAgentSdkClient', 'create_claude_sdk_client',
    '_make_agent_sdk_process', '_make_codex_process', '_make_pi_process', '_make_agy_process',
}


@dataclass(frozen=True)
class _Value:
    """Bound at assignment time. Keep names separate from strings, and never evaluate source."""

    name: str = ''
    text: str = '?'
    words: tuple[str, ...] | None = None
    fields: frozenset[str] = frozenset()
    native_keys: frozenset[str] = frozenset()


def _executable(word):
    return word.replace('\\', '/').rsplit('/', 1)[-1].lower().removesuffix('.exe').removesuffix('.cmd')


def _carrier(target):
    return internal(target) and (target.rsplit('.', 1)[-1] in _CARRIERS or (
        '.harness.' in target and 'carrier' in target.split('.')
    ) or under(target, 'mobe.core.app.terminals.supervisor.pair') or under(target, 'mobe.core.app.terminals.carrier'))


class HarnessSites(ast.NodeVisitor):
    """A11 compares individual operations. Only the caller knows the event SHA and allowances."""

    def __init__(self, source):
        self.package = source.package
        self.magpie = '.provider.magpie.' in source.module + '.'
        self.managed = any(part in source.module + '.' for part in (
            '.adapters.harness.', '.runtime.harness.', '.app.terminals.', '.runtime.agent.',
            '.cells.kinds.agent.runtime.',
        )) and '.python_worker.' not in source.module + '.'
        self.probe = '.readiness_checks.' in source.module or source.module.endswith('.harness.probe')
        self.supervisor = source.module.endswith('.terminals.supervisor.supervisor')
        self.adapter = '.adapters.harness.' in source.module
        self.carrier = _carrier(source.module)
        self.scope = ()
        self.bindings = {}
        self.values = {}
        self.sites = []
        self.visit(source.tree)

    def record(self, rule, node, operation, *parts):
        """Line numbers and business cwd are display/context only. Never export the comparison key."""
        if not parts and isinstance(node, ast.Call):
            parts = (node.func, *node.args, *(kw for kw in node.keywords if kw.arg != 'cwd'))
        key = [self.scope, operation]
        for part in parts:
            if part is not None:
                key.append(ast.dump(part))
                key.extend(self.bindings[n.id] for n in ast.walk(part)
                           if isinstance(n, ast.Name) and n.id in self.bindings)
        self.sites.append((rule, tuple(key), node.lineno))

    def visit_FunctionDef(self, node):
        outer = self.bindings
        self.bindings = outer.copy()
        self.scope += (node.name,)
        if self.carrier or (self.managed and node.name in _CARRIERS):
            self.record('A11-P', node, type(node).__name__)
        if not isinstance(node, ast.ClassDef):
            args = node.args
            positional = args.posonlyargs + args.args
            defaults = dict(zip(reversed(positional), reversed(args.defaults)))
            defaults.update(zip(args.kwonlyargs, args.kw_defaults))
            resolved = {arg.arg: self.value(expr) for arg, expr in defaults.items() if expr is not None}
            for arg in ast.iter_child_nodes(args):
                if isinstance(arg, ast.arg):
                    self.bindings.pop(arg.arg, None)
            self.bindings.update((name, value) for name, value in resolved.items() if value != _Value())
        self.generic_visit(node)
        self.scope = self.scope[:-1]
        self.bindings = outer
        outer.pop(node.name, None)

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def absolute(self, module, package=None):
        if module.startswith('.'):
            try:
                return importlib.util.resolve_name(module, package or self.package)
            except (ImportError, ValueError):
                return ''
        return module

    def imported(self, node, leaf):
        options = {kw.arg: kw.value for kw in node.keywords}
        first = node.args[0] if node.args else options.get('name', options.get('mod_name'))
        target = self.value(first).text
        if leaf == 'import_module' and target.startswith('.'):
            package = node.args[1] if len(node.args) > 1 else options.get('package')
            target = self.absolute(target, self.package if is_name(package, '__package__') else self.value(package).text)
        return target

    def visit_Import(self, node):
        prefix = ''
        if isinstance(node, ast.ImportFrom):
            prefix = self.absolute('.' * node.level + (node.module or '')) + '.'
        for alias in node.names:
            target = prefix + alias.name
            local = alias.asname or alias.name.split('.')[0]
            self.bindings[local] = _Value(name=target if prefix or alias.asname else local)
            if _carrier(target):
                self.record('A11-P', node, 'import ' + target)

    visit_ImportFrom = visit_Import

    def words(self, nodes):
        result = []
        for node in nodes:
            if isinstance(node, ast.Starred):
                result.extend(self.value(node.value).words or ('?',))
            else:
                result.append(self.value(node).text)
            if len(result) > 512:
                raise ValueError('argument expansion limit')
        return tuple(result)

    def value(self, node):
        if node not in self.values:
            value = self.resolve(node)
            if len(value.text) > 65536 or len(value.name) > 65536:
                raise ValueError('expression expansion limit')
            self.values[node] = value
        return self.values[node]

    def resolve(self, node):
        """Resolve simple local expressions. Unknown components preserve surrounding path segments."""
        if isinstance(node, ast.Name):
            return self.bindings.get(node.id, _Value(name=node.id))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return _Value(text=node.value)
        if isinstance(node, ast.Attribute):
            owner = self.value(node.value)
            return _Value(name=f'{owner.name}.{node.attr}', text=owner.text)
        if isinstance(node, (ast.Tuple, ast.List)):
            return _Value(words=self.words(node.elts))
        if isinstance(node, ast.Dict):
            fields, keys = set(), set()
            for key, item in zip(node.keys, node.values):
                value = self.value(item)
                fields.update(value.fields)
                if key is not None:
                    fields.add(self.value(key).text)
                if value.text in _RUNTIME_ENV:
                    keys.add(value.text)
            return _Value(fields=frozenset(fields), native_keys=frozenset(keys))
        if isinstance(node, ast.Subscript):
            if self.value(node.slice).text in _NATIVE_ENV:
                return _Value(text='<native>')
            return _Value(native_keys=self.value(node.value).native_keys)
        if isinstance(node, ast.JoinedStr):
            return _Value(text=''.join(self.value(v.value if isinstance(v, ast.FormattedValue) else v).text
                                       for v in node.values))
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            left, right = self.value(node.left), self.value(node.right)
            if left.words is not None and right.words is not None:
                if len(left.words) + len(right.words) > 512:
                    raise ValueError('argument expansion limit')
                return _Value(words=left.words + right.words)
            return _Value(text=left.text + ('/' if isinstance(node.op, ast.Div) else '') + right.text)
        if isinstance(node, ast.Call):
            func = self.value(node.func)
            leaf = func.name.split('.')[-1]
            if leaf in {'get', 'getenv'} and node.args and self.value(node.args[0]).text in _NATIVE_ENV:
                return _Value(text='<native>')
            if leaf == 'get' and isinstance(node.func, ast.Attribute):
                return _Value(native_keys=self.value(node.func.value).native_keys)
            if leaf in {'Path', 'PurePath', 'str', 'joinpath'} or func.name == 'os.path.join':
                prefix = (func.text,) if leaf == 'joinpath' else ()
                return _Value(text='/'.join(prefix + self.words(node.args)))
            if leaf in {'resolve', 'expanduser', 'absolute'}:
                return _Value(text=func.text)
            if leaf == 'secure_private_directory' and node.args:
                return self.value(node.args[0])
            if leaf in {'execution_directory', 'binding_directory', 'claude_session_target_in_session_root'}:
                return _Value(text='<native>')
            if leaf in {'list', 'tuple'} and node.args:
                return _Value(words=self.value(node.args[0]).words)
            if leaf == 'dict':
                return _Value(fields=frozenset(kw.arg for kw in node.keywords if kw.arg))
            if leaf in {'import_module', '__import__'}:
                return _Value(name=self.imported(node, leaf))
            if leaf in {'ManagementSession', 'Management', 'OwnedProcessGroup'}:
                return _Value(name=func.name)
        return _Value()

    def visit_Assign(self, node):
        if node.value is None:
            return self.generic_visit(node)
        self.visit(node.value)
        value = self.value(node.value)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if isinstance(node.value, (ast.BinOp, ast.JoinedStr, ast.Call)) and 'model-launch' in value.text.split('/'):
            self.record('A11-D', node, 'model directory', *targets, node.value)
        for target in targets:
            self.visit(target)
            if isinstance(target, ast.Name):
                self.bindings[target.id] = value
            elif isinstance(target, ast.Subscript):
                key = self.value(target.slice)
                if key.text in _RUNTIME_ENV or key.native_keys:
                    self.record('A11-D', node, 'environment assignment', target, node.value)
            if self.carrier and isinstance(target, ast.Attribute) and 'state' in target.attr.lower():
                self.record('A11-P', node, 'carrier state', target, node.value)
        if isinstance(node, ast.AnnAssign):
            self.visit(node.annotation)

    visit_AnnAssign = visit_NamedExpr = visit_Assign

    def visit_Dict(self, node):
        for key, item in zip(node.keys, node.values):
            if key is not None and self.value(key).text in _RUNTIME_ENV:
                self.record('A11-D', node, 'environment entry', key, item)
        self.generic_visit(node)

    def visit_DictComp(self, node):
        for gen in node.generators:
            if isinstance(gen.target, ast.Name) and is_name(node.key, gen.target.id):
                if _RUNTIME_ENV.intersection(self.value(gen.iter).words or ()):
                    self.record('A11-D', node, 'environment selection', node)
        self.generic_visit(node)

    def visit_Call(self, node):
        func = self.value(node.func)
        owner, _, leaf = func.name.rpartition('.')
        if leaf in {'import_module', '__import__', 'run_module'}:
            target = self.imported(node, leaf)
            members = ()
            if leaf == '__import__':
                fromlist = node.args[3] if len(node.args) > 3 else next(
                    (kw.value for kw in node.keywords if kw.arg == 'fromlist'), None)
                members = self.value(fromlist).words or ()
            if _carrier(target) or any(_carrier(f'{target}.{member}') for member in members):
                self.record('A11-P', node, 'dynamic carrier import')
        if leaf in _CARRIERS or (self.carrier and leaf in {
            '_recover', '_log_transition', 'transition', '_publish', '_fetched', '_turn_started', '_final',
            '_deferred', '_settled', '_kept', '_status_unknown', 'delete_in_state', 'submit', 'recover',
        }):
            self.record('A11-P', node, 'carrier or process factory')
        if self.managed and (leaf in {
            'process_birth_identity', 'probe_process_group_or_pid', 'kill_leaderless_process_group',
            'OwnedProcessGroup', 'openpty', 'forkpty', 'setsid', 'killpg', 'getpgid', 'setpgid',
        } or func.name in {'os.kill', 'os.fork', 'pty.fork'} or (
            leaf in {'terminate', 'kill', 'send_signal', 'poll', 'wait', 'is_alive'}
            and any(token in owner.lower() for token in ('proc', 'child', 'group', 'worker', 'popen'))
        )):
            self.record('A11-P', node, 'process supervision')
        if leaf in {'execution_directory', 'binding_directory', 'answer_first_run', '_ensure_session_link',
                    'prepare_codex_runtime_roots', 'prepare_codex_runtime_context', 'prepare_claude_runtime_context',
                    '_prepare_legacy_session_root', 'claude_session_target_in_session_root'} or (
            leaf in {'gateway_environment', 'gateway_home', 'gateway_roots'} and '.adapters.harness.' in owner
        ) or (
            leaf == 'write_settings' and (self.managed or '.runtime.ports.' in owner)
        ):
            self.record('A11-D', node, 'native projection')
        if leaf in {'update', 'dict', 'setdefault', '__setitem__', 'putenv', 'unsetenv'}:
            for kw in node.keywords:
                if kw.arg in _RUNTIME_ENV:
                    self.record('A11-D', node, 'environment keyword', node.func, kw)
            if node.args:
                key = self.value(node.args[0])
                if key.text in _RUNTIME_ENV or key.native_keys or key.fields & _RUNTIME_ENV:
                    self.record('A11-D', node, 'environment mutation')
        for kw in node.keywords:
            if kw.arg in {'env', 'environment'} and self.value(kw.value).fields & _RUNTIME_ENV:
                self.record('A11-D', node, 'environment forwarding', node.func, kw)
        if leaf.lower() in {'request', 'post', 'put', 'patch', 'delete', 'urlopen', '_send_change'}:
            self.management(node, owner, leaf.lower())
        self.files(node, func, leaf)
        self.command(node, owner, leaf)
        self.generic_visit(node)

    def management(self, node, owner, method):
        args = [self.value(arg) for arg in node.args
                if not (isinstance(arg, ast.Constant) and arg.value is None)]
        if method == '_send_change':
            args = args[1:]
            method = 'request'
        options = {kw.arg: self.value(kw.value) for kw in node.keywords
                   if not (isinstance(kw.value, ast.Constant) and kw.value.value is None)}
        if method == 'request' and args and args[0].text.lower() in {
            'get', 'head', 'options', 'post', 'put', 'patch', 'delete',
        }:
            method = args.pop(0).text.lower()
        if 'method' in options:
            method = options['method'].text.lower()
        route = args.pop(0) if args else options.get('url') or options.get('path') or _Value()
        prefix, sep, target = route.text.lower().partition('/v1/magpie/admin/')
        if not sep:
            if not (self.magpie or 'magpie' in owner.lower() or 'management' in owner.lower()):
                return
            if '://' in prefix or prefix.startswith('/v1/'):
                return
            target = prefix.lstrip('/')
        bodies = args + [v for k, v in options.items() if k in {'body', 'json', 'data', 'payload', 'content'}]
        if method not in {'post', 'put', 'patch', 'delete'} and not (method in {'request', 'urlopen'} and bodies):
            return
        resource = target.split('?', 1)[0].strip('/').split('/')
        proxy = any('proxy' in key.lower() for body in bodies for key in body.fields)
        if {'settings', 'config', 'proxy', 'proxies', 'configuration'} & set(resource) or proxy:
            self.record('A11-M', node, 'admin mutation')

    def files(self, node, func, leaf):
        links = {'link_directory', 'symlink', 'symlink_to', 'link', 'hardlink_to', 'junction', 'create_junction'}
        moves = {'move', 'rename', 'replace', 'copy', 'copy2', 'copytree', 'copyfile'}
        if leaf not in links | moves | {
            'open', 'mkdir', 'makedirs', 'touch', 'unlink', 'remove', 'rmdir', 'rmtree', 'truncate',
            'secure_private_directory', 'unlink_directory_link',
            'write_bytes', 'write_text', 'write_private_file_atomic', 'write_private_file', 'atomic_write',
            'write_json', 'write_json_atomic', 'dump_json',
        }:
            return
        if leaf == 'secure_private_directory' and not any(
            kw.arg == 'create' and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in node.keywords
        ):
            return
        args = [self.value(arg) for arg in node.args[:2]]
        options = {kw.arg: self.value(kw.value) for kw in node.keywords}
        if leaf == 'open':
            offset = 0 if func.text != '?' else 1
            mode = options.get('mode') or (args[offset] if len(args) > offset else _Value())
            if not any(flag in mode.text for flag in 'wax+') and not any(
                isinstance(n, ast.Attribute) and n.attr in {'O_WRONLY', 'O_RDWR', 'O_TRUNC', 'O_CREAT'}
                for n in ast.walk(node)
            ):
                return
        paths = [func.text]
        if leaf in links | moves:
            paths.extend(arg.text for arg in args)
        elif args and (func.name == 'os.unlink' or leaf not in {'write_bytes', 'write_text', 'touch', 'unlink'}):
            paths.append(args[0].text)
        paths.extend(v.text for k, v in options.items() if k in {'path', 'src', 'dst', 'file', 'target'})
        for path in paths:
            parts = path.lower().replace('\\', '/').split('/')
            stem = parts[-1].split('.')[0]
            if (set(parts) & {'magpie', '.magpie'} or self.magpie) and stem in {
                'settings', 'config', 'proxy', 'proxies', 'gateway',
            }:
                self.record('A11-M', node, 'settings file')
                break
        for path in paths:
            parts = set(path.lower().replace('\\', '/').split('/'))
            if (parts & {'<native>', 'model-launch', '.claude.json', '.claude', '.codex', '.pi'}
                    or 'sessions' in parts and (self.managed or leaf in links | moves or 'codex' in parts)
                    or 'projects' in parts and ('claude' in parts or self.managed and leaf in links)
                    or self.adapter and parts & {'settings.json', 'models.json', 'config.toml', 'auth.json'}):
                self.record('A11-D', node, 'native file or session')
                break
        else:
            if leaf in links and any(isinstance(n, ast.Name) and 'session' in n.id.lower() for n in ast.walk(node)):
                self.record('A11-D', node, 'session link')

    def command(self, node, owner, leaf):
        wrapper = leaf == 'command' and ('.magpie.' in owner or owner.endswith('.magpie') or self.magpie)
        launch = (
            owner == 'subprocess' and leaf in {'run', 'Popen', 'call', 'check_call', 'check_output', 'getoutput', 'getstatusoutput'}
            or owner == 'os' and (leaf.startswith(('exec', 'spawn', 'posix_spawn')) or leaf in {'system', 'popen', 'startfile'})
            or leaf in {'subprocess_exec', 'subprocess_shell', 'create_subprocess_exec', 'create_subprocess_shell'}
            or leaf == 'spawn' and (owner == 'pty' or 'process_group' in owner or 'OwnedProcessGroup' in owner)
        )
        if not (launch or wrapper or leaf in {'terminal_run', 'terminal_start', 'run_terminal', 'command', 'exec'}):
            return
        args = list(node.args)
        if leaf in {'subprocess_exec', 'subprocess_shell'} or (owner == 'os' and leaf.startswith('spawn')):
            args = args[1:]
        if not args:
            args = [kw.value for kw in node.keywords if kw.arg in {'args', 'argv', 'command', 'cmd'}]
        first = self.value(args[0]) if args else _Value()
        if wrapper:
            words = ('magpie', *self.words(args))
        elif first.words is not None:
            words = first.words
        elif ' ' in first.text:
            words = tuple(word.strip('\'"') for word in first.text.split())
        else:
            words = self.words(args)
        executable = _executable(words[0]) if words else '?'
        if executable in {'sh', 'bash', 'zsh', 'cmd', 'powershell', 'pwsh'} and len(words) > 2:
            if words[1].lower() in {'-c', '-lc', '/c', '-command'}:
                words = tuple(word.strip('\'"') for word in words[2].split()) + words[3:]
                executable = _executable(words[0]) if words else '?'
        if executable == 'env':
            words = words[1:]
            while words and ('=' in words[0] or words[0].startswith('-')):
                if words[0].partition('=')[0] in _RUNTIME_ENV:
                    self.record('A11-D', node, 'native environment argument')
                words = words[1:]
            executable = _executable(words[0]) if words else '?'
        if executable in _PROGRAMS | {'hc', 'magpie'} or self.managed or leaf == 'terminal_run':
            if any(word.partition('=')[0] in {'--agent-dir', '--config-dir', '--codex-home', '--session-dir'}
                   or '=' in word and word.partition('=')[0] in _RUNTIME_ENV for word in words):
                self.record('A11-D', node, 'native argument')
        if executable in {'hc', 'magpie'}:
            for index, word in enumerate(words):
                if _executable(word) != 'magpie' or len(words) <= index + 2:
                    continue
                group, verb = words[index + 1:index + 3]
                if group in {'settings', 'config', 'proxy'} and verb in {
                    'set', 'reset', 'unset', 'write', 'clear', 'delete', 'remove', 'update', 'import', 'save',
                }:
                    self.record('A11-M', node, 'configuration command')
                    break
        if not launch or executable == 'hc':
            return
        if words[1:] in {('--version',), ('-V',), ('version',)}:
            return
        runtime = executable in {'', '?', 'python', 'python3', 'sh', 'bash', 'cmd', 'powershell', 'pwsh'}
        unmanaged = (owner == 'pty' or 'ProcessGroup' in owner or 'process_group' in owner
                     or owner == 'os' and leaf.startswith(('exec', 'spawn', 'posix_spawn')))
        hc_service = self.supervisor and self.scope and self.scope[-1] in {
            'start_viewer', '_default_launcher', '_default_restart_runner',
        }
        probe = self.probe and owner == 'subprocess' and leaf == 'run' and executable == '?'
        if (executable in _PROGRAMS or executable == 'magpie' and len(words) > 1 and words[1] in _PROGRAMS
                or self.managed and (unmanaged or runtime and not (hc_service or probe))):
            self.record('A11-P', node, 'process launch')
