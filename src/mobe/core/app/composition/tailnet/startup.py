# Decision notes (offline start, #2766):
# - A sidecar that waits for the network does not stop the daemon. The receipts
#   it could not replay are owed, and org maintenance replays them once after the
#   first sidecar is installed: that pass repeats, runs on its own cadence and
#   starts only when the runtime is composed, which on_installed cannot promise.
# - Only the supervisor's "waiting-network" state is let through. Reporting the
#   membership service as unavailable instead would change what every other caller
#   reads from a sidecar that is down: some take an empty answer for "no network
#   exists", which is a different fact from "cannot ask now".
# - The owed imports are planned again at replay time and limited to those owed at
#   startup, so an organization left or created meanwhile is not imported.
# - A replay that fails, or finds the membership service unavailable, is logged once
#   per code and tried again after 30 seconds. Only a finished one is forgotten.
# - The debt belongs to one start of one home. A home keeps its account for good, so
#   a new start only has to drop what an earlier one left.
#   At startup the same failure ends the daemon; a serving daemon keeps running.
# - An interrupted first login searches for its default organization once per start
#   (#2784). When that search fails on a start without a network, it is owed too and
#   retried here, on the same pass and interval. It asks the registry and may wait
#   for an approval, so it runs on a thread, one at a time. That thread takes the
#   place of the finished restore thread, so a stop gives it the same bounded join.
#   A worker settles the debt before it ends, so the debt is read after its end.
"""Prepare the existing directory import before launching the local sidecar."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import threading
import time
from typing import Any

from mobe.core.edge.services.tailnet import (
    DeviceKeyReader,
    DeviceKeys,
    TailnetService,
    offline_rows,
    space_skip_reason,
    startup_exclusions,
    validate_managed_listeners,
)
from mobe.core.runtime.ports import AllLocal, PreparedSpaceImport, TailnetError
from mobe.identity import org_from_space_name


_WAITING_NETWORK = "waiting-network"
_REPLAY_AGAIN_SECONDS = 30.0


@dataclass
class OwedReplay:
    """Startup receipts that wait for the first installed sidecar."""

    tailnet_ids: frozenset[str]
    due_at: float = 0.0
    failed_code: str | None = None


@dataclass
class OwedDiscovery:
    """An organization search that failed offline; ``find_default_organization`` answers whether it is over."""

    find_default_organization: Callable[[], bool]
    due_at: float = 0.0
    worker: threading.Thread | None = None


def build_tailnet_service(app: Any, *, signed_roster: bool = False) -> TailnetService:
    """Bind independent device operations and mesh to this home's live supervisor.

    ``signed_roster`` is the one switch for the signed device list: org maintenance keeps it (#2699),
    and the sidecar uses it from its next start (#2972). Only tests set it yet.
    """
    if signed_roster:
        from functools import partial

        from mobe.core.app.application.netendpoints.reconciliation.roster_issue import SignedRosters
        from mobe.core.app.composition.cell_delivery.owner import roster_signer, sign_roster_rows
        from mobe.core.domain.cells.kinds.org.interface import first_authority

        app._signed_roster = SignedRosters(
            app, signer=partial(roster_signer, app), sign=partial(sign_roster_rows, app),
            first=lambda root: first_authority(app._orgfs_runtime.facade, root),
        )

    def supervisor():
        return getattr(app, "_forwarding_supervisor", None)

    reader = DeviceKeyReader(app.mobe_home)
    app._device_keys = DeviceKeys(reader, get_supervisor=supervisor)
    return TailnetService(
        home=app.mobe_home,
        keys=reader,
        get_supervisor=supervisor,
        logger=getattr(app, "_log", None),
    )


def prepare_startup_spaces(
    app: Any, *, local_owner: str
) -> tuple[PreparedSpaceImport, ...]:
    excluded, creates = startup_exclusions(app.mobe_home)
    fs = app._require_orgfs_runtime().facade
    prepared = []
    for space in fs.spaces():
        org = org_from_space_name(space.name, space_id=space.space_id)
        if org is None or space.space_id in excluded:
            continue
        reason = space_skip_reason(fs, space, app.mobe_home, local_owner=local_owner)
        members, diagnostics = (
            ([], {}) if reason or space.space_id in creates else offline_rows(fs, space)
        )
        prepared.append(
            PreparedSpaceImport(
                space_id=space.space_id,
                org=org,
                owner=space.owner,
                skip_reason=reason,
                members=tuple(members),
                diagnostics=diagnostics,
            )
        )
    return tuple(prepared)


def plan_migrations(app: Any) -> list[dict]:
    tailnet = app._tailnet_service
    identity = app._device_keys.read_device_identity()
    if identity is None:
        return []
    spaces = prepare_startup_spaces(app, local_owner=identity.owner)
    return tailnet.plan_startup_imports(spaces=spaces)


def migrate_for_app(app: Any, plans: list[dict] | None = None) -> bool:
    """Import and replay; False when the membership service could not be asked."""

    tailnet = app._tailnet_service
    snapshot = tailnet.status(AllLocal())
    if snapshot.source == "unavailable":
        return False
    if plans is None:
        plans = plan_migrations(app)
    tailnet.replay_startup_receipts(plans=plans, snapshot=snapshot)
    return True


def start_before_transport(
    app: Any, *, listen: tuple[str, ...], connect: tuple[str, ...]
) -> None:
    validate_managed_listeners(listen, connect)
    app.zenoh_listen = listen
    app._owed_startup_replay = None
    plans = plan_migrations(app)
    startup_failure = app._start_forwarding_supervisor()
    if isinstance(startup_failure, TailnetError):
        raise startup_failure
    supervisor = getattr(app, "_forwarding_supervisor", None)
    if getattr(supervisor, "state", None) == _WAITING_NETWORK:
        app._owed_startup_replay = OwedReplay(frozenset(plan["tailnetId"] for plan in plans))
        return
    migrate_for_app(app, plans)


def replay_owed_receipts(app: Any) -> None:
    """Finish the startup replay once a sidecar runs; never raises."""

    owed = getattr(app, "_owed_startup_replay", None)
    supervisor = getattr(app, "_forwarding_supervisor", None)
    if owed is None or supervisor is None or time.monotonic() < owed.due_at:
        return
    if supervisor.endpoints() is None:
        return
    try:
        plans = [plan for plan in plan_migrations(app) if plan["tailnetId"] in owed.tailnet_ids]
        if not migrate_for_app(app, plans):
            raise TailnetError("the membership service is unavailable", code="AUTHORITY_UNREACHABLE")
    except Exception as error:  # noqa: BLE001 - a serving daemon outlives a failed replay
        code = getattr(error, "code", None) or type(error).__name__
        if code != owed.failed_code:
            app._log("error", "zenoh", "membership.startup_replay.failed", code=code, error=str(error)[:300])
        owed.failed_code = code
        owed.due_at = time.monotonic() + _REPLAY_AGAIN_SECONDS
        return
    app._owed_startup_replay = None
    app._log("info", "zenoh", "membership.startup_replay.completed")


def retry_owed_discovery(app: Any) -> None:
    """Search again for the default organization once a sidecar runs; never waits."""

    owed = getattr(app, "_owed_discovery", None)
    supervisor = getattr(app, "_forwarding_supervisor", None)
    if owed is None or supervisor is None or (owed.worker is not None and owed.worker.is_alive()):
        return
    if app._owed_discovery is None or app.stop_event.is_set() or time.monotonic() < owed.due_at:
        return
    if supervisor.endpoints() is None:
        return

    def retry_once() -> None:
        if owed.find_default_organization():
            app._owed_discovery = None
        else:
            owed.due_at = time.monotonic() + _REPLAY_AGAIN_SECONDS

    worker = threading.Thread(target=retry_once, name="org-discovery-retry", daemon=True)
    worker.start()
    owed.worker = app._restore_thread = worker
