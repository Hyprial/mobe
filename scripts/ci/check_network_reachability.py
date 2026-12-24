#!/usr/bin/env python3
"""Conservative AST reachability gate from daemon IPC roots to network effects.

The gate resolves local/imported calls exactly and conservatively resolves
mixin and recognized injected-port calls when receiver types are unknown.
A parameter or ``self`` attribute annotated with an in-tree class resolves to
that class's own method, unless the class is extended, is a Protocol/ABC, or
lacks a concrete definition; those keep the conservative name fallback.
Relative imports in a package ``__init__`` resolve against the package itself,
so re-exported annotations reach the defining module. OrgNetworkService receives
an OrgFs protocol in its constructor. Its storage calls also reach matching
replicated-space implementations when the method name is common elsewhere.
Migrated workflow and PAC callbacks are resolved at the exact
``MethodRegistry.invoke`` call to ``binding.handler``.
Existing root/caller/boundary paths live in a reviewed baseline; only a newly
reachable path fails CI. Runtime owner tracing covers dynamic protocol dispatch
that this stdlib-only graph cannot resolve.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict, deque
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any


DEFAULT_BASELINE = Path("scripts/ci/network-reachability-baseline.json")
IPC_MODULE = "mobe.core.edge.api.ipc.router"
IPC_ROOT_SUFFIX = "._IpcDispatchMixin.handle"
METHOD_REGISTRY_TYPE = "mobe.core.edge.api.request_catalog.registry.MethodRegistry"
REGISTRY_INVOKE = f"{METHOD_REGISTRY_TYPE}.invoke"
IMPORTED_RECEIVER_TYPES = {
    "mobe.core.edge.api.request_catalog.METHOD_REGISTRY": METHOD_REGISTRY_TYPE,
    "mobe.core.edge.api.request_catalog.agent.member.REPORT_REGISTRY": METHOD_REGISTRY_TYPE,
}
REGISTRY_HANDLERS = frozenset(
    f"mobe.core.edge.api.request_catalog.{path}"
    for path in (
        "workflow.control._handle_dispatch_matrix_resolve",
        "workflow.control._handle_workflow_remote_current",
        "workflow.control._handle_workflow_worker_stop",
        "workflow.control._handle_workflow_worker_restart",
        "workflow.control._handle_workflow_start",
        "workflow.control._handle_workflow_plan",
        "workflow.control._handle_workflow_expansion_plan",
        "workflow.control._handle_workflow_complete",
        "workflow.control._handle_workflow_fail",
        "workflow.state._handle_workflow_status",
        "workflow.state._handle_workflow_node_inspect",
        "workflow.state._handle_workflow_cancel",
        "workflow.state._handle_workflow_history_status",
        "pac_control._handle_pac_flag_set",
        "pac_control._handle_pac_flag_reset",
        "pac_control._handle_pac_graph_activate",
        "pac_control._handle_pac_graph_close",
        "pac_control._handle_pac_actor_stop",
        "maintenance.controls._handle_autoupdate_trigger",
        "maintenance.controls._handle_down",
        "maintenance.process_status._handle_ps",
        "restore_light._handle_ping",
        "restore_light._handle_shutdown",
        "worker_relay._handle_worker_channel_request",
    )
)
ORG_NETWORK_SERVICE = "mobe.core.domain.cells.kinds.org.network.service.OrgNetworkService"
REPLICATED_SPACES = "mobe.core.edge.adapters.storage.replicated_spaces."

# Exact effect ports from network-daemon-decoupling §8.2.  Calls through an
# injected receiver resolve conservatively to every matching method name.
BOUNDARIES = frozenset(
    {
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.put",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.get",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.query",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.reconfigure_connect",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.subscribe",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.declare_queryable",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.declare_query_handler",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.get_liveliness",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.declare_liveliness",
        "mobe.core.edge.adapters.transport.transport.zenoh.transport.ZenohTransport.observe_liveliness",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.put",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.get",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.query",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.reconfigure_connect",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.subscribe",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.declare_queryable",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.declare_query_handler",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.get_liveliness",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.declare_liveliness",
        "mobe.core.edge.adapters.transport.transport.native.adapter.RustTransport.observe_liveliness",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority._call",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.put",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.get",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.query",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.reconfigure_connect",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.subscribe",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.declare_queryable",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.declare_query_handler",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.get_liveliness",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.declare_liveliness",
        "mobe.core.edge.adapters.transport.transport.session_actor.TransportSessionAuthority.observe_liveliness",
        "mobe.core.edge.services.forwarding.authority.ForwardingControllerAuthority._call",
        "mobe.core.edge.services.forwarding.controller.ForwardingSidecarController._send",
        "mobe.core.edge.services.forwarding.controller.ForwardingSidecarController._request",
        "mobe.core.domain.messaging.dispatch.remote.wire.RemoteWire.call",
        "mobe.core.edge.adapters.platform.lark.outbound.gateway.GatewayIoAuthority._call",
        "mobe.core.edge.adapters.platform.lark.outbound.gateway.GatewayIoAuthority.send_chat",
        "mobe.core.edge.adapters.platform.lark.outbound.gateway.GatewayIoAuthority.send_chat_file",
        "mobe.core.edge.adapters.platform.lark.outbound.gateway.GatewayIoAuthority.send_chat_image",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.bot_info",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.list_chats_page",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.list_chat_members_page",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.add_reaction",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.send_chat",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.send_chat_file",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.send_chat_image",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.clear_reaction",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.reply",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.get_message",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.get_inbound_message",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.download_message_resource",
        "mobe.core.edge.adapters.platform.lark.outbound.sdk.LarkSdkGateway.list_chat_messages",
    }
)


@dataclass(frozen=True, slots=True)
class Function:
    name: str
    module: str
    path: str
    line: int
    calls: tuple[ast.expr, ...]
    receivers: tuple[tuple[str, ast.expr], ...] = ()
    bases: tuple[ast.expr, ...] = ()
    abstract: bool = False


@dataclass(frozen=True, slots=True)
class ClassIndex:
    subclassed: frozenset[str]
    dispatching: frozenset[str]


DISPATCHING_BASES = {"ABC", "ABCMeta", "Protocol"}


class _Calls(ast.NodeVisitor):
    def __init__(self) -> None:
        self.values: list[ast.expr] = []

    def visit_Call(self, node: ast.Call) -> None:
        self.values.append(node.func)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return


class _Definitions(ast.NodeVisitor):
    def __init__(self, module: str, path: str, *, package: bool = False) -> None:
        self.module = module
        self.path = path
        self.anchor = f"{module}.__init__" if package else module
        self.scope: list[str] = []
        self.classes: list[tuple[tuple[ast.expr, ...], dict[str, ast.expr]] | None] = []
        self.functions: list[Function] = []
        self.imports: dict[str, str] = {}

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports[alias.asname or alias.name.split(".")[0]] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module is None:
            return
        module = _absolute_import(self.anchor, node.module, node.level)
        for alias in node.names:
            if alias.name != "*":
                self.imports[alias.asname or alias.name] = f"{module}.{alias.name}"

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        bases = (*node.bases, *(keyword.value for keyword in node.keywords if keyword.arg == "metaclass"))
        self.scope.append(node.name)
        self.classes.append((tuple(bases), _attribute_annotations(node)))
        for child in node.body:
            self.visit(child)
        self.classes.pop()
        self.scope.pop()

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        qualified = ".".join((self.module, *self.scope, node.name))
        calls = _Calls()
        for child in node.body:
            calls.visit(child)
        owner = self.classes[-1] if self.classes else None
        arguments = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
        receivers = {
            argument.arg: argument.annotation
            for argument in arguments
            if argument.annotation is not None and argument.arg not in {"self", "cls"}
        }
        if owner is not None:
            receivers.update(owner[1])
        self.functions.append(
            Function(
                qualified,
                self.module,
                self.path,
                node.lineno,
                tuple(calls.values),
                tuple(receivers.items()),
                owner[0] if owner is not None else (),
                _is_abstract(node),
            )
        )
        self.scope.append(node.name)
        self.classes.append(None)
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.visit(child)
        self.classes.pop()
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)


def _absolute_import(current: str, imported: str, level: int) -> str:
    if level == 0:
        return imported
    parts = current.split(".")[:-level]
    return ".".join((*parts, imported)) if imported else ".".join(parts)


def _module(root: Path, path: Path) -> str:
    relative = path.relative_to(root / "src")
    parts = list(relative.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _attribute(value: ast.expr) -> tuple[str, ...] | None:
    parts: list[str] = []
    current = value
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return tuple(reversed(parts))


def _attribute_annotations(node: ast.ClassDef) -> dict[str, ast.expr]:
    """Class-body ``name: T`` fields and ``self.name: T`` assignments in its methods."""

    annotations: dict[str, ast.expr] = {}
    for child in node.body:
        if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
            annotations[f"self.{child.target.id}"] = child.annotation
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for statement in ast.walk(child):
                target = getattr(statement, "target", None)
                if (
                    isinstance(statement, ast.AnnAssign)
                    and isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in {"self", "cls"}
                ):
                    annotations.setdefault(f"self.{target.attr}", statement.annotation)
    return annotations


def _is_abstract(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """An ``abstractmethod`` or a body that is only a docstring, ``...``, ``pass`` or ``raise NotImplementedError``."""

    for decorator in node.decorator_list:
        parts = _attribute(decorator)
        if parts is not None and parts[-1] == "abstractmethod":
            return True
    for statement in node.body:
        if isinstance(statement, ast.Pass):
            continue
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
            continue
        if isinstance(statement, ast.Raise) and statement.exc is not None:
            raised = statement.exc.func if isinstance(statement.exc, ast.Call) else statement.exc
            if isinstance(raised, ast.Name) and raised.id == "NotImplementedError":
                continue
        return False
    return True


def _resolve_type(annotation: ast.expr, module: str, aliases: dict[str, str]) -> str | None:
    """Name the single class an annotation denotes; ``T | None`` and ``Optional[T]`` count as ``T``."""

    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        members = [
            member
            for member in (annotation.left, annotation.right)
            if not (isinstance(member, ast.Constant) and member.value is None)
        ]
        return _resolve_type(members[0], module, aliases) if len(members) == 1 else None
    if isinstance(annotation, ast.Subscript):
        parts = _attribute(annotation.value)
        if parts is not None and parts[-1] == "Optional":
            return _resolve_type(annotation.slice, module, aliases)
        return None
    parts = _attribute(annotation)
    if parts is None:
        return None
    imported = aliases.get(parts[0])
    return ".".join((imported, *parts[1:])) if imported else ".".join((module, *parts))


def _canonical(name: str | None, imports: dict[str, dict[str, str]]) -> str | None:
    """Follow package re-exports such as ``from .ports import Owner`` to the defining module."""

    seen: set[str] = set()
    while name is not None and name not in seen:
        seen.add(name)
        module, _, attribute = name.rpartition(".")
        target = imports.get(module, {}).get(attribute)
        if target is None:
            return name
        name = target
    return name


def _class_index(functions: dict[str, Function], imports: dict[str, dict[str, str]]) -> ClassIndex:
    """Classes that are extended in the tree, and Protocol/ABC classes that only declare methods."""

    subclassed: set[str] = set()
    dispatching: set[str] = set()
    for function in functions.values():
        owner = function.name.rsplit(".", 1)[0]
        for base in function.bases:
            target = base.value if isinstance(base, ast.Subscript) else base
            resolved = _canonical(
                _resolve_type(target, function.module, imports.get(function.module, {})), imports
            )
            if resolved is None:
                continue
            subclassed.add(resolved)
            if resolved.rsplit(".", 1)[-1] in DISPATCHING_BASES:
                dispatching.add(owner)
    return ClassIndex(frozenset(subclassed), frozenset(dispatching))


def _annotated_target(
    function: Function,
    parts: tuple[str, ...],
    functions: dict[str, Function],
    imports: dict[str, dict[str, str]],
    classes: ClassIndex | None,
) -> str | None:
    """Resolve ``param.m()`` or ``self.attr.m()`` through an annotation to one concrete in-tree method."""

    if classes is None:
        return None
    aliases = imports.get(function.module, {})
    if len(parts) == 2 and parts[0] not in {"self", "cls"}:
        key = parts[0]
    elif len(parts) == 3 and parts[0] in {"self", "cls"}:
        key = f"self.{parts[1]}"
    else:
        return None
    annotation = dict(function.receivers).get(key)
    owner = _canonical(_resolve_type(annotation, function.module, aliases), imports) if annotation is not None else None
    if owner is None or owner in classes.subclassed or owner in classes.dispatching:
        return None
    target = f"{owner}.{parts[-1]}"
    method = functions.get(target)
    return target if method is not None and not method.abstract else None


def _load(root: Path) -> tuple[dict[str, Function], dict[str, dict[str, str]], list[dict[str, Any]]]:
    functions: dict[str, Function] = {}
    imports: dict[str, dict[str, str]] = {}
    errors: list[dict[str, Any]] = []
    source = root / "src" / "mobe" / "core"
    if not source.is_dir():
        return functions, imports, [{"kind": "missing-source", "path": str(source)}]
    for path in sorted(source.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        module = _module(root, path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (OSError, SyntaxError, UnicodeError) as error:
            errors.append({"kind": "parse-error", "path": relative, "detail": str(error)})
            continue
        collector = _Definitions(module, relative, package=path.name == "__init__.py")
        collector.visit(tree)
        imports[module] = collector.imports
        for function in collector.functions:
            functions[function.name] = function
    return functions, imports, errors


def _resolve_calls(
    function: Function,
    *,
    functions: dict[str, Function],
    imports: dict[str, dict[str, str]],
    by_short_name: dict[str, set[str]],
    classes: ClassIndex | None = None,
) -> set[str]:
    edges: set[str] = set()
    aliases = imports.get(function.module, {})
    boundary_names = {name.rsplit(".", 1)[-1] for name in BOUNDARIES}
    ambiguous_names = {"_call", "_request", "call", "get", "put", "query"}
    network_receiver_names = {
        "casdoor", "forwarding", "gateway", "lark", "mesh", "remote",
        "route", "session", "sidecar", "transport", "wire", "zenoh",
    }
    unambiguous_receiver_names = {
        "casdoor", "forwarding", "gateway", "mesh", "sidecar", "transport", "wire",
    }
    for call in function.calls:
        if isinstance(call, ast.Name):
            imported = aliases.get(call.id)
            local = f"{function.module}.{call.id}"
            if imported in functions:
                edges.add(imported)
            if local in functions:
                edges.add(local)
            continue
        parts = _attribute(call)
        if parts is None:
            continue
        if function.name == REGISTRY_INVOKE and parts == ("binding", "handler"):
            edges.update(REGISTRY_HANDLERS)
        imported = aliases.get(parts[0])
        if imported is not None:
            receiver = IMPORTED_RECEIVER_TYPES.get(imported)
            if receiver is not None:
                resolved_method = ".".join((receiver, *parts[1:]))
                if resolved_method in functions:
                    edges.add(resolved_method)
                    continue
            exact = ".".join((imported, *parts[1:]))
            if exact in functions:
                edges.add(exact)
        annotated = _annotated_target(function, parts, functions, imports, classes)
        if annotated is not None:
            edges.add(annotated)
            continue
        candidates = by_short_name.get(parts[-1], set())
        if function.name.rpartition(".")[0] == ORG_NETWORK_SERVICE and parts[:-1] == ("self", "_fs"):
            edges.update(method for method in candidates if method.startswith(REPLICATED_SPACES))
        if len(parts) == 2 and parts[0] in {"self", "cls"}:
            same_owner = f"{function.name.rsplit('.', 1)[0]}.{parts[-1]}"
            if same_owner in functions:
                edges.add(same_owner)
            elif parts[-1] not in ambiguous_names:
                edges.update(candidates)
            continue
        receiver_names = {
            component.lower().strip("_") for component in parts[:-1]
        }
        owner_receiver = parts[0] in {"self", "cls"} and (
            receiver_names & network_receiver_names
        )
        specific_receiver = receiver_names & unambiguous_receiver_names
        typed = _typed_receiver(parts, candidates)
        if typed is not None:
            edges.add(typed)
        if parts[-1] in boundary_names and (owner_receiver or specific_receiver):
            edges.update(candidates & BOUNDARIES)
        elif parts[-1] not in ambiguous_names and len(candidates) <= 8:
            edges.update(candidates)
    return edges


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _typed_receiver(parts: tuple[str, ...], candidates: set[str]) -> str | None:
    """Resolve ``self._remote_workflow.admit`` to ``RemoteWorkflow.admit``.

    An owned attribute named after its class is resolved exactly, whatever
    the number of same-named methods elsewhere: the short-name fallback
    below drops any name with more than eight definitions, so a merge that
    only adds unrelated ``admit`` methods would otherwise erase a reviewed
    IPC -> network path (release/v0.5.5.4 x intg/cell-model added three).
    """

    if len(parts) < 3 or parts[0] not in {"self", "cls"}:
        return None
    attribute = parts[-2].strip("_").lower()
    typed = {
        candidate
        for candidate in candidates
        if _snake(candidate.rsplit(".", 2)[-2]) == attribute
    }
    return next(iter(typed)) if len(typed) == 1 else None


def _fingerprint(root: str, caller: str, boundary: str) -> str:
    return hashlib.sha256(f"{root}\0{caller}\0{boundary}".encode()).hexdigest()


def _load_baseline(path: Path) -> frozenset[str]:
    if not path.is_file():
        return frozenset()
    value = json.loads(path.read_text(encoding="utf-8"))
    rows = value.get("violations", []) if isinstance(value, dict) else []
    return frozenset(
        row["fingerprint"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("fingerprint"), str)
    )


def scan(
    root: Path,
    *,
    baseline: frozenset[str] | None = None,
    baseline_path: Path | None = None,
    require_boundaries: bool = False,
) -> dict[str, Any]:
    """Report IPC-to-network paths; ``require_boundaries`` also fails on boundaries with no definition."""
    root = root.resolve()
    functions, imports, errors = _load(root)
    by_short_name: dict[str, set[str]] = defaultdict(set)
    for name in functions:
        by_short_name[name.rsplit(".", 1)[-1]].add(name)
    classes = _class_index(functions, imports)
    graph = {
        name: _resolve_calls(
            function,
            functions=functions,
            imports=imports,
            by_short_name=by_short_name,
            classes=classes,
        )
        for name, function in functions.items()
    }
    missing_handlers = graph.get(REGISTRY_INVOKE, set()) - functions.keys()
    errors.extend({"kind": "missing-registry-handler", "handler": name} for name in sorted(missing_handlers))
    roots = sorted(
        name
        for name in functions
        if name.startswith(IPC_MODULE + ".") and name.endswith(IPC_ROOT_SUFFIX)
    )
    if not roots and not errors:
        errors.append({"kind": "missing-ipc-root", "root": IPC_MODULE + IPC_ROOT_SUFFIX})
    configured_boundaries = BOUNDARIES & functions.keys()
    violations: list[dict[str, Any]] = []
    for root_name in roots:
        pending: deque[tuple[str, tuple[str, ...]]] = deque([(root_name, (root_name,))])
        visited = {root_name}
        while pending:
            current, path = pending.popleft()
            for called in sorted(graph.get(current, ())):
                if called in configured_boundaries:
                    function = functions[called]
                    violations.append(
                        {
                            "kind": "network-reachable-from-ipc",
                            "fingerprint": _fingerprint(root_name, current, called),
                            "root": root_name,
                            "caller": current,
                            "boundary": called,
                            "boundarySite": f"{function.path}:{function.line}",
                            "path": [*path, called],
                        }
                    )
                elif called not in visited:
                    visited.add(called)
                    pending.append((called, (*path, called)))
    violations.sort(key=lambda row: (row["root"], row["boundary"], row["caller"]))
    if baseline is None:
        selected_path = baseline_path or root / DEFAULT_BASELINE
        baseline = _load_baseline(selected_path)
    known = [row for row in violations if row["fingerprint"] in baseline]
    new = [row for row in violations if row["fingerprint"] not in baseline]
    stale = sorted(baseline - {row["fingerprint"] for row in violations})
    stale_failures = [
        {"kind": "stale-baseline", "fingerprint": fingerprint}
        for fingerprint in stale
    ]
    missing = sorted(BOUNDARIES - functions.keys()) if require_boundaries else []
    missing_failures = [{"kind": "missing-boundary", "boundary": name} for name in missing]
    failures = [*errors, *new, *stale_failures, *missing_failures]
    return {
        "status": "PASS" if not failures else "FAIL",
        "filesScanned": len({function.path for function in functions.values()}),
        "functionsScanned": len(functions),
        "ipcRoots": roots,
        "configuredBoundaryCount": len(configured_boundaries),
        "missingBoundaryCount": len(missing),
        "knownViolationCount": len(known),
        "newViolationCount": len(new),
        "staleBaselineCount": len(stale),
        "staleBaseline": stale,
        "violations": failures,
        "knownViolations": known,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    baseline_path = args.baseline
    if baseline_path is not None and not baseline_path.is_absolute():
        baseline_path = args.root / baseline_path
    report = scan(args.root, baseline_path=baseline_path, require_boundaries=True)
    output = {key: value for key, value in report.items() if key != "knownViolations"}
    print(json.dumps(output, sort_keys=True, separators=(",", ":")))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
