"""KP-370: a join's redial wait must not depend on the org actor it runs on.

``org.join`` / ``org.request`` run the join inside the org cell actor's turn,
and its bootstrap redial waits (bounded) for the ``forwarding-reconcile``
cadence.  When that reconcile also published the org directory through the
same org actor, the publication queued behind the join and the join's wait
could only end by timing out (staging: 10038 ms against a 10 s cap, then
``DAEMON_ERROR``).  These tests drive a real org cell actor, the real cadence
and request bookkeeping, and the real publication path; only OrgFS, the
sidecar and the invitation workflow are replaced.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import (
    daemon_dependencies as _deep_module_daemon_dependencies,
)

ORG = "group-acme"
WAIT_CAP_SECONDS = 2.0


class _Log:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, str, dict[str, Any]]] = []
        self._lock = threading.Lock()

    def __call__(self, level: str, domain: str, event: str, **fields: Any) -> None:
        with self._lock:
            self.records.append((level, domain, event, fields))

    def named(self, event: str) -> list[dict[str, Any]]:
        with self._lock:
            return [fields for _l, _d, name, fields in self.records if name == event]


class _Supervisor:
    def close(self) -> None:
        pass

    def endpoints(self) -> None:
        return None


def _connect_inviter(service: Any) -> None:
    from mobe.core.domain.cells.kinds.org.network.join import JoinAttempt

    service._execute_step(
        SimpleNamespace(space_id="tailnet-a"),
        "connect-inviter",
        attempt=Mock(spec_set=JoinAttempt),
    )


def _cap_the_redial_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc

    for name in ("REQUEST_MEMBERSHIP_WAIT_SECONDS", "JOIN_REDIAL_WAIT_SECONDS"):
        monkeypatch.setattr(ipc, name, WAIT_CAP_SECONDS, raising=False)


@pytest.fixture
def org_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
    from mobe.identity import address_path

    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "state/daemon.sock",
        node_id="join-cycle-node",
        mobe_home=tmp_path / "home",
        owner="tester",
        **_deep_module_daemon_dependencies(),
    )
    log = _Log()
    monkeypatch.setattr(app, "_log", log)
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=SimpleNamespace(spaces=lambda: ())))
    monkeypatch.setattr(app, "_start_forwarding_supervisor", lambda: None)
    app._forwarding_supervisor = _Supervisor()  # type: ignore[assignment]

    published: list[str] = []

    def publish_into(_service: Any, org: str) -> bool:
        published.append(org)
        return True

    def join(service: Any, _link: str) -> dict[str, Any]:
        _connect_inviter(service)
        return {"org": ORG, "joined": True}

    monkeypatch.setattr(OrgNetworkService, "_orgs", lambda _service: [ORG])
    monkeypatch.setattr(OrgNetworkService, "_publish_into", publish_into)
    monkeypatch.setattr(OrgNetworkService, "join", join)
    monkeypatch.setattr(
        OrgNetworkService, "_tailnet_candidates", lambda _service, _space_id=None: {}
    )
    path = address_path(app.mobe_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("tailcat-address-v1\n", "utf-8")
    try:
        yield SimpleNamespace(app=app, log=log, published=published)
    finally:
        app._close()


def _join_on_the_org_actor(app: Any) -> tuple[dict[str, Any] | None, BaseException | None, float]:
    from mobe.core.domain.cells.kinds.org.cell_actor import ensure_org_cell_actors
    from mobe.core.domain.cells.kinds.org.network.ipc import _build_service

    service = _build_service(app)
    registry = ensure_org_cell_actors(app, service_factory=lambda: service)
    started = time.monotonic()
    try:
        with registry.use_org(ORG) as actor:
            result = actor.org_join("invite-link")
    except BaseException as error:  # noqa: BLE001 - the test reports what dev raised
        return None, error, time.monotonic() - started
    return result, None, time.monotonic() - started


def test_join_redial_completes_while_the_org_directory_publication_is_due(
    org_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The staging failure: the redial waited on a reconcile queued on its own actor."""

    _cap_the_redial_wait(monkeypatch)

    result, error, elapsed = _join_on_the_org_actor(org_app.app)

    assert error is None, (
        f"the join's redial wait ended with {getattr(error, 'code', type(error).__name__)} "
        f"after {elapsed:.2f}s: the reconcile it waited on queued behind the join"
    )
    assert result == {"org": ORG, "joined": True}
    assert elapsed < WAIT_CAP_SECONDS
    (settled,) = org_app.log.named("org.join.reconcile")
    assert settled["ok"] is True


def test_org_maintenance_still_publishes_the_directory_and_processes_leaves(
    org_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The best-effort org steps keep running from the maintenance tick (KP-370 T5)."""

    from mobe.core.domain.cells.kinds.org import network

    app = org_app.app
    leaves: list[Any] = []
    monkeypatch.setattr(network, "process_leave_requests_for_app", leaves.append)

    app._run_org_maintenance()

    assert org_app.published == [ORG]
    assert leaves == [app]


def test_listing_refresh_bypasses_throttle_without_waiting_for_publication(org_app, monkeypatch):
    from mobe.core.domain.cells.kinds.org import network

    app = org_app.app
    app._publish_org_directory_if_address_changed()
    assert org_app.published == [ORG]
    started = threading.Event()
    release = threading.Event()

    def publish(_app):
        started.set()
        assert release.wait(WAIT_CAP_SECONDS * 2)
        raise RuntimeError("publication failed in the effect")

    monkeypatch.setattr(network, "publish_self_for_app", publish)
    try:
        app._request_org_inventory_refresh()
        assert not release.is_set()
        assert started.wait(WAIT_CAP_SECONDS)
        assert app._org_maintenance_cadence.projection().active
    finally:
        release.set()
    assert app._org_maintenance_cadence.close()
    assert org_app.log.named("org.maintenance_failed")[0]["errorType"] == "RuntimeError"


def test_forwarding_reconcile_no_longer_borrows_an_org_actor(org_app) -> None:
    """The cadence the join waits on runs no org-actor step (KP-370 split)."""

    app = org_app.app

    app._reconcile_forwarding_endpoints()

    assert org_app.published == []
    assert getattr(app, "_org_leave_requests_checked_at", None) is None
