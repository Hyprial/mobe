"""Prepare the existing directory import before launching the local sidecar."""

from __future__ import annotations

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


def build_tailnet_service(app: Any, *, signed_roster: bool = False) -> TailnetService:
    """Bind independent device operations and mesh to this home's live supervisor.

    ``signed_roster`` lets org maintenance keep the signed device list (#2699). Only tests set it yet.
    """
    if signed_roster:
        from functools import partial

        from mobe.core.app.application.netendpoints.reconciliation.roster_issue import SignedRosters
        from mobe.core.app.composition.cell_delivery.owner import roster_signer, sign_roster_rows

        app._signed_roster = SignedRosters(
            app, signer=partial(roster_signer, app), sign=partial(sign_roster_rows, app),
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


def migrate_for_app(app: Any, plans: list[dict] | None = None) -> None:
    tailnet = app._tailnet_service
    snapshot = tailnet.status(AllLocal())
    if snapshot.source == "unavailable":
        return
    if plans is None:
        plans = plan_migrations(app)
    tailnet.replay_startup_receipts(plans=plans, snapshot=snapshot)


def start_before_transport(
    app: Any, *, listen: tuple[str, ...], connect: tuple[str, ...]
) -> None:
    validate_managed_listeners(listen, connect)
    app.zenoh_listen = listen
    plans = plan_migrations(app)
    startup_failure = app._start_forwarding_supervisor()
    if isinstance(startup_failure, TailnetError):
        raise startup_failure
    migrate_for_app(app, plans)
