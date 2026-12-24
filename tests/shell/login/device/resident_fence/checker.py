"""T11: what resident code may take from the former identity implementation.

Decision (t1rd, 2026-12-24, for #1338):
- Resident code never imports, calls or re-exports the five login credential
  functions, and never imports a module that descends from ``identity/impl``.
- Such a name reaches resident code through ``mobe.identity`` until #1338
  deletes it, or through the ``interface.py`` of the cell that owns it.
- Both routes accept only the names in ``resident_names.json``. Each name is
  pinned to the place that defines it, so a rename or an intermediate module
  does not hide what is handed out. The list only shrinks.
- An owner face may import eagerly or use the one lazy getter that the resident
  scan already recognizes. Every other getter, a computed ``__all__``, a star
  import and an import that cannot be traced to a definition are refused.
- ``mobe.kernel`` is already open to resident code. A name reached through it
  needs no entry in the list, but still may not end at a credential function.
  The same holds for an import from any other ``mobe`` module, and for reading
  an attribute that carries one of the five names from any object.
- A listed name is bound exactly once in the module that defines it, in any
  branch or through ``global``, so the definition read here is the one that runs.
  A listed class holds no credential function as a class attribute.
- Resident code uses the facade only as ``identity.<name>``. Assigning it,
  passing it on or calling ``getattr`` on it is refused.

Not covered: method calls on objects, imports by computed name, and a renamed
function read as an attribute of a module other than the facade. The runtime
test in this folder watches the credential file itself.
"""

from __future__ import annotations

import ast
import json
from collections import Counter
from collections.abc import Mapping
from importlib.util import resolve_name
from pathlib import Path

CREDENTIAL_FUNCTIONS = frozenset(
    {
        "read_login_credential",
        "read_identity_credential",
        "write_login_credential",
        "write_identity_credential",
        "identity_credential_path",
    }
)
FACADE = frozenset({"mobe.identity", "mobe.identity.interface"})
_CELLS = "mobe.core.domain.cells.kinds."
OWNER_FACES = {
    f"{_CELLS}{owner}.interface": f"{_CELLS}{owner}." for owner in ("agent", "org", "user")
}
_TABLES = {"_FACADE_EXPORTS", "_EXPORTS"}
NAMES_PATH = Path(__file__).with_name("resident_names.json")


def resident_names() -> dict[str, str]:
    """Public name to ``module:symbol`` of its definition, or a bare module."""

    return json.loads(NAMES_PATH.read_text(encoding="utf-8"))


def descends_from_identity_impl(target: str) -> bool:
    from tests.integration.native_harnesses.resident_scan import (
        ambiguous_shared_root,
        exact_shared_root_document,
        legacy_path,
    )

    if target == "mobe.identity.impl" or target.startswith("mobe.identity.impl."):
        return True
    if not target.startswith("mobe."):
        return False
    path = target.removeprefix("mobe.").replace(".", "/") + ".py"
    if ambiguous_shared_root(path):
        origin = exact_shared_root_document()["non_daemon"].get(path, {})
        return origin.get("old", "").startswith("identity/impl/")
    return legacy_path(path).startswith("identity/impl/")


def _module_name(relative: str) -> str:
    return ("mobe." + relative.removesuffix(".py").replace("/", ".")).removesuffix(".__init__")


def _provider(node: ast.ImportFrom, package: str) -> str:
    provider = node.module or ""
    return resolve_name("." * node.level + provider, package) if node.level else provider


def _table(tree: ast.Module) -> dict[str, tuple[str, str | None]]:
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(isinstance(item, ast.Name) and item.id in _TABLES for item in targets):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                return {}
            return value if isinstance(value, dict) else {}
    return {}


def _module_bindings(tree: ast.Module) -> Counter[str]:
    """How often each module name is bound, in every branch and by ``global``."""

    bound: Counter[str] = Counter()
    pending: list[ast.AST] = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound[node.name] += 1
            for inner in ast.walk(node):
                if isinstance(inner, ast.Global):
                    bound.update(inner.names)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.Name):
            bound[node.id] += isinstance(node.ctx, (ast.Store, ast.Del))
        elif isinstance(node, ast.AnnAssign) and node.value is None:
            continue
        elif not isinstance(node, ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))
    return bound


def _names_a_credential_function(node: ast.AST) -> bool:
    return any(
        (getattr(item, "id", None) or getattr(item, "attr", None) or getattr(item, "name", None)) in CREDENTIAL_FUNCTIONS
        for item in ast.walk(node)
    )


class Definitions:
    """Follow a name through re-exports to the statement that defines it."""

    def __init__(self, root: Path, sources: Mapping[str, str]) -> None:
        self._root = root
        self._sources = {_module_name(key): (key, text) for key, text in sources.items()}
        self._bindings: dict[str, Counter[str]] = {}
        self._cache: dict[str, tuple[dict[str, ast.stmt], dict[str, tuple[str, str | None]]] | None] = {}

    def _source(self, module: str) -> tuple[str, str] | None:
        if module in self._sources:
            return self._sources[module]
        base = module.removeprefix("mobe.").replace(".", "/")
        for relative in (f"{base}.py", f"{base}/__init__.py"):
            path = self._root / relative
            if module.startswith("mobe.") and path.is_file():
                return relative, path.read_text(encoding="utf-8")
        return None

    def _load(self, module: str):
        if module in self._cache:
            return self._cache[module]
        found = self._source(module)
        if found is None:
            self._cache[module] = None
            return None
        relative, text = found
        tree = ast.parse(text)
        self._bindings[module] = _module_bindings(tree)
        package = module if relative.endswith("__init__.py") else module.rpartition(".")[0]
        defined: dict[str, ast.stmt] = {}
        imported: dict[str, tuple[str, str | None]] = {}
        type_only: dict[str, tuple[str, str | None]] = {}
        pending = list(tree.body)
        while pending:
            node = pending.pop(0)
            if isinstance(node, ast.If) and ast.unparse(node.test) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
                for item in node.body:
                    if isinstance(item, ast.ImportFrom):
                        source = _provider(item, package)
                        type_only.update({alias.asname or alias.name: (source, alias.name) for alias in item.names})
                pending[:0] = node.orelse
            elif isinstance(node, (ast.If, ast.Try)):
                pending[:0] = [*node.body, *node.orelse, *getattr(node, "finalbody", [])]
                pending.extend(item for handler in getattr(node, "handlers", []) for item in handler.body)
            elif isinstance(node, ast.ImportFrom):
                provider = _provider(node, package)
                imported.update({alias.asname or alias.name: (provider, alias.name) for alias in node.names})
            elif isinstance(node, ast.Import):
                imported.update({alias.asname: (alias.name, None) for alias in node.names if alias.asname})
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined[node.name] = node
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Name):
                        defined[target.id] = node
        for name, target in _table(tree).items():
            imported.setdefault(name, target)
        for name, target in type_only.items():
            imported.setdefault(name, target)
        self._cache[module] = defined, imported
        return self._cache[module]

    def is_settled(self, definition: str) -> bool:
        """One binding, and no credential function kept on the class itself."""

        module, _, symbol = definition.partition(":")
        loaded = self._load(module)
        if loaded is None or not symbol:
            return loaded is not None
        node = loaded[0].get(symbol)
        held = node.body if isinstance(node, ast.ClassDef) else []
        return self._bindings[module][symbol] == 1 and not any(
            _names_a_credential_function(item)
            for item in held
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        )

    def trace(self, module: str, symbol: str | None) -> tuple[str | None, list[str]]:
        """Return the definition as ``module:symbol`` and every module passed."""

        passed: list[str] = []
        seen: set[tuple[str, str | None]] = set()
        while (module, symbol) not in seen:
            seen.add((module, symbol))
            passed.append(module)
            loaded = self._load(module)
            if loaded is None:
                return None, passed
            if symbol is None:
                return module, passed
            defined, imported = loaded
            node = defined.get(symbol)
            value = getattr(node, "value", None)
            if node is not None and isinstance(value, ast.Name) and value.id != symbol:
                symbol = value.id
            elif node is not None and isinstance(value, ast.Attribute):
                if not isinstance(value.value, ast.Name) or value.value.id not in imported:
                    return f"{module}:{symbol}", passed
                provider, name = imported[value.value.id]
                module, symbol = (provider if name is None else f"{provider}.{name}"), value.attr
            elif node is not None:
                return f"{module}:{symbol}", passed
            elif symbol in imported:
                provider, name = imported[symbol]
                if name is not None and self._load(f"{provider}.{name}") is not None:
                    owner = self._load(provider)
                    if owner is None or (name not in owner[0] and name not in owner[1]):
                        provider, name = f"{provider}.{name}", None
                module, symbol = provider, name
            else:
                return None, passed
        return None, passed


class Fence:
    def __init__(self, root: Path, sources: Mapping[str, str], names: Mapping[str, str] | None = None) -> None:
        self._sources = sources
        self._names = resident_names() if names is None else names
        self._definitions = Definitions(root, sources)

    def _guarded(self, provider: str, symbol: str | None) -> tuple[bool, str | None]:
        entry = "mobe.identity.interface" if provider in FACADE else provider
        definition, passed = self._definitions.trace(entry, symbol)
        target = provider if symbol is None else f"{provider}.{symbol}"
        if "mobe.kernel" in passed:
            passed = passed[: passed.index("mobe.kernel")]
        guarded = descends_from_identity_impl(target) or any(map(descends_from_identity_impl, passed))
        return guarded, definition

    def _listed(self, name: str, provider: str, symbol: str | None, public: str) -> bool:
        if provider.partition(".")[0] != "mobe":
            return public not in CREDENTIAL_FUNCTIONS
        guarded, definition = self._guarded(provider, symbol)
        if symbol in CREDENTIAL_FUNCTIONS or public in CREDENTIAL_FUNCTIONS:
            return False
        if definition is not None and definition.rpartition(":")[2] in CREDENTIAL_FUNCTIONS:
            return False
        if definition is None:
            return False
        if not guarded:
            return True
        return name == public and self._names.get(name) == definition and self._definitions.is_settled(definition)

    def _refused_import(self, provider: str, name: str, public: str) -> bool:
        """An import statement or export row in an ordinary resident module."""

        if provider in FACADE:
            if name == "impl":
                return True
            local = public if public in CREDENTIAL_FUNCTIONS else name
            return not self._listed(name, provider, name, name) or local in CREDENTIAL_FUNCTIONS
        if provider in OWNER_FACES:
            return not self._listed(name, provider, name, name)
        if descends_from_identity_impl(provider) or descends_from_identity_impl(f"{provider}.{name}"):
            return True
        if provider.partition(".")[0] != "mobe":
            return False
        definition = self._definitions.trace(provider, name)[0] or ""
        return not CREDENTIAL_FUNCTIONS.isdisjoint({name, public, definition.rpartition(":")[2]})

    def _resident_lines(self, tree: ast.Module, package: str) -> set[int]:
        from tests.integration.native_harnesses.resident_scan import _literal

        lines: set[int] = set()
        facades: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                facades.update(alias.asname or alias.name for alias in node.names if alias.name in FACADE)
                if any(descends_from_identity_impl(alias.name) for alias in node.names):
                    lines.add(node.lineno)
            elif isinstance(node, ast.ImportFrom):
                provider = _provider(node, package)
                if provider == "mobe":
                    facades.update(alias.asname or alias.name for alias in node.names if alias.name == "identity")
                if any(alias.name == "*" and (provider in FACADE or provider in OWNER_FACES) for alias in node.names):
                    lines.add(node.lineno)
                elif any(self._refused_import(provider, alias.name, alias.asname or alias.name) for alias in node.names):
                    lines.add(node.lineno)
            elif isinstance(node, ast.Call):
                function = node.func
                name = getattr(function, "id", None) or getattr(function, "attr", None)
                if name in CREDENTIAL_FUNCTIONS:
                    lines.add(node.lineno)
            elif isinstance(node, ast.Attribute) and node.attr in CREDENTIAL_FUNCTIONS:
                lines.add(node.lineno)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Dict):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if not any(isinstance(target, ast.Name) and target.id in _TABLES for target in targets):
                    continue
                for key, value in zip(node.value.keys, node.value.values, strict=True):
                    if not isinstance(value, ast.Tuple) or len(value.elts) != 2:
                        continue
                    public, provider, symbol = map(_literal, (key, *value.elts))
                    if not isinstance(provider, str):
                        continue
                    refused = (
                        self._refused_import(provider, symbol, public if isinstance(public, str) else symbol)
                        if isinstance(symbol, str)
                        else descends_from_identity_impl(provider)
                    )
                    if refused or (isinstance(public, str) and public in CREDENTIAL_FUNCTIONS):
                        lines.add(value.lineno)
        if not facades:
            return lines
        used: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and ast.unparse(node.value) in facades:
                used.add(id(node.value))
                if self._refused_import("mobe.identity", node.attr, node.attr):
                    lines.add(node.lineno)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in used and ast.unparse(node) in facades:
                lines.add(node.lineno)
        return lines

    def _face_lines(self, tree: ast.Module, package: str, owner: str) -> set[int]:
        from tests.integration.native_harnesses.resident_scan import _GETTER

        lines: set[int] = set()
        guarded_locals: set[str] = set()

        def row(line: int, provider: str, symbol: str | None, public: str) -> None:
            guarded, definition = self._guarded(provider, symbol)
            if guarded:
                guarded_locals.add(public)
            if not self._listed(symbol or "", provider, symbol, public):
                lines.add(line)
            elif guarded and not (definition or "").startswith(owner):
                lines.add(line)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any(descends_from_identity_impl(alias.name) or alias.name in FACADE for alias in node.names):
                    lines.add(node.lineno)
            elif isinstance(node, ast.ImportFrom):
                provider = _provider(node, package)
                for alias in node.names:
                    if alias.name == "*" or provider in FACADE or alias.asname == "__getattr__":
                        lines.add(node.lineno)
                    else:
                        row(node.lineno, provider, alias.name, alias.asname or alias.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "__getattr__":
                if node in tree.body and ast.dump(node) != ast.dump(_GETTER):
                    lines.add(node.lineno)
            elif isinstance(node, (ast.Name, ast.Attribute, ast.Constant)):
                value = getattr(node, "id", None) or getattr(node, "attr", None) or getattr(node, "value", None)
                if isinstance(value, str) and value in CREDENTIAL_FUNCTIONS:
                    lines.add(node.lineno)
        for node in tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {item.id for item in targets if isinstance(item, ast.Name)}
            if "__getattr__" in names:
                lines.add(node.lineno)
            elif names & (_TABLES | {"__all__"}):
                try:
                    literal = None if isinstance(node, ast.AugAssign) else ast.literal_eval(node.value)
                except (TypeError, ValueError):
                    literal = None
                if literal is None:
                    lines.add(node.lineno)
                elif names & _TABLES:
                    for value, (public, (provider, symbol)) in zip(node.value.values, literal.items(), strict=True):
                        row(value.lineno, provider, symbol, public)
            elif any(isinstance(item, ast.Name) and item.id in guarded_locals for item in ast.walk(node.value or node)):
                lines.add(node.lineno)
        return lines

    def offenders(self) -> dict[str, list[int]]:
        found: dict[str, list[int]] = {}
        for relative, source in sorted(self._sources.items()):
            tree = ast.parse(source, filename=relative)
            module = "mobe." + relative.removesuffix(".py").replace("/", ".")
            package = module.rpartition(".")[0]
            owner = OWNER_FACES.get(module)
            lines = self._face_lines(tree, package, owner) if owner else self._resident_lines(tree, package)
            if lines:
                found[relative] = sorted(lines)
        return found
