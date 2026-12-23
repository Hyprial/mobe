"""Three-pane org network status projections."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.status.view import (
    NETWORK_PANE_TIMEOUT_SECONDS,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.domain.cells.kinds.org.org_directory import DirectoryDevice, directory_owner_principal
from tests.daemon.org.network.test_org_network_service import (
    FakeFs,
    NODE_ID,
    _service,
    home as home,
)
from tests.support.runtime.parked_calls import (
    ParkedCall,
    assert_reached,
    assert_still_parked,
    release,
    returns_while_parked,
)


def test_network_shows_three_panes_with_sources_and_masks_addresses(
    home: Path,
) -> None:
    fs = FakeFs()
    service = _service(fs, home)
    service.create("group-acme")
    status = {
        "policy": "auto",
        "endpoints": ["tcp/127.0.0.1:41001"],
        "dialed": [],
        "restartRequired": True,
        "lastPoll": {"ok": True},
        "connectionTelemetry": {"ringCapacity": 16, "slots": []},
        "derpMapURL": "https://derpmap.example/map.json",
        "derpMapSource": "configured",
        "peers": [{"peer": "node-b", "endpoint": "tcp/127.0.0.1:41001", "dialed": False}],
    }
    view = _service(fs, home, forwarding_status=lambda: status).network()
    assert view["orgs"] == ["group-acme"]
    own = [d for d in view["directory"]["group-acme"] if d["deviceId"] == NODE_ID]
    assert own and "address" not in own[0] and own[0]["addressPresent"] is True
    assert view["mappedPeers"] == status["peers"]
    assert view["sidecar"]["restartRequired"] is True
    assert view["sidecar"]["connectionTelemetry"] == status["connectionTelemetry"]
    assert view["sidecar"]["derpMapURL"] == status["derpMapURL"]
    assert view["sidecar"]["derpMapSource"] == status["derpMapSource"]
    assert view["sources"] == {
        "directory": "orgfs",
        "mappedPeers": "forwarding-sidecar",
        "sidecar": "forwarding-sidecar",
    }
    # A single-org view answers with exactly that org.
    assert _service(fs, home).network("group-acme")["orgs"] == ["group-acme"]


def test_network_returns_directory_when_sidecar_status_hangs(home: Path) -> None:
    """A hung sidecar status costs its own panes only; the directory still answers.

    #1975: judged by events, not by a stopwatch.  The status call is parked
    until this test releases it, so it cannot end on its own, and the view
    must come back while it is still parked.  A slower machine therefore
    changes only when the view comes back.  A product that waits for the
    status would not return within the guard's bound, which fails with the
    status call's state instead of hanging the run.
    """

    status = ParkedCall()

    def hung_status() -> dict[str, Any]:
        status()
        return {"peers": []}

    fs = FakeFs()
    service = _service(fs, home)
    service.create("group-acme")
    hung = _service(fs, home, forwarding_status=hung_status)
    try:
        view = returns_while_parked(
            hung.network,
            parked=status,
            patience=NETWORK_PANE_TIMEOUT_SECONDS,
            patience_name="NETWORK_PANE_TIMEOUT_SECONDS",
        )
        assert_still_parked(status, "sidecar status")
    finally:
        release(status)
    assert_reached(status, "sidecar status")
    assert view["directory"]["group-acme"]
    assert view["paneStatus"]["directory"] == {"available": True}
    unavailable = {"available": False, "reason": "timeout"}
    assert view["paneStatus"]["mappedPeers"] == unavailable
    assert view["paneStatus"]["sidecar"] == unavailable


def test_network_reports_directory_rows_that_have_not_arrived(home: Path) -> None:
    """A row still on its way is "not caught up", not a device that does not exist."""

    fs = FakeFs()
    service = _service(fs, home)
    service.create("group-acme")
    carol = DirectoryDevice(
        device_id="node-carol",
        owner="carol@example",
        server_public="nodekey:server-carol",
        client_public="nodekey:client-carol",
        address="tcp://127.0.0.1:7447#carol",
        key_generation=1,
        updated_at="2026-10-08T00:00:00+00:00",
    )
    OrgFsDirectoryStore(fs).put_device("group-acme", carol)
    fs.content_pending.add("node-carol.json")

    view = service.network("group-acme")

    assert "node-carol" not in {d["deviceId"] for d in view["directory"]["group-acme"]}
    problem = {
        "org": "group-acme",
        "path": "directory/devices/carol@example/node-carol.json",
        "owner": directory_owner_principal("carol@example"),
        "deviceId": "node-carol",
        "reason": "content-pending",
        "version": "v1",
    }
    assert view["directoryPending"]["group-acme"] == {
        "contentPending": [
            {
                "owner": directory_owner_principal("carol@example"),
                "deviceId": "node-carol",
                "reason": "content-pending",
            }
        ],
        "dataProblems": [problem],
    }
    assert view["dataProblems"] == [problem]


def test_directory_status_carries_no_parked_commits_and_never_reads_space_status(
    home: Path,
) -> None:
    """``parkedCommits`` is gone: the pane reads no OrgFS status at all.

    Held-back updates are diagnosed through ``orgfs.status``
    (``rejected_updates``), not through ``org.network``; a failing space
    status therefore cannot touch the device listing.
    """

    fs = FakeFs()
    service = _service(fs, home)
    service.create("group-acme")

    def broken_status(_space_id: str) -> object:
        raise OrgFsError("internal", {"message": "status unavailable"})

    fs.status = broken_status  # type: ignore[method-assign]
    logged: list[str] = []
    store = OrgFsDirectoryStore(fs, logger=lambda *args, **_fields: logged.append(args[2]))
    view = service.network("group-acme")

    assert NODE_ID in {d["deviceId"] for d in view["directory"]["group-acme"]}
    assert view["directoryPending"]["group-acme"] == {"contentPending": []}
    assert store.scan_devices("group-acme")[1] == {"contentPending": []}
    assert logged == []
