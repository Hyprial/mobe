"""Keep device tool authority in the injected management adapter."""

import ast
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app import composition
from mobe.core.edge.api.request_catalog import provider_accounts
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted


def call(app, name, **params):
    return METHOD_REGISTRY.invoke(
        app, "user.provider.tools." + name, params, trusted_message_origin="ipc"
    )


def test_request_layer_does_not_own_processes_downloads_or_jobs():
    root = Path(provider_accounts.__file__).parent
    forbidden = {"subprocess", "shutil", "tempfile", "os", "urllib", "threading"}
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(item.name for item in node.names)
            if isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
            assert not isinstance(node, ast.Global), path
        assert not any(name.split(".")[0] in forbidden or ".adapters." in name for name in imports), path


def test_install_dispatches_only_to_the_approved_device_download_port():
    starts = []

    def start_tool_download(*, tool, approve):
        starts.append((tool, approve))
        return dict(operationId="example", phase="starting", received=0, total=0, reason="")

    app = SimpleNamespace(device_tools=SimpleNamespace(start_tool_download=start_tool_download))
    name = "user.provider.tools.install"
    params = {"tool": "magpie", "approve": True}
    with pytest.raises(DaemonRequestError) as denied:
        METHOD_REGISTRY.invoke(app, name, params, trusted_message_origin="agent")
    assert denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    with pytest.raises(DaemonRequestError) as invalid:
        call(app, "install", tool="magpie", approve=False)
    assert invalid.value.code == ipc_errors.INVALID_ARGUMENT
    assert not starts
    receipt = call(app, "install", **params)
    assert receipt["operationId"] == "example" and receipt["phase"] == "starting"
    assert starts == [("magpie", True)]


def test_receipt_reads_use_the_injected_manager_only_after_admission():
    reads = []

    def operation(token):
        reads.append(token)
        return dict(operationId=token, phase="downloading", received=1, total=2, reason="")

    app = SimpleNamespace(device_tools=SimpleNamespace(operation=operation))
    with pytest.raises(DaemonRequestError) as denied:
        METHOD_REGISTRY.invoke(
            app, "user.provider.tools.operation", {"operationId": "example"},
            trusted_message_origin="agent",
        )
    assert denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert not reads
    assert call(app, "operation", operationId="example")["received"] == 1
    assert reads == ["example"]


def finish(app, token):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = call(app, "operation", operationId=token)
        if result["phase"] in ("failed", "installed", "canceled"):
            return result
        time.sleep(0.01)
    pytest.fail("installation did not reach a terminal state")


@pytest.mark.parametrize("stop", [False, True])
def test_concurrent_installs_share_only_their_daemon_and_stop_before_publication(
    tmp_path, monkeypatch, stop,
):
    shutdown = threading.Event()
    app = SimpleNamespace(device_tools=composition.build_device_tools(shutdown))
    other = SimpleNamespace(device_tools=composition.build_device_tools(threading.Event()))
    from mobe.core.edge.adapters.provider.magpie import device_tools as tools

    target = tmp_path / "magpie"
    entered, release = threading.Event(), threading.Event()
    downloads = []

    def stream(asset):
        downloads.append(asset)
        entered.set()
        assert release.wait(10)
        return BytesIO(b"test")

    monkeypatch.setattr(tools, "resolve", lambda _: None)
    monkeypatch.setattr(tools, "destination", lambda: target)
    monkeypatch.setattr(tools, "release", lambda: ("linux-amd64", 4, sha256(b"test").hexdigest()))
    monkeypatch.setattr(tools, "download", stream)

    def start():
        return call(app, "install", tool="magpie", approve=True)["operationId"]

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(start), pool.submit(start)
            token = first.result(timeout=5)
            assert second.result(timeout=5) == token
        assert entered.wait(5) and downloads == ["linux-amd64"]
        for action in ("operation", "cancel"):
            with pytest.raises(DaemonRequestError) as lost:
                call(other, action, operationId=token)
            assert lost.value.code == ipc_errors.SERVICE_UNAVAILABLE
        if stop:
            shutdown.set()
        else:
            call(app, "cancel", operationId=token)
    finally:
        release.set()
    assert finish(app, token)["phase"] == "canceled"
    assert not list(tmp_path.iterdir())
    if stop:
        with pytest.raises(DaemonRequestError) as closed:
            start()
        assert closed.value.code == ipc_errors.SERVICE_UNAVAILABLE
        assert len(downloads) == 1
    else:
        retry = start()
        assert retry != token and finish(app, retry)["phase"] == "installed"
        assert target.read_bytes() == b"test"
        with pytest.raises(DaemonRequestError) as expired:
            call(app, "operation", operationId=token)
        assert expired.value.code == ipc_errors.SERVICE_UNAVAILABLE
