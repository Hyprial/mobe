# Decision notes (service grant exposing side, 2026-11-26):
# - The daemon owns one admission enforcer for the lifetime of its forwarding
#   supervisor. It is installed after the supervisor and OrgFS runtime exist,
#   while the supervisor's on_installed hook re-pushes admission after a spawn.
# - An immediate trigger (a grant, a revoke, a new exposure, the sidecar being
#   installed) only marks the sets stale and hands one tick to a bounded
#   cadence: the derivation, with its bounded roster read, never runs on an
#   IPC thread, on the sidecar's relaunch path or on the scheduler thread.
#   The trigger reports whether that tick was scheduled, and the application
#   logs the ones that were not: the write the trigger followed is durable
#   either way, so this is the only difference an operator can see.
# - The maintenance tick drives the same cadence without marking anything
#   stale, which gives the throttled re-derivation that picks up directory
#   changes, expiry and a roster that completed after the grant was written.
# - An unexpose asks the enforcer to forget the port and to revoke this
#   device's grants for it. That is best effort: a failure there is logged
#   and never fails the unexpose.
# - The enforcer is a forwarding concern that reads the org directory, so the
#   inputs it needs are taken from the same public places the service grant
#   IPC handler takes them from.
#
# Decision notes (KP-370, 2026-12-11):
# - A join runs inside its org cell actor's turn and waits, bounded, for the
#   forwarding-reconcile cadence to redial. That cadence therefore must never
#   take an org cell actor: when it also published the org directory through
#   the same actor, the publication queued behind the join and the join's wait
#   could only end by timing out (staging, 10038 ms against the 10 s cap).
# - The forwarding reconcile keeps slot binding, the endpoint read and the
#   redial, none of which takes an org actor. Degraded-redemption retry,
#   directory publication, leave processing and the service-admission offer
#   are best-effort org upkeep. The maintenance tick and saved Agent listing
#   changes submit to the same org-maintenance cadence without waiting.
# - Raising the cap was rejected: the other end of the cycle is the org
#   actor's 30 s call timeout, so a larger cap only makes the join stall longer.
"""Forwarding sidecar operations: supervisor start, exposure warnings, redial and status."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any
from mobe.kernel import AdmissionResult, FORWARDING_COMMAND_ENV, MEMBERSHIP_BUDGETS, ipc_errors
from mobe.core.app.configuration.daemon_proxy import DaemonProxy
from mobe.core.runtime.ports import BoundedCadence, CadenceCompleted
from mobe.core.app.application.netendpoints.reconcile_requests import (
    ForwardingReconcileRequests,
    ReconcileWaiter,
)
from mobe.core.app.application.netendpoints.endpoints import (
    prepare_withdrawal_zenoh_connect,
    validate_runtime_zenoh_endpoints,
)
from mobe.core.app.bootstrap.discovery  import (
    ForwardingEndpoints,
    merge_endpoints,
)
from mobe.core.edge.api import desired_mobile_exposure_for_app
from mobe.core.edge.services.forwarding  import (
    ForwardingSidecarError,
    ForwardingSidecarSupervisor,
)
from mobe.core.edge.services.forwarding.membership import attach
from mobe.core.edge.services.tailnet import RemovalJournal
from mobe.core.edge.services.forwarding.slots import (
    ensure_slots_dir,
    reconcile_slot_bindings,
    slot_store_for_app,
    slot_transport,
)
from mobe.core.runtime.ports import LocalReferences, Scope


#: How often an owner/admin daemon fulfils org leave requests (§4.3).
_ORG_LEAVE_INTERVAL_SECONDS = 30.0
_ORG_KEY_PUBLICATION_INTERVAL_SECONDS = 10.0


def _project_forwarding_environment(
    home: Path,
    source: Mapping[str, str],
) -> dict[str, str]:
    """Project one home's daemon proxy policy into a managed sidecar environment."""

    snapshot = DaemonProxy.for_home(home, environ=source).snapshot()
    return snapshot.child_environment(source, opt_in=True)


def record_tcp_slot_ports(app: object, reported: tuple[str, ...]) -> None:
    """Persist resolved TCP slots and surface a one-time port fallback."""

    store = slot_store_for_app(app)
    requested = store.specs()
    mismatches = store.record_tcp_ports(reported, requested=requested)
    for index, wanted, got in mismatches:
        app._log(
            "warn",
            "zenoh",
            "zenoh.slots.port_fallback",
            slot=index,
            requested=wanted,
            reported=got,
            detail="persisted tcp slot port was unavailable; using the reported port",
        )


class _ForwardingOpsMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    _attach_org_peers = staticmethod(attach)
    _removal_journal = RemovalJournal

    def _start_forwarding_supervisor(self) -> ForwardingSidecarError | None:
        if (
            not self._forwarding_environment
            or self._forwarding_discovery is not None
            or self._forwarding_supervisor is not None
            or self._forwarding_start_attempted
        ):
            return
        self._forwarding_start_attempted = True
        self._ensure_tailcat_machine_binding()
        self._warn_rejected_exposures()
        if slot_transport() == "unix":
            # Every up request this supervisor is about to send names one
            # unix socket path per slot under the home, and a fresh home
            # ships without that directory -- the sidecar's listen-time
            # MkdirAll is the second line of defense, so the daemon owns
            # its side of the wire here: idempotent, unix-only, before
            # any slots-carrying up can leave the process (e2e 2026-10-08).
            ensure_slots_dir(self.mobe_home)
        supervisor = ForwardingSidecarSupervisor(
            {**os.environ, **self._forwarding_environment},
            event_log=lambda level, event, **fields: self._log(
                level, "zenoh", event, **fields
            ),
            scheduler=self._maintenance_scheduler,
            actor_host=self._actor_hosts.host_for("forwarding-supervisor"),
            own_io=True,
            desired_exposures=self._exposure_store.list,
            desired_mobile_exposure=lambda: desired_mobile_exposure_for_app(self),
            slots=lambda: slot_store_for_app(self).endpoints(),
            slot_transport=slot_transport(),
            on_slots_reported=lambda ids: record_tcp_slot_ports(self, ids),
            up_slots=lambda: slot_store_for_app(self).specs(),
            on_installed=getattr(self, "_sidecar_installed", None),
            dm_roster_source=getattr(self, "_serve_dm_roster", None),
            launch_environ=lambda source: _project_forwarding_environment(
                self.mobe_home, source
            ),
            endpoints_factory=ForwardingEndpoints,
        )
        self._forwarding_supervisor = supervisor
        return supervisor.ensure_started()

    def _rebind_forwarding_endpoint(self, listener: str) -> None:
        """Restart the sidecar on the loopback listener chosen after a re-pick."""

        if self._forwarding_automatic is None:
            raise RuntimeError("forwarding listener changed without an automatic plan")
        from mobe.core.edge.services.forwarding.policy import inbound_target_from_listener
        target = inbound_target_from_listener(listener)
        self._forwarding_environment = self._forwarding_automatic.environment(target)
        if self._forwarding_supervisor is not None:
            retire = getattr(self, "_retire_service_admission", None)
            if callable(retire):
                retire()
            self._forwarding_supervisor.close()
            self._forwarding_supervisor = None
        self._forwarding_start_attempted = False
        self._start_forwarding_supervisor()
        self.zenoh_listen = (listener,)

    def _ensure_tailcat_machine_binding(self) -> None:
        """Adopt a legacy key or rotate a copied-home identity before launch."""

        from mobe.core.edge.adapters.transport.network.tailcat import BINARY_ENV, ensure_device_key
        from mobe.identity import consume_rotation_event, read_device_record

        record = read_device_record(self.mobe_home)
        if record is None:
            return
        environ = {**os.environ, **self._forwarding_environment}
        if BINARY_ENV not in environ:
            try:
                command = json.loads(environ.get(FORWARDING_COMMAND_ENV, "[]"))
            except (TypeError, ValueError):
                command = []
            if isinstance(command, list) and command and isinstance(command[0], str):
                environ[BINARY_ENV] = command[0]
        ensure_device_key(
            self.mobe_home,
            owner=record.owner,
            device_id=record.device_id,
            environ=environ,
        )
        event = consume_rotation_event(self.mobe_home)
        if event is not None:
            self._log(
                "warn",
                "zenoh",
                "tailcat.identity-reissued",
                **event,
            )

    def _serve_dm_roster(self, tailnet_id: str, space_id: str, requester: str, query: dict) -> dict | None:
        from .reconciliation.dm_roster import serve_dm_roster

        return serve_dm_roster(self, tailnet_id, space_id, requester, query)

    def _dm_roster(self, tailnet_id: str, space_id: str) -> dict:
        from .org_admission import _AdmitFailure
        from .reconciliation.dm_roster import read_dm_roster

        try:
            return read_dm_roster(self, tailnet_id, space_id)
        except ForwardingSidecarError:
            raise
        except _AdmitFailure as error:
            raise ForwardingSidecarError("Unverified DM roster.", code=error.code, cause="roster-unverified") from error
        except Exception as error:
            raise ForwardingSidecarError("DM roster unavailable.", code="AUTHORITY_UNREACHABLE") from error

    def _warn_rejected_exposures(self) -> None:
        """Say out loud which persisted exposures will not be served.

        An entry written before a validation rule existed (v2 on a tcp
        target) is skipped rather than fatal; without this line the operator
        would only notice the port had gone quiet.
        """

        try:
            rejected = self._exposure_store.rejected()
        except ForwardingSidecarError:
            # An unreadable file is reported by the forwarding start itself.
            return
        for item in rejected:
            exposure = item.get("exposure")
            self._log(
                "warn",
                "network",
                "network.exposure.skipped",
                port=exposure.get("port") if isinstance(exposure, dict) else None,
                reason=str(item.get("reason", ""))[:500],
            )

    def _forwarding_backend(self) -> ForwardingEndpoints | None:
        """The live forwarding backend, supervisor-owned or test-injected."""

        if self._forwarding_supervisor is not None:
            return self._forwarding_supervisor.endpoints()
        return self._forwarding_discovery

    def mobile_forwarding_server_public(self) -> str | None:
        sup = self._forwarding_supervisor
        if sup is None or getattr(sup, "state", None) != "running":
            return None
        fn = getattr(sup, "endpoints", None)
        pub = getattr(getattr(fn() if callable(fn) else None, "controller", None), "server_public", None)
        return pub if isinstance(pub, str) and len(pub) == 72 and pub.startswith("nodekey:") and all(c in "0123456789abcdef" for c in pub[8:]) else None

    def mobile_forwarding_intro(self) -> tuple[str, str] | None:
        pub = self.mobile_forwarding_server_public()
        if pub is None:
            return None
        fn = getattr(self._forwarding_supervisor, "endpoints", None)
        live = getattr(getattr(fn() if callable(fn) else None, "controller", None), "live_address", None)
        addr = live() if callable(live) else None
        return (addr, pub) if isinstance(addr, str) and addr.startswith("tc") and len(addr) > 2 and all(c.isalnum() or c in "_-" for c in addr[2:]) else None

    def mobile_expose(
        self, port: int, target: str, *, unexpose_previous: bool = False
    ) -> None:
        sup = self._forwarding_supervisor
        if sup is None or getattr(sup, "state", None) != "running":
            raise ForwardingSidecarError(
                "forwarding sidecar is not ready", code="FORWARDING_UNAVAILABLE"
            )
        fn = getattr(sup, "endpoints", None)
        if (fn() if callable(fn) else None) is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not ready", code="FORWARDING_UNAVAILABLE"
            )
        if getattr(sup, "mobile_expose_capable", False) is not True:
            raise ForwardingSidecarError(
                "forwarding sidecar lacks required mobile-expose-v1 or mobile-local-v1",
                code="SIDECAR_EXPOSE_UNSUPPORTED",
            )
        previous_port = getattr(sup, "mobile_exposed_port", None)
        sup.mobile_expose(port, target)
        if unexpose_previous and type(previous_port) is int and previous_port != port:
            self.mobile_unexpose(previous_port)

    def mobile_unexpose(self, port: int | None = None) -> None:
        sup = self._forwarding_supervisor
        if sup is None:
            return
        resolved = port if type(port) is int else getattr(sup, "mobile_exposed_port", None)
        if type(resolved) is not int:
            return
        fn = getattr(sup, "mobile_unexpose", None)
        if not callable(fn):
            return
        try:
            fn(resolved)
        except Exception as error:
            self._log(
                "warn",
                "mobile",
                "mobile.expose.unexpose_failed",
                port=resolved,
                reason=type(error).__name__,
            )

    def _slot_mode(self) -> bool:
        """Whether forwarding dials the fixed slot pool on this daemon.

        A test-injected slot backend answers for itself; otherwise slot
        mode is "forwarding is configured" -- the fixed pool is the only
        way forwarding dials (no rollback valve).
        """

        backend = self._forwarding_backend()
        if backend is not None:
            return bool(getattr(backend, "slot_mode", False))
        return bool(self._forwarding_environment)

    def _forwarding_diagnostic_counters(self) -> dict[str, int]:
        snapshot = getattr(
            getattr(self, "_transport", None), "link_diagnostic_counters", None
        )
        if snapshot is None:
            return {"map_peer_remap": 0}
        try:
            counters = snapshot()
        except Exception:  # noqa: BLE001 - ps must stay answerable
            return {"map_peer_remap": 0}
        value = counters.get("map_peer_remap", 0)
        return {"map_peer_remap": value if isinstance(value, int) else 0}

    def _require_tailnet_service(self):
        existing = getattr(self, "_tailnet_service", None)
        if existing is not None:
            return existing
        from mobe.core.app.composition.tailnet import build_tailnet_service

        service = build_tailnet_service(self)
        self._tailnet_service = service
        return service

    def _forwarding_status_json(self) -> dict[str, object]:
        """The forwarding half's verdict for status/ps -- never silently absent.

        A forwarding daemon used to have no state surface at all: a dead
        sidecar looked exactly like a healthy one with no peers. The state
        words are the supervisor's (running / degraded / restarting /
        failed); "off" is the not-configured answer, which is a fact about
        this node rather than a missing field.

        ``endpoints`` vs ``dialed`` answers the question the process state
        cannot: Zenoh fixes its connect set when the session opens, so a
        relaunch that changed the local-port set leaves the session dialing
        ports the new child no longer owns until ``_redial_forwarding``
        rebuilds it. Reporting ``running`` alone would masquerade as
        connected; the gap is reported instead (review finding D). The name
        ``restartRequired`` is published and kept: it is True while the
        session does not dial what the sidecar reports -- no session yet, a
        failed rebuild, or a sidecar that currently reports fewer peers.
        """

        policy = self._forwarding_policy.to_json()
        exposure_store = getattr(self, "_exposure_store", None)
        exposures = exposure_store.list() if exposure_store is not None else []
        supervisor = self._forwarding_supervisor
        if supervisor is not None:
            status: dict[str, object] = {
                "state": supervisor.state,
                "failures": supervisor.failures,
                "pid": supervisor.current_pid,
            }
        elif self._forwarding_discovery is not None:
            status = {"state": "running", "failures": 0, "pid": None}
        else:
            off: dict[str, object] = {
                "state": "off",
                "failures": 0,
                "pid": None,
                "policy": policy,
                "counters": self._forwarding_diagnostic_counters(),
            }
            if self._forwarding_unavailable is not None:
                off["unavailable"] = self._forwarding_unavailable
            off["readiness"] = self._require_tailnet_service().readiness(
                zenoh_active=getattr(self, "_transport", None) is not None,
                orgfs_active=getattr(getattr(self, "_orgfs_runtime", None), "_session", None) is not None,
            )
            off["exposures"] = exposures
            off["connectionTelemetry"] = {
                "state": "unavailable",
                "reason": "capability-absent",
            }
            return off
        status["readiness"] = self._require_tailnet_service().readiness(
            zenoh_active=getattr(self, "_transport", None) is not None,
            orgfs_active=getattr(getattr(self, "_orgfs_runtime", None), "_session", None) is not None,
        )
        status["policy"] = policy
        status["counters"] = self._forwarding_diagnostic_counters()
        effective = self._forwarding_effective
        # The session-open capture; before the first discovery pass it is
        # whatever the first pass returned -- including (), which is exactly
        # the "recovered later, dialed never" gap that must stay visible.
        dialed = (
            self._forwarding_dialed
            if self._forwarding_dialed is not None
            else effective
        )
        status["endpoints"] = list(effective)
        status["dialed"] = list(dialed)
        status["restartRequired"] = effective != dialed
        status["exposures"] = exposures
        # Who the sidecar reports and whether each is in the session's
        # dialed set, plus the last poll's outcome: the questions "can we see
        # that node?" and "did we dial it?" had no answer before (plan §C).
        backend = self._forwarding_backend()
        poll = getattr(backend, "last_poll", None) if backend is not None else None
        if isinstance(poll, dict):
            peers = poll.get("peers")
            peer_endpoints = peers if isinstance(peers, dict) else {}
            status["lastPoll"] = {
                "atMs": poll.get("atMs"),
                "ok": poll.get("ok"),
                "error": poll.get("error"),
                "peersReported": poll.get("peersReported"),
                "peerCount": len(peer_endpoints),
                "derpMapURL": poll.get("derpMapURL"),
                "derpMapSource": poll.get("derpMapSource"),
            }
            slots_by_peer: dict[str, int] = {}
            if getattr(backend, "slot_mode", False):
                slots_by_peer = slot_store_for_app(self).assignments
            telemetry = poll.get("connectionTelemetry")
            status["connectionTelemetry"] = (
                telemetry
                if isinstance(telemetry, dict)
                else {"state": "unavailable", "reason": "capability-absent"}
            )
            for key in ("derpMapURL", "derpMapSource"):
                if isinstance(poll.get(key), str):
                    status[key] = poll[key]
            status["peers"] = [
                {
                    "peer": peer,
                    "endpoint": endpoint,
                    "dialed": endpoint in dialed,
                    **(
                        {"slot": slots_by_peer[peer]}
                        if peer in slots_by_peer
                        else {}
                    ),
                }
                for peer, endpoint in sorted(peer_endpoints.items())
            ]
        if backend is not None and getattr(backend, "slot_mode", False):
            # The slot → peer projection the design asks status to answer:
            # which slot dials whom, how big the pool is, how much is free.
            store = slot_store_for_app(self)
            assignments = store.assignments
            # The live backend knows the locator per index on every
            # transport (tcp ports are per-incarnation); the store's
            # static set only covers unix.
            locators = getattr(backend, "slot_locators", None)
            endpoints_by_slot = (
                locators() if callable(locators)
                else dict(enumerate(store.endpoints()))
            )
            status["slots"] = {
                "poolSize": store.pool_size,
                "free": store.pool_size - len(assignments),
                "assigned": [
                    {
                        "slot": slot,
                        "peer": peer,
                        "endpoint": endpoints_by_slot.get(slot),
                    }
                    for peer, slot in sorted(
                        assignments.items(), key=lambda item: item[1]
                    )
                ],
            }
        return status

    def _run_org_maintenance(self) -> None:
        """Best-effort org upkeep, run on the org-maintenance cadence only.

        Directory publication and leave processing take org cell actors, so
        they never run on the forwarding cadence a join waits on (KP-370).
        """

        from .reconciliation import reconcile_invitations
        from .reconciliation.signing_keys import handover_for

        handover_for(self).run()
        try:
            reconcile_invitations(self)
            self._retry_degraded_redemption_throttled()
            self._publish_org_directory_if_address_changed()
        finally:
            self._process_org_leave_requests_throttled()
        offer_tick = getattr(self, "_offer_service_admission_tick", None)
        if callable(offer_tick):
            offer_tick()

    def _reconcile_forwarding_endpoints(self) -> None:
        backend = self._forwarding_backend()
        if backend is None:
            return
        if getattr(backend, "slot_mode", False):
            # Slot binding runs BEFORE the endpoint read: membership
            # changes only rebind slots (never touching the set), and a
            # pool growth must be visible in this very read so the one
            # remaining rebuild below dials it. Only the leased sidecar
            # projection selects candidates; this tick retries those candidates.
            reconcile_slot_bindings(self, reason="tick")
        previous = self._forwarding_effective
        current = backend.list_reachable_endpoints()
        if not validate_runtime_zenoh_endpoints(self, current):
            return
        self._forwarding_effective = current
        poll = getattr(backend, "last_poll", None)
        peers = poll.get("peers") if isinstance(poll, dict) else None
        set_endpoint_peers = getattr(self._transport, "set_endpoint_peers", None)
        if isinstance(peers, dict) and callable(set_endpoint_peers):
            set_endpoint_peers(peers)
        self._redial_forwarding(current)
        if current == previous:
            return
        # Reported after the redial attempt, so ``restartRequired`` is the
        # outcome: False once the session dials the new set, True while it
        # still cannot (no session yet, or the rebuild failed).
        self._log(
            "warn",
            "zenoh",
            "zenoh.forwarding.changed",
            previous=list(previous),
            current=list(current),
            restartRequired=current != self._forwarding_dialed,
        )

    def _process_org_leave_requests_throttled(self) -> None:
        """§4.3 owner/admin reconcile: fulfil pending org leave requests.

        Runs at most every ``_ORG_LEAVE_INTERVAL_SECONDS`` (the maintenance
        tick is ~1s and this reads OrgFS); best effort, never raises.
        """

        now = time.monotonic()
        last = getattr(self, "_org_leave_requests_checked_at", None)
        if last is not None and now - last < _ORG_LEAVE_INTERVAL_SECONDS:
            return
        self._org_leave_requests_checked_at = now
        from mobe.core.domain.cells.kinds.org.network import process_leave_requests_for_app

        process_leave_requests_for_app(self)

    def _org_leave_authority_pin(self, tailnet_id: str) -> str | None:
        service = _ForwardingOpsMixin._require_tailnet_service(self)
        return service.authority_pin(service.bind(Scope(local_scope_id=tailnet_id)))

    def _org_leave_clear_redemption(self, tailnet_id: str) -> None:
        service = _ForwardingOpsMixin._require_tailnet_service(self)
        service.clear_local_redemption(
            service.bind(Scope(local_scope_id=tailnet_id)),
            LocalReferences(),
        )

    def _detach_zenoh_tailnet(self, tailnet_id: str) -> None:
        """Remove a detaching tailnet's endpoints and force Zenoh rebuild."""
        backend = self._forwarding_backend() if hasattr(self, "_forwarding_backend") else None
        remaining_forwarding: tuple[str, ...] = ()
        remaining_endpoint_peers: dict[str, str] = {}
        if backend is not None:
            if getattr(backend, "slot_mode", False):
                if getattr(self, "_forwarding_supervisor", None) is not None:
                    reconcile_slot_bindings(
                        self, reason="detach", exclude_tailnet_id=tailnet_id
                    )
                    by_index = backend.slot_locators()
                    remaining_assignments = slot_store_for_app(self).assignments
                    remaining_endpoint_peers = {
                        peer: by_index[slot]
                        for peer, slot in sorted(remaining_assignments.items())
                        if slot in by_index
                    }
                remaining_forwarding = backend.list_reachable_endpoints()
            else:
                remaining_forwarding = backend.list_reachable_endpoints()
        withdrawal = prepare_withdrawal_zenoh_connect(self, remaining_forwarding)
        if withdrawal is None:
            return
        remaining_forwarding, connect = withdrawal
        transport = getattr(self, "_transport", None)
        if transport is None:
            self._forwarding_effective = remaining_forwarding
            self._forwarding_dialed = remaining_forwarding
            self._forwarding_redial_attempted = None
            self.zenoh_connect = connect
            return
        started_at = time.monotonic()
        transport.reconfigure_connect(connect)
        set_endpoint_peers = getattr(transport, "set_endpoint_peers", None)
        if callable(set_endpoint_peers):
            set_endpoint_peers(remaining_endpoint_peers)
        self._forwarding_effective = remaining_forwarding
        self._forwarding_dialed = remaining_forwarding
        self._forwarding_redial_attempted = None
        self.zenoh_connect = connect
        self._log(
            "info",
            "zenoh",
            "zenoh.forwarding.detached",
            tailnetId=tailnet_id,
            action="rebuilt",
            dialed=list(remaining_forwarding),
            connect=len(connect),
            durationMs=int((time.monotonic() - started_at) * 1000),
        )

    def _retry_degraded_redemption_throttled(
        self,
        *,
        deadline: float | None = None,
        now_ms: int | None = None,
    ) -> bool:
        """Finish a degraded pending invite redemption once its backoff allows.

        Delegates to the per-home TailnetService so bounded backoff, durable
        receipt handling, logging, and deadlines live in one owner.
        """

        if (
            getattr(self, "_tailnet_service", None) is None
            and getattr(self, "mobe_home", None) is None
        ):
            return False
        service = _ForwardingOpsMixin._require_tailnet_service(self)
        effective_deadline = (
            MEMBERSHIP_BUDGETS["invite-redeem"].seconds
            if deadline is None
            else deadline
        )
        return bool(
            service.retry_degraded_redemption(
                deadline=effective_deadline,
                now_ms=now_ms,
                log=getattr(self, "_log", None),
            )
        )

    def _membership_redemption_projection(self) -> dict[str, object] | None:
        """The degraded-redemption record for the ``ps`` daemon block."""

        from mobe.core.edge.services.tailnet import (
            read_degraded_redemption,
        )

        record = read_degraded_redemption(self.mobe_home)
        return dict(record) if record is not None else None

    def _publish_org_directory_if_address_changed(self) -> None:
        """Refresh directory address and per-server client-key projections.

        Retry a new sidecar address on every maintenance tick until published.
        A saved listing change also publishes immediately and gets one quick
        retry on failure, then follows the regular 10-second interval. An
        unpublished address takes priority when both are pending.
        """

        try:
            from mobe.identity import address_path

            raw = address_path(self.mobe_home).read_text("utf-8")
        except OSError:
            return
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        now = time.monotonic()
        address_changed = digest != getattr(self, "_org_directory_address_digest", None)
        refresh_pending = self._org_inventory_refresh_pending
        listing_refresh = refresh_pending.is_set()
        quick_retry = getattr(self, "_org_inventory_quick_retry", False)
        listing_attempted_at = getattr(self, "_org_inventory_retry_attempted_at", None)
        last = listing_attempted_at
        if last is None:
            last = getattr(self, "_org_directory_keys_checked_at", None)
        if (
            not address_changed
            and not listing_refresh
            and not quick_retry
            and last is not None
            and now - last < _ORG_KEY_PUBLICATION_INTERVAL_SECONDS
        ):
            return
        from mobe.core.domain.cells.kinds.org.network import publish_self_for_app

        if listing_refresh:
            refresh_pending.clear()
        if listing_refresh or listing_attempted_at is not None:
            self._org_inventory_retry_attempted_at = now
        self._org_inventory_quick_retry = listing_refresh
        outcome = publish_self_for_app(self)
        self._org_directory_keys_checked_at = now
        if not outcome.get("skipped") and not outcome.get("errors"):
            self._org_directory_address_digest = digest
            self._org_inventory_quick_retry = False
            self._org_inventory_retry_attempted_at = None

    def _redial_forwarding(self, current: tuple[str, ...]) -> None:
        """Rebuild the session to dial ``current`` when it names a new endpoint.

        Zenoh fixes its connect set when the session opens, so a peer the
        sidecar mapped later -- or a relaunch that re-mapped every port -- was
        never dialed until a daemon restart (plan §C, step 3). Only a NEW
        endpoint triggers a rebuild: a pure removal (the sidecar died and
        reports nothing) leaves Zenoh retrying a dead port, which is harmless,
        instead of costing two interruptions per sidecar blip. The configured
        and host-tailnet endpoints are recomposed in startup order, so a
        redial never drops them. Each distinct set is attempted once; a failed
        rebuild restores the old session and stays visible as
        ``restartRequired`` until the set changes again.
        """

        dialed = self._forwarding_dialed or ()
        if not set(current) - set(dialed):
            return
        transport = self._transport
        if transport is None or current == self._forwarding_redial_attempted:
            return
        if not validate_runtime_zenoh_endpoints(self, current):
            return
        self._forwarding_redial_attempted = current
        connect = merge_endpoints(
            self._connect_configured, current, self._connect_discovered
        )
        started_at = time.monotonic()
        try:
            transport.reconfigure_connect(connect)
        except Exception as error:  # noqa: BLE001 - the old session is restored
            self._log(
                "warn",
                "zenoh",
                "zenoh.forwarding.redial_failed",
                dialed=list(dialed),
                wanted=list(current),
                detail=str(error)[:300],
            )
            return
        self._forwarding_dialed = current
        self.zenoh_connect = connect
        self._log(
            "info",
            "zenoh",
            "zenoh.forwarding.redialed",
            previous=list(dialed),
            dialed=list(current),
            connect=len(connect),
            durationMs=int((time.monotonic() - started_at) * 1000),
        )


    # -- reply-before-reconcile (0.5.5.1 hotfix, 2026-10-28) -----------------
    #
    # Explicit org membership operations reply once their write is durable
    # and hand the forwarding reconcile to the ``forwarding-reconcile``
    # cadence -- the same actor the maintenance tick drives -- instead of
    # running it on the IPC thread.  Attribution and the per-request
    # ``org.<op>.reconcile`` event live in ``ForwardingReconcileRequests``.

    def _new_forwarding_reconcile_requests(self) -> ForwardingReconcileRequests:
        """State-owner hook: the bookkeeping is owned here, held by the application."""

        # Late-bound: the application logger may be replaced after construction.
        return ForwardingReconcileRequests(
            lambda level, domain, event, **fields: self._log(level, domain, event, **fields)
        )

    def _ensure_forwarding_cadence(
        self, *, require_supervisor: bool = True
    ) -> BoundedCadence[None] | None:
        """Get or create THE forwarding cadence: the only reconcile owner.

        Maintenance passes ``require_supervisor=False`` so its tick never
        reconciles inline (a supervisor that appears later would otherwise
        let an org request run a second reconcile beside it -- review of
        0d910d1d2, P1).  Requests need a supervisor; nothing is created
        once the daemon is stopping.
        """

        with self._forwarding_reconcile_requests.guard:
            cadence = self._forwarding_cadence
            stopping = getattr(self, "stop_event", None)
            if cadence is None and not (stopping is not None and stopping.is_set()) and (
                self._forwarding_supervisor is not None or not require_supervisor
            ):
                cadence = BoundedCadence(
                    "forwarding-reconcile",
                    lambda observed_at_ms: self._run_forwarding_cadence_step(observed_at_ms),
                    self._on_forwarding_tick_completed,
                    actor_host=self._agent_session_domains.actor_hosts.host_for("daemon-runtime"),
                )
                self._forwarding_cadence = cadence
            return cadence

    def _request_org_inventory_refresh(self) -> None:
        """Mark a saved listing change and wake the org maintenance effect."""

        self._org_inventory_refresh_pending.set()
        self._submit_org_maintenance()

    def _submit_org_maintenance(self) -> None:
        """Hand one org upkeep pass to its own cadence; never runs it inline."""

        with self._forwarding_reconcile_requests.guard:
            cadence = getattr(self, "_org_maintenance_cadence", None)
            stopping = getattr(self, "stop_event", None)
            if cadence is None and not (stopping is not None and stopping.is_set()):
                cadence = BoundedCadence(
                    "org-maintenance",
                    lambda _observed_at_ms: self._run_org_maintenance(),
                    self._on_org_maintenance_completed,
                    actor_host=self._agent_session_domains.actor_hosts.host_for("daemon-runtime"),
                )
                self._org_maintenance_cadence = cadence
        if cadence is None:
            return
        if cadence.submit(int(time.monotonic() * 1000)) is AdmissionResult.OVERLOADED:
            self._log("warn", "daemon", "org.maintenance_overloaded")

    def _on_org_maintenance_completed(self, completion: CadenceCompleted[None]) -> None:
        if completion.error is not None:
            self._log(
                "error", "daemon", "org.maintenance_failed",
                errorType=completion.error,
                detail=completion.detail or completion.error,
                durationMs=completion.duration_ms,
            )

    def _on_forwarding_tick_completed(
        self, completion: CadenceCompleted[None]
    ) -> None:
        if completion.error is not None:
            self._log(
                "error", "daemon", "forwarding.reconcile_failed",
                errorType=completion.error,
                detail=completion.detail or completion.error,
                durationMs=completion.duration_ms,
            )
        self._forwarding_reconcile_requests.settle(completion)

    def _request_forwarding_reconcile(
        self, reason: str, *, waiter: ReconcileWaiter | None = None, **fields: Any
    ) -> bool:
        """Schedule one reconcile for an explicit operation; never blocks the reply.

        Returns False (and logs) when no supervisor exists to reconcile with.
        An overloaded or closing cadence keeps the request recorded: the
        maintenance tick resubmits within about a second and settles it.
        """

        cadence = (
            self._ensure_forwarding_cadence()
            if self._forwarding_supervisor is not None
            else None
        )
        if cadence is None:
            self._log("warn", "org", "org.reconcile.unscheduled", reason=reason, **fields)
            return False
        observed_at_ms = self._forwarding_reconcile_requests.record(
            reason, waiter=waiter, **fields
        )
        admission = cadence.submit(observed_at_ms)
        if admission is not AdmissionResult.ACCEPTED:
            self._log(
                "warn", "daemon", "forwarding.reconcile_request_deferred",
                reason=reason, admission=admission.value,
            )
        return True

    def _run_forwarding_cadence_step(self, observed_at_ms: int) -> None:
        """Execute serialized detach actions before any tick reconcile on the cadence."""
        actions = self._forwarding_reconcile_requests.take_actions()
        if actions:
            max_action_ms = max(item.requested_at_ms for item in actions)
            for item in actions:
                assert item.action is not None
                started_at = time.monotonic()
                try:
                    outcome = item.action()
                except BaseException as error:
                    if item.waiter is not None:
                        item.waiter.ok = False
                        item.waiter.exception = error
                        item.waiter.done.set()
                    self._log(
                        "warn", "org", item.event,
                        ok=False,
                        code=getattr(error, "code", type(error).__name__),
                        durationMs=int((time.monotonic() - started_at) * 1000),
                        **item.fields,
                    )
                else:
                    if item.waiter is not None:
                        item.waiter.ok = True
                        item.waiter.result = outcome
                        item.waiter.done.set()
                    self._log(
                        "info", "org", item.event,
                        ok=True,
                        code=None,
                        durationMs=int((time.monotonic() - started_at) * 1000),
                        **item.fields,
                    )
            if (
                observed_at_ms <= max_action_ms
                and self._forwarding_reconcile_requests.pending() == 0
            ):
                return
        self._reconcile_forwarding_endpoints()

    def _run_forwarding_detach(
        self, action: Any, *, timeout: float = 30.0, **fields: Any
    ) -> Any:
        """Run Zenoh detach and tailnet-forget on the existing forwarding cadence."""
        cadence = self._ensure_forwarding_cadence(require_supervisor=False)
        if cadence is None:
            raise ForwardingSidecarError(
                "forwarding cadence is closing",
                code="FORWARDING_UNAVAILABLE",
            )
        waiter = ReconcileWaiter()
        observed_at_ms = self._forwarding_reconcile_requests.record(
            "org-leave-detach", waiter=waiter, action=action, **fields
        )
        admission = cadence.submit(observed_at_ms)
        if admission is AdmissionResult.CLOSED:
            closing_error = ForwardingSidecarError(
                "forwarding cadence is closing",
                code="FORWARDING_UNAVAILABLE",
            )
            self._forwarding_reconcile_requests.fail_actions(closing_error)
            raise closing_error
        if admission is AdmissionResult.OVERLOADED:
            self._log(
                "warn", "daemon", "forwarding.reconcile_request_deferred",
                reason="org-leave-detach", admission=admission.value,
            )
        if not waiter.done.wait(timeout):
            raise ForwardingSidecarError(
                f"forwarding detach did not complete within {timeout:g}s",
                code=ipc_errors.FORWARDING_RECONCILE_TIMEOUT,
                details={"reason": "org-leave-detach", "timeoutSeconds": timeout},
            )
        if not waiter.ok:
            if waiter.exception is not None:
                raise waiter.exception
            raise ForwardingSidecarError(
                f"forwarding detach failed: {waiter.detail}",
                code=waiter.code or ipc_errors.FORWARDING_RECONCILE_FAILED,
                cause="reconcile-failed",
            )
        return waiter.result

    def _await_forwarding_reconcile(
        self, reason: str, *, timeout: float, **fields: Any
    ) -> None:
        """Request a reconcile and wait (bounded) for a run that started after it.

        For steps that need the redial done before they continue (join /
        execute ``connect-inviter`` / ``connect-members``).  The run happens on
        the cadence, never on the caller's thread, so it cannot overlap another
        reconcile.  No supervisor: nothing to redial (logged as unscheduled).
        """

        waiter = ReconcileWaiter()
        if not self._request_forwarding_reconcile(reason, waiter=waiter, **fields):
            return
        if not waiter.done.wait(timeout):
            raise ForwardingSidecarError(
                f"forwarding reconcile for {reason} did not complete within {timeout:g}s",
                code=ipc_errors.FORWARDING_RECONCILE_TIMEOUT,
                details={"reason": reason, "timeoutSeconds": timeout},
            )
        if not waiter.ok:
            raise ForwardingSidecarError(
                f"forwarding reconcile for {reason} failed: {waiter.detail}",
                code=waiter.code or ipc_errors.FORWARDING_RECONCILE_FAILED,
                cause="reconcile-failed",
                details=None if waiter.code else {"reason": reason},
            )
