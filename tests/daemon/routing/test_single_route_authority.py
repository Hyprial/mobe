"""One typed route owner: no parallel route maps or effect constructors.

Decision (S9-A, 2026-12-08): the session-owner lease case drove
``session.register``/``heartbeat``/``unregister`` and was deleted with them.
"""

from __future__ import annotations
from tests.support.runtime._owned_applications import owned_applications as owned_applications

import ast
from pathlib import Path

from mobe.core.app.application import DaemonApplication
from tests.daemon.startup.test_startup_event_reconciliation import _native_application_source


APPLICATION_ROOT = Path(__file__).resolve().parents[3] / 'src/mobe'


def _native_route_tree() -> ast.Module:
    """Inventory native methods, with the exact split startup phases in call order."""
    if not Path(DaemonApplication._start_runtime.__code__.co_filename).is_relative_to(APPLICATION_ROOT):
        raise RuntimeError("Native route source resolved outside the product tree")
    tree = ast.parse(_native_application_source())
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    methods = {node.name: node for node in owner.body if isinstance(node, ast.FunctionDef)}
    entry = methods["_start_runtime"]
    phases = [node.func.attr for node in ast.walk(entry) if isinstance(node, ast.Call)
              and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
              and node.func.value.id == "self"]
    expected = ["_startup_prepare_state", "_startup_open_transport", "_startup_compose_delivery_plane",
                "_startup_compose_runtime_bridge", "_startup_adopt_domain_services", "_startup_finalize_runtime"]
    if phases != expected:
        raise AssertionError(f"Unexpected native startup phases: {phases}")
    entry.body = [statement for name in phases for statement in methods[name].body]
    owner.body = [node for node in owner.body if not isinstance(node, ast.FunctionDef) or node.name not in phases]
    return tree


def test_application_has_no_parallel_persona_or_interactive_route_maps() -> None:
    tree = _native_route_tree()
    forbidden = {"_persona_routes", "_interactive_routes"}
    found = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in forbidden
    }
    assert found == set()


def test_agent_and_session_helpers_only_call_typed_route_client() -> None:
    tree = _native_route_tree()
    protected = {
        "_declare_persona_route",
        "_drop_persona_route",
        "_ensure_interactive_route",
        "_ensure_interactive_route_effect",
        "_close_interactive_route",
        "_close_interactive_route_effect",
        "_restore_persona_routes",
        "_restore_interactive_routes",
        "_expire_stale_channel_routes",
    }
    forbidden_calls = {"declare_liveliness", "ZenohInboxEndpoint", "subscribe"}
    bypasses: list[str] = []
    for function in (
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in protected
    ):
        for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
            target = call.func
            name = (
                target.attr
                if isinstance(target, ast.Attribute)
                else target.id
                if isinstance(target, ast.Name)
                else ""
            )
            if name in forbidden_calls:
                bypasses.append(f"{function.name}:{name}")
    assert bypasses == []


def test_production_restore_starts_session_route_owner_before_route_replay() -> None:
    tree = _native_route_tree()
    start_runtime = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_start_runtime"
    )
    calls = [
        node.func.attr
        for node in ast.walk(start_runtime)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {
            "_ensure_session_route_coordinator",
            "_restore_interactive_routes",
        }
    ]
    assert calls.count("_ensure_session_route_coordinator") == 1
    assert calls.index("_ensure_session_route_coordinator") < calls.index(
        "_restore_interactive_routes"
    )


def test_only_composition_factory_constructs_actor_route_effects() -> None:
    tree = _native_route_tree()
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    found: list[tuple[str, str]] = []
    for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
        target = call.func
        name = (
            target.attr
            if isinstance(target, ast.Attribute)
            else target.id
            if isinstance(target, ast.Name)
            else ""
        )
        if name not in {"declare_liveliness", "ZenohInboxEndpoint"}:
            continue
        owner: ast.AST | None = call
        function = "<module>"
        while owner in parents:
            owner = parents[owner]
            if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = owner.name
                break
        found.append((function, name))

    assert sorted(found) == [
        ("_start_runtime", "ZenohInboxEndpoint"),
        ("_start_runtime", "declare_liveliness"),
        ("register_route", "ZenohInboxEndpoint"),
        ("register_route", "declare_liveliness"),
    ]
