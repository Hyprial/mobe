"""Graph writer timeouts and overloads through the workflow request catalog."""
from mobe.core.app.actor_custody import standalone_actor_host_registry

import threading

import pytest

from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.graphs.authority import generation
from mobe.core.domain.pac.graphs.authority.commands import (
    RestartWorkflowWorker,
    StartWorkflow,
    StopWorkflowWorker,
)
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.kernel import DaemonRequestError
from tests.support.golden.app import OWNER_USER, golden_daemon as golden_daemon
from tests.daemon.ipc.contracts.workflow.control.test_producers import document


@pytest.mark.parametrize(("method", "command_type"), [
    ("workflow.start", StartWorkflow),
    ("workflow.worker.stop", StopWorkflowWorker),
    ("workflow.worker.restart", RestartWorkflowWorker),
])
@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
@pytest.mark.parametrize("overload", [False, True], ids=["pending", "overloaded"])
def test_local_writer_pending_and_overloaded(golden_daemon, monkeypatch, method, command_type, registered, overload):
    daemon = golden_daemon()
    app = daemon.app
    service = daemon.enable_workflows()
    authority = PacGraphAuthority(
        service.database, NullSender(), mailbox_capacity=1, completion_capacity=1, call_timeout=0.1,
    actor_host_fallback=standalone_actor_host_registry)
    entered = threading.Event()
    release = threading.Event()
    correlations = []
    write = generation._Generation._write

    def hold(self, command):
        if isinstance(command, command_type):
            correlations.append(command.correlation_id)
            entered.set()
            assert release.wait(5)
        return write(self, command)

    try:
        authority.attach_workflow(service)
        monkeypatch.setattr(service, "_graph_authority", authority)
        monkeypatch.setattr(generation._Generation, "_write", hold)
        if method == "workflow.start":
            params = {"actor": OWNER_USER, "yaml": document()}
        else:
            params = {"actor": OWNER_USER, "graphId": "graph", "actorName": "worker"}

        def request():
            if registered:
                return app.handle(method, params)
            if method == "workflow.start":
                return app._ipc_workflow_start(params)
            return app._ipc_workflow_worker_control(method, params)

        if overload:
            with pytest.raises(DaemonRequestError):
                request()
            assert entered.wait(3)
        with pytest.raises(DaemonRequestError) as caught:
            request()
        assert entered.wait(3)
        expected = "PAC_GRAPH_OVERLOADED" if overload else "PAC_GRAPH_PENDING"
        assert (caught.value.code, caught.value.data) == (expected, None)
    finally:
        release.set()
        settled = authority.settled_result(correlations[0], timeout=3) if correlations else None
        assert authority.close(3)
        assert settled is not None
