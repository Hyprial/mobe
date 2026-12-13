# Decision record (tailnet-module-unification slice 5, 2026-12-13):
# - Verifies per-tailnet device credentials live under
#   core/edge/services/tailnet/credentials/ with public exports preserved on
#   mobe.identity and mobe.core.edge.services.tailnet, and zero compatibility
#   alias left at core/domain/cells/kinds/user/device/tailnet.
# - Verifies fresh-process import order independence (identity <-> tailnet)
#   and no-network normal login isolation (no personal tailnet created).
# - Statically enforces that raw membership_request business commands reach
#   Tailcat only through the Tailnet sidecar seam, while validating actual
#   caller scope for Tailnet offline maintenance and generic forwarding
#   transport, paired with synthetic direct-call negative controls.
"""Slice 5 credential ownership, import-order, and membership_request seam guards."""

from __future__ import annotations

import ast
import importlib
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SRC_ROOT = _REPO_ROOT / "src" / "mobe"

_CREDENTIAL_EXPORTS = (
    "TailnetAuthorityBinding",
    "TailnetCredentials",
    "TailnetAuthorityPin",
    "TailnetCredentialAssociation",
    "TailnetCredentialContext",
    "TailnetCredentialError",
    "TailnetMember",
    "TailnetMembership",
    "TailnetCredentialOperation",
    "TailnetCredentialWorkflow",
)

_TAILNET_SEAM_PATH = "core/edge/services/tailnet/sidecar/rpc.py"
_TAILNET_SEAM_SCOPE = (("class", "SidecarRpc"), ("func", "_active_rpc"))
_TAILNET_MAINTENANCE_ALLOWED: dict[
    tuple[str, tuple[tuple[str, str], ...]], tuple[str, str]
] = {
    (
        "core/edge/services/tailnet/maintenance/repin.py",
        (("class", "TailnetRepinEngine"), ("func", "prepare")),
    ): ("self.controller", "membership-status"),
    (
        "core/edge/services/tailnet/maintenance/repin.py",
        (("class", "TailnetRepinEngine"), ("func", "commit")),
    ): ("self.controller", "authority-repin"),
}
_FORWARDING_TRANSPORT_ALLOWED: dict[
    tuple[str, tuple[tuple[str, str], ...]], tuple[str, str]
] = {
    (
        "core/edge/services/forwarding/authority.py",
        (("class", "ForwardingControllerAuthority"), ("func", "_receive")),
    ): ("self._controller", "command.op"),
    (
        "core/edge/services/forwarding/supervisor.py",
        (("class", "ForwardingSidecarSupervisor"), ("func", "membership_request")),
    ): ("backend.controller", "op"),
}
_FORWARDING_TRANSPORT_PATHS = frozenset(
    path for path, _ in _FORWARDING_TRANSPORT_ALLOWED
)
_TAILNET_MAINTENANCE_PATHS = frozenset(
    path for path, _ in _TAILNET_MAINTENANCE_ALLOWED
)


def _fresh_env() -> dict[str, str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{_REPO_ROOT / 'src'}:{_REPO_ROOT}",
    }
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def _first_op_arg(call: ast.Call) -> ast.AST | None:
    if call.args:
        return call.args[0]
    return next((kw.value for kw in call.keywords if kw.arg == "op"), None)


def _first_arg_literal(call: ast.Call) -> str | None:
    arg = _first_op_arg(call)
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    return None


def _matches_receiver(func: ast.AST, expected_receiver: str) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "membership_request"
        and ast.unparse(func.value) == expected_receiver
    )


def _matches_op_expr(arg: ast.AST | None, expected_expr: str) -> bool:
    if arg is None:
        return False
    if "." in expected_expr:
        base_name, attr_name = expected_expr.split(".", 1)
        return (
            isinstance(arg, ast.Attribute)
            and isinstance(arg.value, ast.Name)
            and arg.value.id == base_name
            and arg.attr == attr_name
        )
    return isinstance(arg, ast.Name) and arg.id == expected_expr


def _is_membership_request_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name) and func.id == "membership_request":
        return True
    if isinstance(func, ast.Attribute) and func.attr == "membership_request":
        return True
    return False


def _is_membership_request_getattr(node: ast.Call) -> bool:
    func = node.func
    if not (isinstance(func, ast.Name) and func.id == "getattr"):
        return False
    if len(node.args) < 2:
        return False
    attr = node.args[1]
    return isinstance(attr, ast.Constant) and attr.value == "membership_request"


def _is_allowed_seam_getattr(node: ast.Call) -> bool:
    return (
        not node.keywords
        and len(node.args) == 3
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "supervisor"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "membership_request"
        and isinstance(node.args[2], ast.Constant)
        and node.args[2].value is None
    )


def _format_scope(scope: tuple[tuple[str, str], ...]) -> str:
    return ".".join(name for _, name in scope) or "<module>"


def _parent_scope_chain(
    tree: ast.AST,
) -> dict[ast.AST, tuple[tuple[str, str], ...]]:
    scopes: dict[ast.AST, tuple[tuple[str, str], ...]] = {}

    def walk(
        node: ast.AST,
        current: tuple[tuple[str, str], ...],
    ) -> None:
        if isinstance(node, ast.ClassDef):
            next_scope = (*current, ("class", node.name))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            next_scope = (*current, ("func", node.name))
        else:
            next_scope = current
        scopes[node] = next_scope
        for child in ast.iter_child_nodes(node):
            walk(child, next_scope)

    walk(tree, ())
    return scopes


def scan_membership_request_sites(
    sources: dict[str, str],
) -> tuple[dict[str, list[tuple[int, str]]], list[tuple[str, int, str]]]:
    """Classify every membership_request call, lookup, and reference by exact AST scope."""

    classified: dict[str, list[tuple[int, str]]] = {
        "tailnet_seam": [],
        "tailnet_maintenance": [],
        "forwarding_transport": [],
    }
    violations: list[tuple[str, int, str]] = []

    for relative, source in sorted(sources.items()):
        tree = ast.parse(source, filename=relative)
        scopes = _parent_scope_chain(tree)
        handled_call_funcs: set[int] = set()
        nodes = list(ast.walk(tree))
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            scope = scopes[node]
            scope_label = _format_scope(scope)
            if _is_membership_request_getattr(node):
                if (
                    relative == _TAILNET_SEAM_PATH
                    and scope == _TAILNET_SEAM_SCOPE
                    and _is_allowed_seam_getattr(node)
                ):
                    classified["tailnet_seam"].append(
                        (node.lineno, f"{relative}:{scope_label}")
                    )
                else:
                    violations.append(
                        (
                            relative,
                            node.lineno,
                            "direct getattr('membership_request') outside SidecarRpc._active_rpc",
                        )
                    )
                continue
            if not _is_membership_request_call(node):
                continue
            handled_call_funcs.add(id(node.func))
            if relative in _TAILNET_MAINTENANCE_PATHS:
                allowed = _TAILNET_MAINTENANCE_ALLOWED.get((relative, scope))
                literal_op = _first_arg_literal(node)
                if (
                    allowed is not None
                    and _matches_receiver(node.func, allowed[0])
                    and literal_op == allowed[1]
                ):
                    classified["tailnet_maintenance"].append(
                        (node.lineno, f"{relative}:{scope_label}({literal_op})")
                    )
                else:
                    violations.append(
                        (
                            relative,
                            node.lineno,
                            f"disallowed maintenance membership_request ({scope_label}, {literal_op!r})",
                        )
                    )
                continue
            if relative in _FORWARDING_TRANSPORT_PATHS:
                allowed = _FORWARDING_TRANSPORT_ALLOWED.get((relative, scope))
                op_arg = _first_op_arg(node)
                if (
                    allowed is not None
                    and _matches_receiver(node.func, allowed[0])
                    and _matches_op_expr(op_arg, allowed[1])
                ):
                    classified["forwarding_transport"].append(
                        (node.lineno, f"{relative}:{scope_label}({allowed[1]})")
                    )
                else:
                    violations.append(
                        (
                            relative,
                            node.lineno,
                            f"disallowed forwarding transport membership_request ({scope_label}, {_first_arg_literal(node)!r})",
                        )
                    )
                continue
            violations.append(
                (
                    relative,
                    node.lineno,
                    f"direct membership_request call outside Tailnet seam ({_first_arg_literal(node)!r})",
                )
            )
        for node in nodes:
            if id(node) in handled_call_funcs:
                continue
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "membership_request"
                and isinstance(node.ctx, ast.Load)
            ) or (
                isinstance(node, ast.Name)
                and node.id == "membership_request"
                and isinstance(node.ctx, ast.Load)
            ):
                violations.append(
                    (
                        relative,
                        node.lineno,
                        f"raw membership_request reference outside allowed call sites ({_format_scope(scopes[node])})",
                    )
                )
    return classified, violations


def _live_product_sources() -> dict[str, str]:
    return {
        path.relative_to(_SRC_ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(_SRC_ROOT.rglob("*.py"))
    }


def test_tailnet_credentials_owned_by_tailnet_service_and_exported_via_identity() -> None:
    import mobe.core.domain.cells.kinds.user.device as user_device
    import mobe.core.edge.services.tailnet as tailnet_face
    import mobe.identity as identity

    for name in _CREDENTIAL_EXPORTS:
        from_tailnet = getattr(tailnet_face, name)
        from_identity = getattr(identity, name)
        assert from_identity is from_tailnet, name
        assert from_tailnet.__module__.startswith(
            "mobe.core.edge.services.tailnet.credentials"
        ), (name, from_tailnet.__module__)
        assert name in tailnet_face.__all__
        assert name in identity.__all__
        assert not hasattr(user_device, name), name
        assert name not in user_device.__all__, name

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.core.domain.cells.kinds.user.device.tailnet")


@pytest.mark.parametrize(
    "order",
    [
        ("mobe.identity", "mobe.core.edge.services.tailnet"),
        ("mobe.core.edge.services.tailnet", "mobe.identity"),
    ],
    ids=["identity-first", "tailnet-first"],
)
def test_fresh_process_imports_succeed_in_both_orders_without_cycles(
    order: tuple[str, str],
) -> None:
    first, second = order
    code = (
        "import importlib, sys\n"
        f"m1 = importlib.import_module({first!r})\n"
        f"m2 = importlib.import_module({second!r})\n"
        "names = "
        f"{_CREDENTIAL_EXPORTS!r}\n"
        "for name in names:\n"
        "    assert getattr(m1, name) is getattr(m2, name), name\n"
        "    assert getattr(m2, name).__module__.startswith(\n"
        "        'mobe.core.edge.services.tailnet.credentials'\n"
        "    ), (name, getattr(m2, name).__module__)\n"
        "forbidden = [\n"
        "    'mobe.login',\n"
        "    'mobe.core.domain.cells.kinds.user.onboarding.worker',\n"
        "    'mobe.core.domain.cells.kinds.user.onboarding.credentials',\n"
        "]\n"
        "assert [n for n in forbidden if n in sys.modules] == []\n"
    )
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code],
        capture_output=True,
        text=True,
        env=_fresh_env(),
        cwd=str(_REPO_ROOT),
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr


def test_identity_exports_recover_existing_slot_journal_and_refuse_mismatched_pin(
    tmp_path: Path,
) -> None:
    from mobe.identity import (
        TailnetCredentialError,
        TailnetCredentials,
    )
    from tests.identity.devices.tailnet.authority.support import LocalContext, prepare

    home = tmp_path / "home"
    context = LocalContext(home)
    context.provision()
    prepared = prepare(context)

    recovered_facade = TailnetCredentials(
        home, membership=context, dial=context.dial
    )
    status = recovered_facade.inspect_journal(
        tailnet_id="tailnet-A", operation_id=prepared["operationId"]
    )
    assert status == {
        "operationId": prepared["operationId"],
        "kind": "enroll",
        "phase": "PREPARED",
        "remoteOutcome": "NOT_SENT",
    }

    bad_pin = replace(
        context.pin("tailnet-A"),
        server_public="nodekey:server-tampered",
    )
    original_membership = context.membership("tailnet-A")
    context.observations["tailnet-A"] = replace(
        original_membership, authority_pin=bad_pin
    )
    with pytest.raises(TailnetCredentialError) as caught:
        recovered_facade.runtime(tailnet_id="tailnet-A").prepare(
            kind="enroll",
            operation_id=str(uuid4()),
            expected_generation=0,
        )
    assert caught.value.code in {
        "TAILNET_MEMBER_MISMATCH",
        "TAILNET_AUTHORITY_DESCRIPTOR_CONFLICT",
    }


def test_normal_offline_login_resolution_creates_no_personal_tailnet(
    tmp_path: Path,
) -> None:
    from mobe.core.app.configuration.identity import (
        resolve_node_owner,
        write_settings_owner,
    )

    home = tmp_path / "offline-home"
    home.mkdir(mode=0o700)
    write_settings_owner("alice", mobe_home=home)
    assert resolve_node_owner({"MOBE_OWNER": ""}, mobe_home=home) == "alice"
    assert not (home / "state" / "transport" / "tailnets").exists()
    assert not (home / "secrets" / "transport" / "tailnets").exists()


def test_live_tree_routes_membership_request_only_through_tailnet_seam() -> None:
    sources = _live_product_sources()
    classified, violations = scan_membership_request_sites(sources)
    assert violations == [], violations
    assert [label for _, label in classified["tailnet_seam"]] == [
        "core/edge/services/tailnet/sidecar/rpc.py:SidecarRpc._active_rpc",
    ]
    assert [label for _, label in classified["tailnet_maintenance"]] == [
        "core/edge/services/tailnet/maintenance/repin.py:TailnetRepinEngine.prepare(membership-status)",
        "core/edge/services/tailnet/maintenance/repin.py:TailnetRepinEngine.commit(authority-repin)",
    ]
    assert [label for _, label in classified["forwarding_transport"]] == [
        "core/edge/services/forwarding/authority.py:ForwardingControllerAuthority._receive(command.op)",
        "core/edge/services/forwarding/supervisor.py:ForwardingSidecarSupervisor.membership_request(op)",
    ]


@pytest.mark.parametrize(
    ("path", "source", "expected_fragment"),
    [
        (
            "core/app/application/netendpoints/synthetic_bypass.py",
            "def bypass(supervisor):\n"
            "    return supervisor.membership_request('member-revoke', {'tailnetId': 't1'})\n",
            "outside Tailnet seam",
        ),
        (
            "core/domain/cells/kinds/org/network/synthetic_bypass.py",
            "def bypass(supervisor):\n"
            "    fn = getattr(supervisor, 'membership_request')\n"
            "    return fn('tailnet-shutdown', {'tailnetId': 't1'})\n",
            "outside SidecarRpc._active_rpc",
        ),
        (
            "core/edge/services/forwarding/supervisor.py",
            "class ForwardingSidecarSupervisor:\n"
            "    def sneaky(self, backend):\n"
            "        return backend.controller.membership_request('tailnet-shutdown', {})\n",
            "disallowed forwarding transport",
        ),
        (
            "core/edge/services/tailnet/maintenance/repin.py",
            "class TailnetRepinEngine:\n"
            "    def sneaky(self):\n"
            "        return self.controller.membership_request('member-revoke', {})\n",
            "disallowed maintenance membership_request",
        ),
        (
            "core/edge/services/forwarding/supervisor.py",
            "def sneaky(backend, op):\n"
            "    return backend.controller.membership_request(op, {})\n",
            "disallowed forwarding transport",
        ),
        (
            "core/edge/services/tailnet/maintenance/repin.py",
            "class TailnetRepinEngine:\n"
            "    def sneaky(self):\n"
            "        return self.controller.membership_request('membership-status', {})\n",
            "disallowed maintenance membership_request",
        ),
        (
            "core/app/application/netendpoints/synthetic_bypass.py",
            "def bypass(supervisor):\n"
            "    fn = supervisor.membership_request\n"
            "    return fn('member-revoke', {'tailnetId': 't1'})\n",
            "raw membership_request reference",
        ),
        (
            "core/edge/services/tailnet/maintenance/repin.py",
            "class TailnetRepinEngine:\n"
            "    def prepare(self):\n"
            "        return self.controller.membership_request('authority-repin', {})\n",
            "disallowed maintenance membership_request",
        ),
        (
            "core/edge/services/forwarding/supervisor.py",
            "class ForwardingSidecarSupervisor:\n"
            "    def leak(self, backend):\n"
            "        return backend.controller.membership_request\n",
            "raw membership_request reference",
        ),
        (
            "core/edge/services/tailnet/sidecar/rpc.py",
            "class SidecarRpc:\n"
            "    def other(self, supervisor):\n"
            "        return getattr(supervisor, 'membership_request', None)\n",
            "outside SidecarRpc._active_rpc",
        ),
        (
            "core/edge/services/forwarding/supervisor.py",
            "class ForwardingSidecarSupervisor:\n"
            "    def membership_request(self, op, params):\n"
            "        other_op = 'tailnet-shutdown'\n"
            "        return backend.controller.membership_request(other_op, params)\n",
            "disallowed forwarding transport",
        ),
        (
            "core/edge/services/forwarding/authority.py",
            "class ForwardingControllerAuthority:\n"
            "    def _receive(self, command):\n"
            "        return self._controller.membership_request('member-revoke', {})\n",
            "disallowed forwarding transport",
        ),
    ],
    ids=[
        "direct-app-business-call",
        "indirect-getattr-org-bypass",
        "literal-business-op-in-forwarding-transport",
        "disallowed-op-in-tailnet-maintenance",
        "dynamic-op-in-other-supervisor-function",
        "maintenance-status-in-other-repin-method",
        "loaded-attribute-reference-assigned-to-local",
        "authority-repin-in-wrong-repin-method",
        "loaded-attribute-leaked-from-supervisor",
        "getattr-in-wrong-sidecar-rpc-method",
        "wrong-op-var-in-supervisor-membership-request",
        "literal-op-in-authority-receive",
    ],
)
def test_membership_request_scanner_negative_controls_fail_loudly(
    path: str,
    source: str,
    expected_fragment: str,
) -> None:
    _, violations = scan_membership_request_sites({path: source})
    assert len(violations) == 1
    assert violations[0][0] == path
    assert expected_fragment in violations[0][2]
