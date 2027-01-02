"""Protect startup, worker delivery, migration and external admission wiring."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from .rules import LAUNCHER, MEMBER, PROTECTED_SIGNATURES, STORE, STORE_IO, TRANSPORT, Finding, argument, bindings, dotted, fingerprint, local_nodes

if TYPE_CHECKING:
    from .python import PythonSurface

PROTECTED_BODY = {
    (LAUNCHER, 'HarnessLauncher.__init__'): (
        'self._python_delivery_gate = python_delivery_gate', 'the Jev delivery gate binding'),
    (LAUNCHER, 'HarnessLauncher.start_with_observer'): (
        'if spec.harness == WORKER_HARNESS: return self._start_python_worker(spec, on_created)',
        'the Jev-only worker selection'),
    (MEMBER, '_binding'): (
        'return BoundMethod(spec, _invoke, preauthorize=partial(_admit, action))', 'the external admission binding'),
    (STORE_IO, '_DesiredStateStoreIoMixin._end_retired_runs'): (
        'if remember_replaced_sessions(self.state_db): self.save(self.load())', 'the retired session migration'),
}
ADMISSION = ("trusted_message_origin != 'connector'", 'not isinstance(port, _Verified)',
             'port.call.action != action', 'params != _arguments(port.call)')


def expression(source: str) -> str:
    return ast.dump(ast.parse(source, mode='eval').body)


def matches_call(node: ast.AST | None, name: str, **keywords: str) -> bool:
    return isinstance(node, ast.Call) and dotted(node.func) == name and all(
        any(kw.arg == key and ast.dump(kw.value) == expression(value) for kw in node.keywords)
        for key, value in keywords.items()
    )


def same_expression(node: ast.AST | None, source: str) -> bool:
    return node is not None and ast.dump(node) == expression(source)


def sole_import(body, name: str, module: str) -> ast.ImportFrom | None:
    imports = [node for node in body if isinstance(node, ast.ImportFrom) and node.module == module and not node.level
               and any(item.name == name and item.asname is None for item in node.names)]
    return imports[0] if len(imports) == 1 and len(bindings(body, name)) == 1 else None


def assignment(body, name: str) -> ast.Assign | None:
    assignments = [node for node in body if isinstance(node, ast.Assign) and
                   len(node.targets) == 1 and dotted(node.targets[0]) == name]
    return assignments[0] if len(assignments) == 1 and len(bindings(body, name)) == 1 else None


def transport_preserves(body: list[ast.stmt], module: ast.Module) -> str | None:
    gate = 'python_worker_delivery_gate'
    if not sole_import(module.body, gate, 'mobe.core.app.application.wiring.delivery_hooks') or bindings(body, gate):
        return 'the production python_worker_delivery_gate import'
    launcher_import = sole_import(body, 'HarnessLauncher', 'mobe.core.runtime.harness')
    if launcher_import is None:
        return 'the runtime HarnessLauncher import'
    actor = assignment(body, 'harness_actor')
    if actor is None or not isinstance(actor.value, ast.Call) or dotted(actor.value.func) != 'HarnessRuntimeActor':
        return 'the Jev delivery gate injection'
    launcher = argument(actor.value, 0, 'launcher')
    if not isinstance(launcher, ast.Call) or not matches_call(
        launcher, 'HarnessLauncher', python_delivery_gate=gate, worker_channel_factory='worker_channel',
        child_environment_factory='child_environment',
    ):
        return 'the Jev delivery gate injection'
    if launcher.args or any(kw.arg is None or kw.arg == 'python_worker_factory' and
                            not same_expression(kw.value, 'None') for kw in launcher.keywords):
        return 'the default Jev worker factory in production'
    port = assignment(body, 'harnesses')
    if not port or not isinstance(port.value, ast.Call) or dotted(port.value.func) != 'HarnessPortClient' or not (
        same_expression(argument(port.value, 0, 'actor'), 'harness_actor')
    ):
        return 'the wired launcher in the harness port'
    returns = [node for node in local_nodes(body) if isinstance(node, ast.Return)]
    if (returns != body[-1:] or not isinstance(returns[0], ast.Return)
            or not matches_call(returns[0].value, '_StartupGraph', harnesses='harnesses')
            or not launcher_import.lineno < actor.lineno < port.lineno < returns[0].lineno):
        return 'the wired harness port in the startup graph'
    return None


def body_preserves(path: str, owner: str, body: list[ast.stmt], module: ast.Module) -> str | None:
    body = [node for node in body if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]
    expected = PROTECTED_BODY.get((path, owner))
    if expected:
        statement, purpose = expected
        candidates = body[:1] if owner.endswith('.start_with_observer') else body
        if sum(ast.dump(node) == ast.dump(ast.parse(statement).body[0]) for node in candidates) != 1:
            return purpose
    if path == STORE:
        if not any(isinstance(lock, ast.With) and any(dotted(item.context_expr) == 'self._lock' for item in lock.items)
                   and any(isinstance(ready, ast.If) and ast.dump(ready.test) == expression('self.state_db.exists()')
                           and any(isinstance(item, ast.Expr) and matches_call(item.value, 'self._end_retired_runs')
                                   for item in ready.body) for ready in lock.body) for lock in body):
            return 'startup migration of retired runs'
    if path == TRANSPORT:
        return transport_preserves(body, module)
    if owner == 'HarnessLauncher.__init__':
        gate = assignment(body, 'self._python_delivery_gate')
        if gate is None or not same_expression(gate.value, 'python_delivery_gate'):
            return 'the Jev delivery gate binding'
        if bindings(body[:body.index(gate)], 'python_delivery_gate'):
            return 'the original python_delivery_gate parameter at the Jev binding'
        factory = assignment(body, 'self._python_worker_factory')
        if factory is None or not same_expression(factory.value, 'python_worker_factory or self._make_python_process'):
            return 'the default Jev process factory binding'
        if bindings(body[:body.index(factory)], 'python_worker_factory'):
            return 'the original python_worker_factory parameter at the Jev binding'
    if path == LAUNCHER and owner.endswith('._make_python_process'):
        if not any(isinstance(node, ast.Return) and matches_call(
            node.value, 'PythonHarnessProcess', delivery_gate='self._python_delivery_gate', on_created='on_created',
        ) and isinstance(node.value, ast.Call) and ast.dump(argument(node.value, 0, 'spec') or ast.Constant(None))
                   == expression('spec') for node in body):
            return 'the Jev worker delivery gate'
    if owner == '_admit':
        branch = body[0] if body else None
        if not (isinstance(branch, ast.If) and len(body) == 1 and not branch.orelse
                and isinstance(branch.test, ast.BoolOp) and isinstance(branch.test.op, ast.Or)):
            return 'the verified external connector refusal'
        conditions = [ast.dump(node) for node in branch.test.values]
        expected_conditions = [expression(condition) for condition in ADMISSION]
        for condition, purpose in zip(expected_conditions, ('source', 'port', 'action', 'parameter'), strict=True):
            if condition not in conditions:
                return f'the verified external connector {purpose} check'
        if conditions != expected_conditions:
            return 'the verified external connector condition order and exact set'
        refusal = branch.body[0] if len(branch.body) == 1 else None
        if not (isinstance(refusal, ast.Raise) and isinstance(refusal.exc, ast.Call)
                and dotted(refusal.exc.func) == 'DaemonRequestError' and dotted(argument(refusal.exc, 0, 'code'))
                == 'ipc_errors.CALLER_NOT_AUTHORIZED'):
            return 'the verified external connector refusal with CALLER_NOT_AUTHORIZED'
    return None


def check_protected(path: str, visitor: PythonSurface, findings: list[Finding]) -> None:
    for (source, owner), signature in PROTECTED_SIGNATURES.items():
        if path != source:
            continue
        functions = visitor.functions[owner]
        if len(functions) != 1 or fingerprint(functions[0].args) != signature:
            problem = f'changed protected function or signature {owner}'
        else:
            missing = body_preserves(path, owner, functions[0].body, visitor.tree)
            if not missing:
                continue
            problem = f'missing {missing}'
        findings.append(Finding(path, functions[0].lineno if functions else 1, problem,
                                f'keep the live behavior in {owner}'))
