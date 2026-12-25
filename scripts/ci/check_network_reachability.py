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

A second rule guards the daemon's ready path (d-boot-without-agents): from
``run()`` up to the accept loop, and on the restore thread up to
``self._restore_done.set()``, nothing may touch an Agent, an adapter or the
terminal host. ``READY_ALLOWED`` names the two hand-overs that only post to the
harness actor's inbox or wait for its acceptance, never for an Agent. This rule
has no baseline. It follows direct calls, functions passed to
``READY_RUNNERS``, lambdas, and imports written inside functions. Not followed,
because serving does not wait for them: a callback registered for later, a
thread that does not itself open the gate, and an ``except`` block that ends by
raising (startup has failed). Known limit: a bound method kept in a variable and
called through it is not followed. ``agent_request`` dispatches by method name, so
on this path it may only create an Agent record (``READY_REQUEST``).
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

READY_ROOT = "mobe.core.app.application.startup._StartupMixin.run"
READY_APPLICATION = "mobe.core.app.application."
READY_PORTS = frozenset({"_harnesses", "_lark_client", "_lifecycle_manager"})
READY_HANDOVER = ("_harnesses", "register_restore")
READY_ALLOWED = frozenset({READY_HANDOVER, ("_harnesses", "submit_restore_eligibility")})
READY_REQUEST = ("agent_request", "agent.create")
READY_TERMINAL_HOST = frozenset(
    {
        "mobe.core.app.terminals.members.member_supervisor",
        "mobe.core.app.terminals.client.rpc.HcClient",
    }
)
READY_RUNNERS = frozenset({"step", "_startup_step", "_construct_or_rollback"})
READY_ENDS = frozenset({("self", "_serve"), ("self", "_restore_done", "set")})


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


class _ReadyBody(ast.NodeVisitor):
    """Names one function calls or runs, and the ports it touches, before serving starts."""

    def __init__(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.ports: list[tuple[int, str, str]] = []
        self.imports: dict[str, str] = {}
        self.aliases: dict[str, str] = {}
        self.nested: dict[str, ast.AST] = {}
        self.ended = False
        self.gated_threads: list[tuple[str, ...]] = []
        self.requests: list[tuple[int, str]] = []
        self.end = _ready_end(node)
        for child in ast.walk(node):
            if isinstance(child, ast.ImportFrom) and child.module and not child.level:
                for alias in child.names:
                    self.imports[alias.asname or alias.name] = f"{child.module}.{alias.name}"
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child is not node:
                self.nested[child.name] = child
            elif isinstance(child, ast.Assign) and _ready_port(child.value) is not None:
                for target in child.targets:
                    if isinstance(target, ast.Name):
                        self.aliases[target.id] = _ready_port(child.value)
        self._body(node)

    def _body(self, node: ast.AST) -> None:
        for statement in getattr(node, "body", ()):
            self.visit(statement)

    def visit(self, node: ast.AST) -> None:
        if self.end is not None and _position(node) >= self.end:
            self.ended = True
            return
        super().visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        """A block that opens the gate may fail before it does: its handlers count."""

        self.generic_visit(node)
        last = node.body[-1]
        if self.end is None or not (
            _position(node.body[0]) <= self.end <= (last.end_lineno, last.end_col_offset)
        ):
            return
        end, self.end = self.end, None
        for handler in node.handlers:
            self.visit(handler)
        self.end = end

    visit_TryStar = visit_Try

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if not isinstance(node.body[-1], ast.Raise):
            self.generic_visit(node)

    def _run(self, value: ast.expr) -> None:
        parts = _attribute(value)
        if parts is not None:
            self._target(parts)

    def _target(self, parts: tuple[str, ...]) -> None:
        if len(parts) == 1 and parts[0] in self.nested:
            self._body(self.nested.pop(parts[0]))
        else:
            self.calls.append(parts)

    def visit_Call(self, node: ast.Call) -> None:
        parts = _attribute(node.func)
        if parts is not None:
            port = self._port(parts[:-1])
            if port is not None:
                self.ports.append((node.lineno, port, parts[-1]))
            else:
                self._target(parts)
            if parts[-1] in READY_RUNNERS:
                for argument in (*node.args, *(keyword.value for keyword in node.keywords)):
                    self._run(argument)
            if parts[-1] == "Thread":
                for keyword in node.keywords:
                    target = _attribute(keyword.value) if keyword.arg == "target" else None
                    if target is not None:
                        self.gated_threads.append(target)
            if parts[-1] == READY_REQUEST[0]:
                first = node.args[0] if node.args else None
                method = first.value if isinstance(first, ast.Constant) else "a computed method"
                if method != READY_REQUEST[1]:
                    self.requests.append((node.lineno, f"{READY_REQUEST[0]}({method})"))
        elif isinstance(node.func, ast.Call) and _attribute(node.func.func) == ("getattr",):
            looked_up = node.func.args
            port = self._port(_attribute(looked_up[0]) or ())
            if port is not None:
                name = looked_up[1].value if isinstance(looked_up[1], ast.Constant) else "a computed name"
                self.ports.append((node.lineno, port, str(name)))
        self.generic_visit(node)

    def _port(self, receiver: tuple[str, ...]) -> str | None:
        if len(receiver) == 1:
            return self.aliases.get(receiver[0])
        return receiver[1] if len(receiver) == 2 and receiver[1] in READY_PORTS else None


def _position(node: ast.AST) -> tuple[int, int]:
    return getattr(node, "lineno", 0), getattr(node, "col_offset", 0)


def _ready_end(node: ast.AST) -> tuple[int, int] | None:
    """The place that surely opens the gate: not one in a branch, a loop or a nested function."""

    for statement in getattr(node, "body", ()):
        if isinstance(statement, (ast.Try, ast.With, ast.AsyncWith)):
            end = _ready_end(statement)
            if end is not None:
                return end
        elif (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Call)
            and _attribute(statement.value.func) in READY_ENDS
        ):
            return _position(statement)
    return None


def _ready_port(value: ast.expr) -> str | None:
    parts = _attribute(value) or ()
    return parts[1] if len(parts) == 2 and parts[1] in READY_PORTS else None


def _ready_functions(root: Path) -> dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, str, str]]:
    found: dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, str, str]] = {}
    for path in sorted((root / "src" / "mobe" / "core").rglob("*.py")):
        module = _module(root, path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeError):
            continue
        pending = [(module, child) for child in tree.body]
        while pending:
            prefix, node = pending.pop()
            if isinstance(node, ast.ClassDef):
                pending.extend((f"{prefix}.{node.name}", child) for child in node.body)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found[f"{prefix}.{node.name}"] = (node, module, path.relative_to(root).as_posix())
    return found


def scan_ready_path(root: Path) -> dict[str, Any]:
    """Report every Agent, adapter or terminal-host use that serving would wait for."""

    root = root.resolve()
    _functions, imports, _errors = _load(root)
    bodies = _ready_functions(root)
    methods: dict[str, set[str]] = defaultdict(set)
    for name in bodies:
        owner, _, short = name.rpartition(".")
        if name.startswith(READY_APPLICATION) and owner.rpartition(".")[2][:1] in {"_", "D"}:
            methods[short].add(name)
    violations: list[dict[str, Any]] = []
    ends: set[str] = set()
    handed_over = False
    pending: deque[tuple[str, tuple[str, ...]]] = deque()
    if READY_ROOT in bodies:
        pending.append((READY_ROOT, (READY_ROOT,)))
    visited = {READY_ROOT}
    while pending:
        current, path = pending.popleft()
        node, module, source = bodies[current]
        body = _ReadyBody(node)
        if body.ended:
            ends.add(current)

        def report(line: int, use: str) -> None:
            violations.append(
                {"kind": "ready-path-waits", "site": f"{source}:{line}", "use": use, "path": [*path, use]}
            )

        for line, port, method in body.ports:
            handed_over = handed_over or (port, method) == READY_HANDOVER
            if (port, method) not in READY_ALLOWED:
                report(line, f"{port}.{method}")
        for line, request in body.requests:
            report(line, request)
        aliases = {**imports.get(module, {}), **body.imports}
        gated = [
            parts
            for parts in body.gated_threads
            if any(_ready_end(bodies[name][0]) for name in methods.get(parts[-1], ()))
        ]
        for parts in [*body.calls, *gated]:
            if parts[-1] == READY_REQUEST[0]:
                continue
            if len(parts) == 2 and parts[0] in {"self", "app"}:
                targets = methods.get(parts[1], set())
            else:
                head = aliases.get(parts[0], f"{module}.{parts[0]}")
                name = _canonical(".".join((head, *parts[1:])), imports)
                if name in READY_TERMINAL_HOST:
                    report(node.lineno, name)
                    continue
                targets = {name} & bodies.keys()
            for target in sorted(targets - visited):
                visited.add(target)
                pending.append((target, (*path, target)))
    for missing in sorted(READY_TERMINAL_HOST - _class_or_function_names(bodies)):
        violations.append({"kind": "missing-terminal-host", "use": missing})
    if READY_ROOT not in ends or len(ends) != 2 or not handed_over:
        violations.append(
            {"kind": "ready-path-not-followed", "ends": sorted(ends), "handedOver": handed_over}
        )
    return {
        "status": "PASS" if not violations else "FAIL",
        "functionsFollowed": len(visited),
        "violations": violations,
    }


def _class_or_function_names(bodies: dict[str, Any]) -> set[str]:
    return set(bodies) | {name.rpartition(".")[0] for name in bodies}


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
    ready = scan_ready_path(args.root)
    output["readyPath"] = ready
    print(json.dumps(output, sort_keys=True, separators=(",", ":")))
    return 0 if report["status"] == ready["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
