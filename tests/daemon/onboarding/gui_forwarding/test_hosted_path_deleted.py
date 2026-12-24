"""Z-6b: the GUI session host forwards to the daemon through its admitted host.

The source checks cover named imports and calls in the entry and forwarding
assembly.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from mobe.kernel.impl.ipc.gui_host import GuiRuntimeHost

SOURCE = Path(__file__).resolve().parents[4] / "src" / "mobe"
CHILD_MODULES = (
    pytest.param(
        "kernel/impl/ipc/gui_host.py", {"daemon_request_once"}, id="gui_host.py"
    ),
    pytest.param(
        "gui/request/request_http/bootstrap/gui.py", {"GuiRuntimeHost"}, id="gui.py"
    ),
    pytest.param(
        "gui/host/local/__init__.py", {"open_gui_host", "RequestHttpServer"}, id="local"
    ),
    pytest.param("gui/host/__main__.py", {"LocalDaemon.open"}, id="host-entry"),
)
FORBIDDEN_NAMES = {"BootstrapRuntime", "BootstrapDispatcher", "build_daemon_application"}


@pytest.mark.parametrize(
    "member",
    ["enable_promotion", "run_promoted", "take_post_reply", "reopen_required", "stop_promoted"],
)
def test_the_gui_host_has_no_promotion_member(member):
    assert not hasattr(GuiRuntimeHost, member)


@pytest.mark.parametrize(("module", "expected_calls"), CHILD_MODULES)
def test_the_child_modules_do_not_import_the_hosted_machinery(module, expected_calls):
    tree = ast.parse((SOURCE / module).read_text(encoding="utf-8"))
    imported = {
        alias.name.rsplit(".", 1)[-1]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    assert expected_calls <= calls, (module, expected_calls - calls)
    referenced = imported | {name.rsplit(".", 1)[-1] for name in calls}
    assert not referenced.intersection(FORBIDDEN_NAMES), (module, referenced & FORBIDDEN_NAMES)
