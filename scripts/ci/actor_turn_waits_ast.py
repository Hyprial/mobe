# Decision record (file header; no inline comments by repository rule):
# - KP-213 CI hard gate, static half (owner ruling 2026-12-07; t1rd scope
#   ruling the same day: "直接拦", no switch). Adapted from the t2ds audit
#   prototype (kp213/reach_lib.py, step3_handlers.py, read-only reference).
# - Parse only, never import or execute the scanned tree, so the same code
#   can read a PR merge tree in the gate or a base tree from git.
# - Entries: every ActorSpec/ActorPoolSpec call under src/mobe. The handler
#   is resolved from handler_factory through lambdas, self methods (with
#   same-tree base classes), classes with __call__, local defs and
#   assignments, and functions whose returns are followed up to three
#   levels. An entry that cannot be resolved becomes an "unresolved-entry"
#   finding, so a new opaque actor fails closed instead of hiding.
# - Scan layer: the handler bodies and the op closures handed to a turn
#   executor named in the ledger wiring list (for example the org cell's
#   _dispatch). Only that layer is checked for raw blocking primitives
#   (t1rd: "这一层直接调用的阻塞原语"); nested defs and lambdas are not part
#   of the layer unless they are op closures.
# - Helper calls (the ledger helpers list) are checked in every function
#   reachable from the layer through strict resolution plus the wiring
#   receiver and callback hints. Without that reach the static half could
#   not see KP-213 itself (A1), which the runtime guard never observes in
#   the suite (audit section 2.5). Same-file guessing by bare method name is
#   not used; it was the prototype's main false-positive source.
# - Finding identity is (actor, path, function, primitive) with Python
#   qualnames ("Outer.meth.<locals>._op") so runtime and static rows use
#   one function vocabulary; count is the number of matching calls.
"""Static scan of actor turn entries for blocking primitives and helpers."""

from __future__ import annotations

import ast
import fnmatch
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

PRODUCT = "src/mobe/"
SPEC_NAMES = frozenset({"ActorSpec", "ActorPoolSpec"})
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (*FUNCTIONS, ast.Lambda, ast.ClassDef)
SUBPROCESS = frozenset({"run", "call", "check_call", "check_output"})
FOLLOW_DEPTH = 3


def dotted(node: ast.AST) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def module_of(path: str) -> str:
    parts = list(PurePosixPath(path).relative_to("src").with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


@dataclass
class Function:
    module: str
    path: str
    qual: str
    node: ast.AST
    classes: tuple[str, ...]
    parent: Function | None = None

    @property
    def key(self) -> str:
        return f"{self.module}:{self.qual}"


@dataclass
class Index:
    files: dict[str, str] = field(default_factory=dict)
    trees: dict[str, ast.Module] = field(default_factory=dict)
    functions: dict[str, Function] = field(default_factory=dict)
    by_module: dict[str, list[Function]] = field(default_factory=lambda: defaultdict(list))
    by_node: dict[int, Function] = field(default_factory=dict)
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)
    imports: dict[str, dict[str, str]] = field(default_factory=dict)
    constants: dict[str, dict[str, str]] = field(default_factory=dict)
    methods_by_name: dict[str, list[Function]] = field(default_factory=lambda: defaultdict(list))
    errors: list[str] = field(default_factory=list)

    @classmethod
    def build(cls, sources: dict[str, str]) -> Index:
        index = cls()
        for path in sorted(sources):
            if not path.startswith(PRODUCT) or not path.endswith(".py"):
                continue
            try:
                tree = ast.parse(sources[path], filename=path)
            except SyntaxError as error:
                index.errors.append(f"{path}: {error.msg}")
                continue
            module = module_of(path)
            index.files[module] = path
            index.trees[module] = tree
            index._imports(tree, module, path)
            index._collect(tree, module, path, (), None, False)
        for function in index.functions.values():
            if function.classes and function.parent is None:
                index.methods_by_name[function.node.name].append(function)
        return index

    def _imports(self, tree: ast.Module, module: str, path: str) -> None:
        parts = module.split(".")
        package = path.endswith("/__init__.py")
        names: dict[str, str] = {}
        constants: dict[str, str] = {}
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    anchor = parts if package else parts[:-1]
                    anchor = anchor[:len(anchor) - (node.level - 1)]
                    base = ".".join(anchor + ([node.module] if node.module else []))
                else:
                    base = node.module or ""
                for alias in node.names:
                    if alias.name != "*":
                        names[alias.asname or alias.name] = f"{base}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names[alias.asname or alias.name.split(".")[0]] = alias.asname and alias.name or alias.name.split(".")[0]
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    constants[node.targets[0].id] = node.value.value
        self.imports[module] = names
        self.constants[module] = constants

    def _collect(self, node, module, path, chain, parent, in_function) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                qual = ".".join(chain + (child.name,))
                if not in_function:
                    self.classes[f"{module}:{qual}"] = child
                self._collect(child, module, path, chain + (child.name,), None, in_function)
            elif isinstance(child, FUNCTIONS):
                qual = ".".join(chain + (child.name,))
                owner = () if in_function else chain
                function = Function(module, path, qual, child, owner, parent)
                self.functions[function.key] = function
                self.by_module[module].append(function)
                self.by_node[id(child)] = function
                self._collect(child, module, path, (*chain, child.name, "<locals>"), function, True)
            else:
                self._collect(child, module, path, chain, parent, in_function)

    def class_key(self, module: str, name: str) -> str | None:
        if f"{module}:{name}" in self.classes:
            return f"{module}:{name}"
        target = self.imports.get(module, {}).get(name.split(".")[0])
        if target is None:
            return None
        owner, _, attr = target.rpartition(".")
        if f"{owner}:{attr}" in self.classes:
            return f"{owner}:{attr}"
        if target in self.files and "." in name:
            return self.class_key(target, name.split(".", 1)[1])
        reexport = self.imports.get(owner, {}).get(attr)
        if reexport:
            deeper_owner, _, deeper = reexport.rpartition(".")
            if f"{deeper_owner}:{deeper}" in self.classes:
                return f"{deeper_owner}:{deeper}"
        return None

    def mro(self, class_key: str, seen: set[str] | None = None) -> list[str]:
        seen = set() if seen is None else seen
        if class_key in seen:
            return []
        seen.add(class_key)
        module = class_key.split(":", 1)[0]
        order = [class_key]
        for base in self.classes[class_key].bases:
            name = dotted(base)
            resolved = self.class_key(module, name) if name else None
            if resolved is not None:
                order.extend(self.mro(resolved, seen))
        return order

    def method(self, class_key: str, name: str) -> Function | None:
        for owner in self.mro(class_key):
            module, qual = owner.split(":", 1)
            function = self.functions.get(f"{module}:{qual}.{name}")
            if function is not None:
                return function
        return None

    def enclosing_class(self, function: Function) -> str | None:
        while function.parent is not None:
            function = function.parent
        if not function.classes:
            return None
        return f"{function.module}:{'.'.join(function.classes)}"

    def module_function(self, module: str, name: str) -> Function | None:
        function = self.functions.get(f"{module}:{name}")
        if function is not None and not function.classes and function.parent is None:
            return function
        target = self.imports.get(module, {}).get(name)
        if target is None:
            return None
        owner, _, attr = target.rpartition(".")
        if owner in self.files:
            found = self.functions.get(f"{owner}:{attr}")
            if found is not None and not found.classes:
                return found
            if self.imports.get(owner, {}).get(attr):
                return self.module_function(owner, attr)
        return None

    def constant(self, module: str, name: str) -> str | None:
        if name in self.constants.get(module, {}):
            return self.constants[module][name]
        target = self.imports.get(module, {}).get(name)
        if target is None:
            return None
        owner, _, attr = target.rpartition(".")
        if owner in self.files and owner != module:
            return self.constant(owner, attr)
        return None


def own_nodes(root: ast.AST):
    """Yield nodes of ``root``'s own body, not of nested defs, lambdas or classes."""

    stack = list(ast.iter_child_nodes(root))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, SCOPES):
            stack.extend(ast.iter_child_nodes(node))


def nested_defs(function: Function, index: Index) -> dict[str, Function]:
    return {node.name: index.by_node[id(node)] for node in own_nodes(function.node)
            if isinstance(node, FUNCTIONS) and id(node) in index.by_node}


def local_assignment(function: Function, name: str) -> ast.AST | None:
    for node in own_nodes(function.node):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return node.value
    return None


@dataclass
class Entry:
    actor: str
    path: str
    line: int
    owner: str
    handlers: list[Function]


class Resolver:
    """Resolve handler_factory expressions to handler functions."""

    def __init__(self, index: Index) -> None:
        self.index = index

    def actor_name(self, function: Function, node: ast.AST | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return self.index.constant(function.module, node.id)
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
                elif isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name) and \
                        (text := self.index.constant(function.module, value.value.id)) is not None:
                    parts.append(text)
                else:
                    parts.append("*")
            return "".join(parts)
        return None

    def handler_value(self, function: Function, node: ast.AST, depth: int) -> list[Function]:
        index = self.index
        if depth > FOLLOW_DEPTH or node is None:
            return []
        name = dotted(node)
        owner = index.enclosing_class(function)
        if name and name.startswith("self.") and name.count(".") == 1 and owner:
            found = index.method(owner, name[5:])
            return [found] if found else []
        if isinstance(node, ast.Name):
            local = nested_defs(function, index).get(node.id)
            if local is not None:
                return [local]
            value = local_assignment(function, node.id)
            if value is not None:
                return self.handler_value(function, value, depth + 1)
            found = index.module_function(function.module, node.id)
            if found is not None:
                return [found]
            if function.parent is not None:
                return self.handler_value(function.parent, node, depth + 1)
            return []
        if isinstance(node, ast.Call):
            callee = dotted(node.func)
            if callee in ("functools.partial", "partial") and node.args:
                return self.handler_value(function, node.args[0], depth + 1)
            if callee:
                class_key = index.class_key(function.module, callee)
                if class_key is not None:
                    found = index.method(class_key, "__call__")
                    return [found] if found else []
            return self.returns(self.callable_target(function, node.func, depth), depth)
        if isinstance(node, ast.Lambda):
            return self.handler_value(function, node.body, depth + 1)
        return []

    def callable_target(self, function: Function, node: ast.AST, depth: int) -> list[Function]:
        name = dotted(node)
        owner = self.index.enclosing_class(function)
        if name and name.startswith("self.") and name.count(".") == 1 and owner:
            found = self.index.method(owner, name[5:])
            return [found] if found else []
        if isinstance(node, ast.Name):
            local = nested_defs(function, self.index).get(node.id)
            if local is not None:
                return [local]
            found = self.index.module_function(function.module, node.id)
            return [found] if found else []
        return []

    def returns(self, functions: list[Function], depth: int) -> list[Function]:
        out = []
        for target in functions:
            for node in own_nodes(target.node):
                if isinstance(node, ast.Return) and node.value is not None:
                    out.extend(self.handler_value(target, node.value, depth + 1))
        return out

    def factory(self, function: Function, node: ast.AST, depth: int = 0) -> list[Function]:
        if depth > FOLLOW_DEPTH:
            return []
        if isinstance(node, ast.Lambda):
            return self.handler_value(function, node.body, 0)
        if isinstance(node, ast.Call):
            callee = dotted(node.func)
            if callee in ("functools.partial", "partial") and node.args:
                return self.factory(function, node.args[0], depth + 1)
            out = []
            for target in self.callable_target(function, node.func, depth):
                for inner in own_nodes(target.node):
                    if isinstance(inner, ast.Return) and inner.value is not None:
                        out.extend(self.factory(target, inner.value, depth + 1))
            return out
        if isinstance(node, ast.Name):
            value = local_assignment(function, node.id)
            if value is not None:
                return self.factory(function, value, depth + 1)
        targets = self.callable_target(function, node, 0)
        if not targets and isinstance(node, ast.Name):
            class_key = self.index.class_key(function.module, node.id)
            if class_key is not None:
                found = self.index.method(class_key, "__call__")
                return [found] if found else []
        return self.returns(targets, 0)


def entries(index: Index) -> list[Entry]:
    resolver = Resolver(index)
    found = []
    for function in index.functions.values():
        for node in own_nodes(function.node):
            if not isinstance(node, ast.Call) or (dotted(node.func) or "").rsplit(".", 1)[-1] not in SPEC_NAMES:
                continue
            keywords = {kw.arg: kw.value for kw in node.keywords}
            name_node = keywords.get("name", node.args[0] if node.args else None)
            factory_node = keywords.get("handler_factory", node.args[1] if len(node.args) > 1 else None)
            actor = resolver.actor_name(function, name_node) or f"<dynamic>{function.path}"
            handlers = resolver.factory(function, factory_node) if factory_node is not None else []
            unique = {handler.key: handler for handler in handlers}
            found.append(Entry(actor, function.path, node.lineno, function.qual, list(unique.values())))
    return sorted(found, key=lambda entry: (entry.path, entry.line))


@dataclass(frozen=True)
class Wiring:
    receivers: dict[tuple[str, str], str]
    callbacks: dict[tuple[str, str], str]
    executors: frozenset[str]

    @classmethod
    def from_rows(cls, rows: list[dict]) -> Wiring:
        receivers, callbacks, executors = {}, {}, set()
        for row in rows:
            if row["kind"] == "receiver":
                receivers[(row["module"], row["spelling"])] = row["target"]
            elif row["kind"] == "callback":
                callbacks[(row["module"], row["spelling"])] = row["target"]
            elif row["kind"] == "executor":
                executors.add(row["target"])
        return cls(receivers, callbacks, frozenset(executors))


def unresolved(index: Index, helpers: list[str], rows: list[dict]) -> list[str]:
    """Name every wiring row and helper pattern that does not exist in this tree."""

    problems = []
    for number, row in enumerate(rows):
        kind, target = row.get("kind"), row.get("target", "")
        label = f"wiring[{number}] {kind} {row.get('module', '')} {row.get('spelling', '')} -> {target}".replace("  ", " ")
        if kind not in ("executor", "receiver", "callback"):
            problems.append(f"{label}: unknown kind")
            continue
        if kind != "executor" and row.get("module") not in index.files:
            problems.append(f"{label}: module not in tree")
        if kind == "receiver" and target.endswith(".*"):
            if not any(module.startswith(target[:-1]) for module in index.files):
                problems.append(f"{label}: no module under package")
        elif kind == "receiver":
            if target not in index.classes:
                problems.append(f"{label}: class not in tree")
        elif target not in index.functions:
            problems.append(f"{label}: qualname not in tree")
    unused = set(helpers)
    for tree in index.trees.values():
        if not unused:
            break
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (pattern := helper(node, sorted(unused))) is not None:
                unused.discard(pattern)
    problems.extend(f"helper {pattern}: matches no call in tree" for pattern in sorted(unused))
    return problems


def resolve_call(
    index: Index, wiring: Wiring, function: Function, call: ast.Call, *, guess: bool = True
) -> list[Function]:
    name = dotted(call.func)
    if name is None:
        return []
    callback = wiring.callbacks.get((function.module, name))
    if callback is not None:
        target = index.functions.get(callback)
        return [target] if target else []
    parts = name.split(".")
    if len(parts) == 2 and (receiver := wiring.receivers.get((function.module, parts[0]))):
        if receiver.endswith(".*"):
            prefix = receiver[:-2] + "."
            return [f for f in index.methods_by_name.get(parts[1], []) if f.module.startswith(prefix)]
        found = index.method(receiver, parts[1]) if receiver in index.classes else None
        return [found] if found else []
    owner = index.enclosing_class(function)
    if parts[0] in ("self", "cls") and len(parts) == 2:
        found = index.method(owner, parts[1]) if owner else None
        return [found] if found else []
    if len(parts) == 1:
        scope = function
        while scope is not None:
            local = nested_defs(scope, index).get(parts[0])
            if local is not None:
                return [local]
            scope = scope.parent
        found = index.module_function(function.module, parts[0])
        if found is not None:
            return [found]
        class_key = index.class_key(function.module, parts[0])
        if class_key is not None:
            found = index.method(class_key, "__init__")
            return [found] if found else []
        return []
    target = index.imports.get(function.module, {}).get(parts[0])
    if target is not None:
        module = target
        for piece in parts[1:-1]:
            module = f"{module}.{piece}" if f"{module}.{piece}" in index.files else None
            if module is None:
                return []
        if module in index.files:
            found = index.module_function(module, parts[-1])
            if found is not None:
                return [found]
        class_key = index.class_key(function.module, ".".join(parts[:-1]))
        if class_key is not None:
            found = index.method(class_key, parts[-1])
            return [found] if found else []
        return []
    unique = index.methods_by_name.get(parts[-1], []) if guess else []
    return list(unique) if len(unique) == 1 else []


def decorator_wrappers(index: Index, wiring: Wiring, target: Function) -> list[Function]:
    """Return the wrapper defs of same-tree decorators a call to ``target`` runs through."""

    wrappers = []
    for decorator in getattr(target.node, "decorator_list", []):
        func = decorator.func if isinstance(decorator, ast.Call) else decorator
        probe = ast.Call(func=func, args=[], keywords=[])
        for found in resolve_call(index, wiring, target.parent or target, probe, guess=False):
            wrappers.extend(nested_defs(found, index).values())
    return wrappers


def op_closures(index: Index, wiring: Wiring) -> dict[str, list[Function]]:
    """Map class keys to the op closures handed to their turn executors."""

    out: dict[str, list[Function]] = defaultdict(list)
    for executor in wiring.executors:
        module, _, qual = executor.partition(":")
        class_qual, _, method = qual.rpartition(".")
        class_key = f"{module}:{class_qual}"
        if class_key not in index.classes:
            continue
        for function in index.by_module.get(module, []):
            if index.enclosing_class(function) != class_key:
                continue
            defs = nested_defs(function, index)
            for node in own_nodes(function.node):
                if isinstance(node, ast.Call) and dotted(node.func) == f"self.{method}":
                    for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                        if isinstance(arg, ast.Name) and arg.id in defs:
                            out[class_key].append(defs[arg.id])
    return out


def primitive(call: ast.Call) -> str | None:
    name = dotted(call.func) or ""
    attr = call.func.attr if isinstance(call.func, ast.Attribute) else name
    keywords = {kw.arg: kw.value for kw in call.keywords}
    receiver = call.func.value if isinstance(call.func, ast.Attribute) else None
    if name in ("time.sleep", "sleep"):
        return "sleep"
    if name.startswith("subprocess.") and attr in SUBPROCESS:
        return f"subprocess.{attr}"
    if attr in ("wait", "result", "communicate") and receiver is not None:
        return attr
    if attr == "join" and receiver is not None:
        if isinstance(receiver, ast.Constant) or (dotted(receiver) or "").endswith(("path", "posixpath", "ntpath")):
            return None
        if isinstance(receiver, ast.JoinedStr):
            return None
        return "join"
    if attr == "acquire" and receiver is not None:
        blocking = keywords.get("blocking", call.args[0] if call.args else None)
        timeout = keywords.get("timeout", call.args[1] if len(call.args) > 1 else None)
        if isinstance(blocking, ast.Constant) and blocking.value is False:
            return None
        if isinstance(timeout, ast.Constant) and timeout.value == 0:
            return None
        return "acquire"
    if attr == "get" and receiver is not None:
        spelled = (dotted(receiver) or "").rsplit(".", 1)[-1].lower()
        if "queue" in spelled or spelled.endswith(("_q", "inbox")) or "timeout" in keywords or "block" in keywords:
            block = keywords.get("block", call.args[0] if call.args else None)
            if isinstance(block, ast.Constant) and block.value is False:
                return None
            return "get"
    return None


def helper(call: ast.Call, patterns: list[str]) -> str | None:
    name = dotted(call.func)
    if name is None:
        return None
    last = name.rsplit(".", 1)[-1]
    for pattern in patterns:
        if "." in pattern:
            if fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(name, "*." + pattern):
                return pattern
        elif fnmatch.fnmatchcase(last, pattern):
            return pattern
    return None


@dataclass
class Scan:
    entries: list[Entry]
    findings: dict[tuple[str, str, str, str], int]
    reach: dict[str, set[str]]
    layer: dict[str, set[str]]
    errors: list[str]
    chains: dict[tuple[str, str, str, str], list[str]]
    unresolved: list[str]


def scan(sources: dict[str, str], helpers: list[str], wiring_rows: list[dict]) -> Scan:
    index = Index.build(sources)
    wiring = Wiring.from_rows(wiring_rows)
    found = entries(index)
    closures = op_closures(index, wiring)
    findings: dict[tuple[str, str, str, str], int] = defaultdict(int)
    reach: dict[str, set[str]] = defaultdict(set)
    layer: dict[str, set[str]] = defaultdict(set)
    chains: dict[tuple[str, str, str, str], list[str]] = {}

    def record(key: tuple[str, str, str, str], function: Function, parent: dict[str, str]) -> None:
        findings[key] += 1
        if key not in chains:
            path, cursor = [], function.key
            while cursor is not None:
                path.append(cursor)
                cursor = parent.get(cursor)
            chains[key] = path[::-1]

    for entry in found:
        if not entry.handlers:
            findings[(entry.actor, entry.path, entry.owner, "unresolved-entry")] += 1
            continue
        roots = list(entry.handlers)
        for handler in entry.handlers:
            class_key = index.enclosing_class(handler)
            roots.extend(closures.get(class_key, []))
        parent: dict[str, str] = {}
        for root in roots:
            layer[entry.actor].add(root.key)
            for node in own_nodes(root.node):
                if not isinstance(node, ast.Call) or (kind := primitive(node)) is None:
                    continue
                if not resolve_call(index, wiring, root, node, guess=False):
                    record((entry.actor, root.path, root.qual, kind), root, parent)
        queue = list({root.key: root for root in roots}.values())
        seen = {root.key for root in queue}
        while queue:
            function = queue.pop(0)
            reach[entry.actor].add(function.key)
            for node in own_nodes(function.node):
                if not isinstance(node, ast.Call):
                    continue
                if (pattern := helper(node, helpers)) is not None:
                    record((entry.actor, function.path, function.qual, f"helper:{pattern}"), function, parent)
                for target in resolve_call(index, wiring, function, node):
                    for reached in (target, *decorator_wrappers(index, wiring, target)):
                        if reached.key not in seen:
                            seen.add(reached.key)
                            parent[reached.key] = function.key
                            queue.append(reached)
    missing = unresolved(index, helpers, wiring_rows)
    return Scan(found, dict(findings), dict(reach), dict(layer), index.errors, chains, missing)
