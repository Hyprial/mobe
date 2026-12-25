"""One unfinished lifecycle row of an old release must not stop the lifecycle work of every other Agent.

Releases 0.5.1 to 0.5.5.3.4 wrote ``executionRuntime`` into the row of a start in a virtual machine. Such a row is
refused when it is read. mobe does not read the data folder of those releases, so no user has this row from them: it
only stands for a row that cannot be read. It has the keys and the order those releases wrote; no start succeeded, so
there is no saved harness row beside it. The daemon is the real application with its real lifecycle coordinator and journal
port; only the network, the inbox and the program are stand-ins.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition import CorrelatedDomainEvents, HarnessPortClient
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleState
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.kernel import HarnessLaunchSpec
from mobe.kernel.impl.contracts.ports import PortAdmission
from tests.daemon.lifecycle.restart.test_lifecycle_restart_compensation import (
    TERMINAL_WAIT_SECONDS,
    _Inbox,
    _Launcher,
    _LocalDelivery,
    _settles,
    _Transport,
)
from tests.support.actor_hosts import module_actor_host_registry

OLD = "lifecycle-start:old"


def _old_row() -> str:
    digest = "0" * 64
    actor = "agent:owner:node-1:old"
    return json.dumps({
        "operationId": OLD, "kind": "create", "source": None,
        "target": {
            "agentName": "old", "actor": actor, "session": None,
            "route": {"route_id": actor, "liveliness_key": "live/old", "inbox_key": "inbox/old", "advertise": True},
            "harness": {
                "provider": "codex", "name": "old", "headless": True, "args": [], "ownership": "managed",
                "cwd": "/work",
                "executionRuntime": {
                    "version": 1, "kind": "smolvm", "smolvmPath": "/opt/smolvm", "smolvmSha256": digest,
                    "rootfsPath": "/opt/rootfs", "rootfsDigest": digest, "resize2fsPath": "/sbin/resize2fs",
                    "resize2fsSha256": digest, "guestCommand": ["codex"], "guestPython": "/usr/bin/python3",
                    "smolvmBundleDigest": digest,
                },
            },
        },
    }, sort_keys=True, separators=(",", ":"))


def _application(tmp_path: Path, own_daemon_application) -> DaemonApplication:
    return own_daemon_application(DaemonApplication(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock", node_id="node-1", owner="owner",
        **daemon_dependencies(),
    ))


def test_an_unfinished_virtual_machine_start_does_not_block_other_agents(tmp_path: Path, own_daemon_application) -> None:
    app = _application(tmp_path, own_daemon_application)
    with closing(sqlite3.connect(tmp_path / "state" / "lifecycle-operations.sqlite3")) as db, db:
        db.execute(
            "INSERT INTO lifecycle_operations(operation_id, request_digest, request_json, state, error, error_code, "
            "updated_at) VALUES(?, 'digest', ?, 'running', NULL, NULL, 1.0)", (OLD, _old_row()),
        )
    app._expire_previous_generation_lifecycle_state()
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(
        _Launcher(), event_sink=events, desired_state=app.desired_state,
        actor_host_fallback=module_actor_host_registry, desired_state_io_factory=DesiredStateIoPort,
        orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process,
    )
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=_Inbox(), local_delivery=_LocalDelivery(),
        harnesses=HarnessPortClient(actor, events),
    )
    manager = app._lifecycle_manager
    unfinished = {LifecycleState.RUNNING, LifecycleState.COMPENSATING}
    assert _settles(lambda: manager.crashed or manager.result(OLD).state not in unfinished)
    assert not manager.crashed, manager.last_error
    assert manager.result(OLD).state is LifecycleState.FAILED
    other = LifecycleOperation.create("other", app._lifecycle_spec(HarnessLaunchSpec("pi", "other", True)))
    assert manager.submit(other) is PortAdmission.ACCEPTED
    assert manager.wait("other", TERMINAL_WAIT_SECONDS).state is LifecycleState.COMPLETED
