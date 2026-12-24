# Decision record (service startup ordering):
# - Legacy workflow cutover and UUID-addressing P4 stores migration run
#   before body retention binding, conversation recorder composition, and
#   PacGraphAuthority construction.
# - T1c removed the internal link service composition; bind_body_retention_params
#   and compose_conversation_recorder continue to run after stored_agent_uris.
"""Runtime graph composition, service phases: lifecycle/PAC/workflow/routine adoption and startup finalization."""

from __future__ import annotations

from __future__ import annotations
import time
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.core.domain.messaging.dispatch.alarm import DispatchAlarm
from mobe.core.app.application.ports import RoutineRuntimeDeps
from mobe.core.app.operations.management_actor import (
    RegistryManagementAuthority as RegistryManagementHandler,
)
if TYPE_CHECKING:
    from mobe.core.edge.api.interface import AdapterRemoval

from mobe.core.app.application.wiring.graph import (
    _StartupGraph,
)


class _WiringServicesMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _registry_management_handler(self) -> RegistryManagementHandler:
        with self._registry_management_lock:
            management = self._registry_management
            if management is None:
                assert self._harnesses is not None
                management = RegistryManagementHandler(
                    self._harnesses,
                    actor_host=self._agent_session_domains.actor_hosts.host_for("ipc"),
                )
                self._registry_management = management
            return management

    @property
    def adapter_remove_previews(self) -> Any:
        return self._adapter_remove_previews

    def adapter_removal_service(self) -> AdapterRemoval:
        from mobe.core.app.operations.adapter_removal.service import AdapterRemovalService

        return AdapterRemovalService(self)

    def attach_agent(self, name: str) -> dict[str, Any]:
        from mobe.core.app.composition.cells.attach import attach_agent

        return attach_agent(self, name)

    def detach_agent(self, name: str) -> dict[str, Any]:
        from mobe.core.app.composition.cells.attach import detach_agent

        return detach_agent(self, name)

    def agent_org_listing(self, params: Mapping[str, Any], *, listed: bool | None) -> dict[str, Any]:
        from mobe.core.domain.cells.kinds.org.interface import agent_org_listing

        result = agent_org_listing(self, params, listed=listed)
        if result.get("changed"):
            try:
                self._request_org_inventory_refresh()
            except Exception as error:  # noqa: BLE001
                self._log("warn", "org", "org.inventory_refresh_unscheduled", errorType=type(error).__name__)
        return result

    def agent_cell_get(
        self, params: Any, *, trusted_message_origin: str | None = None
    ) -> dict[str, Any]:
        from mobe.core.app.application.actors.cell_admin import get_agent_cell

        return get_agent_cell(self, params, trusted_message_origin=trusted_message_origin)

    def agent_cell_update(
        self, params: Any, *, trusted_message_origin: str | None = None
    ) -> dict[str, Any]:
        from mobe.core.app.application.actors.cell_admin import update_agent_cell

        return update_agent_cell(self, params, trusted_message_origin=trusted_message_origin)

    def agent_adapter_bindings(self, agent: Any) -> Any:
        from mobe.core.app.composition.cells import agent_adapter_bindings

        return agent_adapter_bindings(self, agent)

    def _model_binding_cleanup_summary(self, agent: Any) -> Any:
        from mobe.core.app.application.model_binding.cleanup import cleanup_summary

        return cleanup_summary(self, agent)

    def create_conversation(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> dict[str, Any]:
        from mobe.core.app.application.messaging.inbox_surface.groups import create_group

        return create_group(self, params, trusted_origin=trusted_origin)

    def get_conversation(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> dict[str, Any]:
        from mobe.core.app.application.messaging.inbox_surface.groups import get_group

        return get_group(self, params, trusted_origin=trusted_origin)

    def add_conversation_member(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> dict[str, Any]:
        from mobe.core.app.application.messaging.inbox_surface.groups import add_member

        return add_member(self, params, trusted_origin=trusted_origin)

    def remove_conversation_member(
        self, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> dict[str, Any]:
        from mobe.core.app.application.messaging.inbox_surface.groups import remove_member

        return remove_member(self, params, trusted_origin=trusted_origin)

    def upgrade_steps_status(self) -> dict[str, Any]:
        from mobe.core.app.upgrade import upgrade_step_status
        from mobe.core.app.upgrade.steps.mcp_entry import legacy_processes

        result = upgrade_step_status(self.state_dir)
        result["legacyProcesses"] = legacy_processes()
        return result

    def upgrade_steps_run(self, *, membership_migration: Any) -> dict[str, Any]:
        from mobe.core.app.upgrade import run_upgrade_steps

        return run_upgrade_steps(
            self.state_dir,
            home=Path.home(),
            mobe_home=Path(self.mobe_home),
            membership_migration=membership_migration,
        )

    def dispatch_model_action(self, action: str, params: Mapping[str, Any]) -> Any:
        from mobe.core.app.application.model_binding.configure.service import handle as operate

        return operate(self, action, params)

    def list_saved_secret_catalog(
        self, *, include_connections: bool
    ) -> tuple[tuple[str, tuple[str, ...], dict[str, dict[str, object]]], ...]:
        from mobe.identity import SecretResolver

        return SecretResolver(self.mobe_home, self._agent_registry).list_model_services(
            include_connections=include_connections,
        )

    def inspect_top_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        from mobe.core.app.operations.top import inspect_snapshot

        return inspect_snapshot(snapshot)

    def preauthorize_user_key(
        self, method: str, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> None:
        from mobe.core.app.user_key.ipc import preauthorize

        preauthorize(method, self, params, trusted_message_origin=trusted_message_origin)

    def dispatch_user_key(
        self, method: str, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> Any:
        from mobe.core.app.user_key.ipc import handle

        return handle(method, self, params, trusted_message_origin=trusted_message_origin)

    def _user_key_signer_for(self) -> Any:
        from mobe.core.app.user_key.ipc import signer_for

        return signer_for(self)

    def owner_user_profile(self, params: Mapping[str, Any], origin: str | None) -> Any:
        from mobe.core.app.composition.cell_delivery.profile import owner_profile
        from mobe.kernel import ipc_errors

        ipc_errors.require_local_operator(origin, "Owner profile requires local operator IPC.")
        return owner_profile(self, params)

    def admit_owner_device(self, params, origin):
        from mobe.kernel import ipc_errors

        ipc_errors.require_local_operator(origin, "Device membership requires local operator IPC.")

    def local_owner_device_state(self, params, *, refresh_after_write):
        from mobe.core.app.composition.cell_delivery.approval import local_device_state

        result = local_device_state(self, params)
        if refresh_after_write and (endpoint := getattr(self, "_owner_device_endpoint", None)):
            try:
                endpoint.restore_selected()
            except Exception as error:
                from mobe.kernel import ipc_errors

                raise ipc_errors.SubmitOutcomeUnknownError(
                    "the device write was saved; read the device state before writing again",
                    {"commitState": "saved"},
                ) from error
        return result

    def _start_owner_device_endpoint(self, session, keys):
        from mobe.core.app.composition.owner_devices import ServingOwnerDevices

        if endpoint := getattr(self, "_owner_device_endpoint", None):
            endpoint.close()
        self._owner_device_endpoint = ServingOwnerDevices(self, session, keys)

    def _owner_copy_policy(self, target):
        endpoint = getattr(self, "_owner_device_endpoint", None)
        return endpoint.policy(target) if endpoint else None

    def _original_owner_device_copy(self, request):
        endpoint = getattr(self, "_owner_device_endpoint", None)
        return endpoint.receipt(request) if endpoint else None

    def _submit_owner_device_copy(self, request):
        endpoint = getattr(self, "_owner_device_endpoint", None)
        return endpoint.submit(request) if endpoint else None

    def owner_device_pairing(self, action, params):
        from mobe.core.app.composition.cell_delivery.approval import owner_pairing

        result = owner_pairing(self, action, params)
        if action in ("join", "confirm") and (endpoint := getattr(self, "_owner_device_endpoint", None)):
            endpoint.restore_feed()
        return result

    def owner_device_receiver(self, action, params):
        from mobe.core.app.composition.cell_delivery.receiver.selection import owner_receiver

        result = owner_receiver(self, action, params)
        if action == "select" and (endpoint := getattr(self, "_owner_device_endpoint", None)):
            endpoint.restore_selected()
        return result

    @cached_property
    def _user_push_attempts(self):
        from mobe.core.app.composition.cell_delivery.peer import compose_outbound_attempts

        return compose_outbound_attempts(self)

    @property
    def _local_owner_receiver(self):
        if endpoint := getattr(self, "_owner_device_endpoint", None):
            uid = self._bound_inbox_uid()
            return endpoint.current("user:" + uid) if uid is not None else None
        installation = self._owner_device_installation
        return installation.receiver if installation is not None else None

    def _user_device_delivery(self, registry_for):
        """Compose the owner-bound receiving-device port for internal UID delivery."""
        from mobe.core.app.composition.cell_delivery.owner import compose_owner_receiver

        return compose_owner_receiver(self, registry_for)

    def _selected_user_sender(self, session, keys):
        from mobe.core.app.composition.cell_delivery.peer import compose_selected_sender

        return compose_selected_sender(self, session, keys)

    def _startup_adopt_domain_services(self, graph: _StartupGraph) -> None:
        """Start lifecycle/PAC/workflow/routine services with degradation paths."""
        from mobe.core.domain.pac.actors.daemon  import (
            DaemonActorRuntime,
            DaemonPacNotificationSender,
            PacActorService,
        )
        from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
        from mobe.core.domain.pac.storage.store import default_database_path
        from mobe.core.domain.pac.actors.gc  import PacGc
        from mobe.kernel import HookEventPublisher
        from mobe.core.app.composition.delivery_params import (
            bind_body_retention_params,
        )
        from mobe.core.app.application.actors import stored_agent_uris
        from mobe.identity import UserKey, id_form_minting

        from mobe.core.app.user_key.ipc import compose as compose_user_key

        try:
            compose_user_key(self)
        except UserKey.Error:
            self._log("warn", "identity", "identity.signing_store_unavailable")

        # H5: one publisher over the same HookBus DaemonHookService owns, so
        # PAC graph/worker facts and turn facts share one bus and one daemon
        # source sequence.  Absent bus (unit composition) means no-op.
        pac_hook_publisher = (
            HookEventPublisher(self._hook_bus, source="daemon.pac")
            if self._hook_bus is not None
            else None
        )

        # U0BRACE: nothing else may live here.  This used to be the call site
        # of ``_bootstrap_lifecycle_harnesses``, which submitted one create
        # saga per non-Lark running row -- the same selection predicate
        # ``_restore_harnesses`` uses, so every such row had TWO owners and
        # only timing decided which one started the process (the loser
        # either deferred or, worse, reset the winner's record and started
        # a second process).  Restore owns those rows now;
        # ``tests/test_daemon_restart_ownership.py`` pins that the startup
        # window submits no lifecycle operations at all.
        from mobe.core.domain.pac.storage.legacy import cutover

        workflow_cutover_ok = False
        try:
            self._legacy_workflow_cutover = cutover(self.state_dir)
        except Exception as error:  # noqa: BLE001 - autoupdate must remain reachable
            self._legacy_workflow_cutover = None
            self._log(
                "error",
                "workflow",
                "workflow.cutover_failed",
                phase="cutover",
                exceptionClass=type(error).__name__,
                detail=str(error),
                databasePath=str(self.state_dir / "workflows.sqlite3"),
                sealed=False,
                disabledCapabilities=(
                    "workflow.dispatch",
                    "workflow.mutation",
                    "workflow.recovery",
                    "workflow.remote",
                    "routine.dispatch",
                    "pac.actor.cadence",
                    "pac.gc",
                ),
            )
        else:
            workflow_cutover_ok = True
            self._log(
                "info",
                "workflow",
                "workflow.cutover_applied",
                present=self._legacy_workflow_cutover["present"],
                at=self._legacy_workflow_cutover["at"],
                sealed=self._legacy_workflow_cutover["sealed"],
                terminated=self._legacy_workflow_cutover["terminated"],
            )
            for cancelled in self._legacy_workflow_cutover["cancelled"]:
                self._log(
                    "warn",
                    "workflow",
                    "workflow.cutover_cancelled",
                    runId=cancelled["runId"],
                    sender=cancelled["sender"],
                    table=cancelled["table"],
                    priorState=cancelled["priorState"],
                    reason=cancelled["reason"],
                    at=self._legacy_workflow_cutover["at"],
                )

        stored_agent_uris.migrate_stored_agent_uris(self, pac=workflow_cutover_ok)
        bind_body_retention_params(self)
        from mobe.core.app.composition.conversations import compose_conversation_recorder

        compose_conversation_recorder(self)

        workflow_disabled = (
            "workflow.dispatch",
            "workflow.mutation",
            "workflow.recovery",
            "workflow.remote",
            "routine.dispatch",
            "pac.actor.cadence",
            "pac.gc",
        )

        def suspend_pac_actor() -> None:
            actor = self._pac_actor_service
            self._pac_actor_service = None
            if actor is None:
                return
            try:
                if actor.close(5.0) is False:
                    raise RuntimeError("PAC actor service did not drain")
            except Exception as error:  # noqa: BLE001 - preserve startup
                self._log(
                    "error",
                    "pac",
                    "workflow.degrade_cleanup_failed",
                    phase="pac-actor",
                    exceptionClass=type(error).__name__,
                    detail=str(error),
                )
                self._degraded_workflow_handles.append(actor)

        def suspend_pac_gc() -> bool:
            collector = self._pac_gc
            self._pac_gc = None
            if collector is None:
                return True
            try:
                if collector.close(5.0) is False:
                    raise RuntimeError("PAC GC service did not stop")
            except Exception as error:  # noqa: BLE001 - preserve startup
                self._log(
                    "error",
                    "pac",
                    "workflow.degrade_cleanup_failed",
                    phase="pac-gc",
                    exceptionClass=type(error).__name__,
                    detail=str(error),
                )
                self._degraded_workflow_handles.append(collector)
                return False
            return True

        def degrade_workflow_components() -> None:
            if not suspend_pac_gc():
                # Disable public workflow admission, but do not close objects
                # an undrained destructive collector can still be using.
                for attribute in (
                    "_pac_actor_service", "_pac_graph_authority",
                    "_remote_workflow", "_workflow_service", "_held_reminder",
                ):
                    handle = getattr(self, attribute)
                    setattr(self, attribute, None)
                    if handle is not None:
                        self._degraded_workflow_handles.append(handle)
                return
            suspend_pac_actor()
            graph_authority = self._pac_graph_authority
            self._pac_graph_authority = None
            if graph_authority is not None:
                try:
                    if not graph_authority.close(5.0):
                        raise RuntimeError("PAC graph authority did not drain")
                except Exception as error:
                    self._log(
                        "error", "pac", "workflow.degrade_cleanup_failed",
                        phase="pac-graph", exceptionClass=type(error).__name__,
                        detail=str(error),
                    )
                    self._degraded_workflow_handles.append(graph_authority)
            remote = self._remote_workflow
            self._remote_workflow = None
            if remote is not None:
                try:
                    remote.close()
                except Exception as error:  # noqa: BLE001 - preserve startup
                    self._log(
                        "error",
                        "pac",
                        "workflow.degrade_cleanup_failed",
                        phase="remote",
                        exceptionClass=type(error).__name__,
                        detail=str(error),
                    )
                    self._degraded_workflow_handles.append(remote)
            workflow_service = self._workflow_service
            self._workflow_service = None
            # #1803: the reminder only reads the PAC database and owns a timer;
            # it must not keep running against a degraded workflow surface.
            held_reminder = self._held_reminder
            self._held_reminder = None
            if held_reminder is not None:
                try:
                    held_reminder.close()
                except Exception as error:  # noqa: BLE001 - preserve startup
                    self._log(
                        "error",
                        "pac",
                        "workflow.degrade_cleanup_failed",
                        phase="held-reminder",
                        exceptionClass=type(error).__name__,
                        detail=str(error),
                    )
            if workflow_service is not None:
                try:
                    if workflow_service.close() is False:
                        raise RuntimeError("workflow service did not drain")
                except Exception as error:  # noqa: BLE001 - preserve startup
                    self._log(
                        "error",
                        "pac",
                        "workflow.degrade_cleanup_failed",
                        phase="workflow",
                        exceptionClass=type(error).__name__,
                        detail=str(error),
                    )
                    self._degraded_workflow_handles.append(workflow_service)

        from mobe.core.domain.messaging.dispatch.remote import RemoteWorkflow
        dispatch_alarm = DispatchAlarm(graph.inbox.alarm_emitter, self._workflow_deliver_user, self._logger)
        pac_graph_ready = False
        if workflow_cutover_ok:
            try:
                self._pac_graph_authority = PacGraphAuthority(
                    default_database_path(self.state_dir),
                    DaemonPacNotificationSender(self),
                    logger=self._log,
                    hook_publisher=pac_hook_publisher,
                    agent_reader=self.agents.current,
                    actor_host=self._actor_hosts.host_for("pac"),
                )
            except Exception as error:
                self._log(
                    "error", "pac", "pac.graph_authority_unavailable",
                    errorType=type(error).__name__, detail=str(error)[:500],
                    disabledCapabilities=workflow_disabled,
                )
            else:
                pac_graph_ready = True
        if pac_graph_ready:
            try:
                self._pac_actor_service = PacActorService(
                    state_dir=self.state_dir,
                    reference_root=self.mobe_home,
                    runtime=DaemonActorRuntime(self),
                    sender=DaemonPacNotificationSender(self),
                    daemon_epoch=self.epoch,
                    logger=self._log,
                    graph_authority=self._pac_graph_authority,
                    hook_publisher=pac_hook_publisher,
                )
            except Exception as error:  # noqa: BLE001 - cadence is optional
                self._pac_actor_service = None
                self._log(
                    "error",
                    "pac",
                    "workflow.pac_actor_unavailable",
                    phase="pac-actor",
                    exceptionClass=type(error).__name__,
                    detail=str(error),
                    disabledCapabilities=workflow_disabled,
                )
            try:
                self._pac_gc = PacGc(
                    state_dir=self.state_dir,
                    application=self,
                    runtime=DaemonActorRuntime(self),
                    logger=self._log,
                )
            except Exception as error:  # noqa: BLE001 - collection is optional
                self._pac_gc = None
                self._log(
                    "error",
                    "pac",
                    "workflow.pac_gc_unavailable",
                    phase="pac-gc",
                    exceptionClass=type(error).__name__,
                    detail=str(error),
                    disabledCapabilities=("pac.gc",),
                )
        if pac_graph_ready:
            try:
                self._workflow_service = GraphWorkflowService(
                    state_dir=self.state_dir, owner=self.owner, machine=self.node_id,
                    sender=DaemonPacNotificationSender(self),
                    admit=self._workflow_admit, logger=self._log,
                    load_authored=self._load_authored_workflow,
                    delivery_receipt=self._pac_graph_authority,
                    graph_authority=self._pac_graph_authority,
                    hook_publisher=pac_hook_publisher,
                    agent_reader=self.agents.current,
                )
            except Exception as error:  # noqa: BLE001 - autoupdate must remain reachable
                self._log(
                    "error",
                    "pac",
                    "workflow.recovery_unavailable",
                    phase="construct",
                    exceptionClass=type(error).__name__,
                    detail=str(error),
                    disabledCapabilities=workflow_disabled,
                )
                suspend_pac_gc()
                suspend_pac_actor()
            else:
                try:
                    self._remote_workflow = RemoteWorkflow(self, graph.transport)
                except Exception as error:  # noqa: BLE001 - remote is optional
                    self._remote_workflow = None
                    self._log(
                        "error",
                        "pac",
                        "workflow.remote_unavailable",
                        phase="remote-construction",
                        exceptionClass=type(error).__name__,
                        detail=str(error),
                        disabledCapabilities=(
                            "workflow.remote.admission",
                            "workflow.remote.completion",
                            "workflow.remote.returns",
                            "routine.remote.dispatch",
                        ),
                    )
                try:
                    adopted = self._workflow_service.recover()
                except Exception as error:  # noqa: BLE001 - autoupdate must remain reachable
                    self._log(
                        "error",
                        "pac",
                        "workflow.recovery_unavailable",
                        phase="recover",
                        exceptionClass=type(error).__name__,
                        detail=str(error),
                        disabledCapabilities=workflow_disabled,
                    )
                    degrade_workflow_components()
                else:
                    if adopted:
                        self._log("info", "daemon", "workflow.recovered", runs=adopted)
                    # #1803: PAC's held reminder; it owns one kernel timer
                    # key and runs once more as soon as restore completes.
                    self._compose_held_reminder()

        # Self-drive routines (design-selfdrive-routine): deterministic duty
        # cycles producing one PAC graph per task (U3).  The old dispatcher is
        # no longer in this path; the alarm sink still comes from it, which is
        # U2 residue the retirement removes in U6/U7.
        adopted_routines = 0
        if self._workflow_service is not None:
            try:
                # The routine runtime (service + PAC dispatch + coordinator)
                # is a biz capability injected through the required factory
                # port; the daemon supplies only its own dependencies.
                routine_runtime = self._routine_runtime_factory(
                    RoutineRuntimeDeps(
                        state_dir=self.state_dir,
                        mobe_home=self.mobe_home,
                        owner=self.owner,
                        logger=self._logger,
                        alarm=dispatch_alarm,
                        deliver_task=self._deliver_routine_task,
                        clock_ms=lambda: time.time_ns() // 1_000_000,
                        resolve_principal=self._resolve_routine_principal,
                        resolve_routine_target=lambda name, target: stored_agent_uris.resolve_routine_target(self, name, target),
                        # Stored bare-name addresses migrate ONLY via this
                        # machine's agents registry (approved plan Q1).
                        migrate_address=self._migrate_stored_routine_address,
                        workflow_service=self._workflow_service,
                        graph_authority=self._pac_graph_authority,
                        ensure_coordinator=self._ensure_added_routine_coordinator,
                        retire_coordinator=self._retire_routine_coordinator,
                        close_graph=lambda graph_id, actor: (
                            self._pac_graph_authority.close_graph(graph_id, actor=actor)
                            if self._pac_graph_authority is not None
                            else None
                        ),
                        compensate_agent=self._compensate_default_agent_incarnation,
                        stored_agent_uri=stored_agent_uris.stored_agent_uri_mapping(self)
                        if id_form_minting()
                        else None,
                        binding_key=self._routine_binding_key,
                        actor_host=self._actor_hosts.host_for("routine"),
                    )
                )
                assert routine_runtime is not None, (
                    "routine_runtime_factory must return a runtime or raise; "
                    "None is reserved for degraded workflow-less startup"
                )
                self._routine_service = routine_runtime.service
                self._routine_coordinator = routine_runtime.coordinator
                self._routine_exists_probe = routine_runtime.routine_exists
                adopted_routines = self._routine_service.recover()
                self._cell_reconcile_barrier.when_open(self._reconcile_routine_coordinators)
            except Exception as error:  # noqa: BLE001 - routine is optional
                routine = self._routine_service
                self._routine_service = None
                if routine is not None:
                    try:
                        routine.close()
                    except Exception as cleanup_error:  # noqa: BLE001
                        self._log(
                            "error",
                            "pac",
                            "workflow.degrade_cleanup_failed",
                            phase="routine",
                            exceptionClass=type(cleanup_error).__name__,
                            detail=str(cleanup_error),
                        )
                self._log(
                    "error",
                    "pac",
                    "routine.recovery_unavailable",
                    phase="routine",
                    exceptionClass=type(error).__name__,
                    detail=str(error),
                    disabledCapabilities=("routine.dispatch",),
                )
        if adopted_routines:
            self._log("info", "daemon", "routine.recovered", routines=adopted_routines)
        # U3 deleted the retired dispatcher's rows when the store opened.  The
        # ruling was 「迁移时直接删除」, and a deletion whose only trace is an
        # absence cannot be checked afterwards -- so name the rows here, once,
        # at the startup that dropped them.
        dropped = (
            self._routine_service.migrated_u3
            if self._routine_service is not None
            else {"effects": (), "inFlight": ()}
        )
        if dropped["effects"] or dropped["inFlight"]:
            self._log(
                "info",
                "routine",
                "routine.migrated_u3",
                effects=list(dropped["effects"]),
                inFlight=list(dropped["inFlight"]),
            )

    _teleport_target: Any = None

    def _teleport_source_binding(self, spec):
        from mobe.core.app.application.model_binding.admission import select

        return select(self, spec)

    def _teleport_put_back(self, spec):
        from mobe.core.app.terminals.members import put_back_stopped_launch

        return put_back_stopped_launch(self, spec)

    def _teleport_fence(self):
        from mobe.core.app.terminals.move_fence import move_fence

        return move_fence(self)

    def _guard_harness_start(self, spec):
        return self._teleport_fence().starting(self, spec)

    def _guard_agent_start(self, name):
        return self._teleport_fence().requesting(self, name)

    def _start_teleport_target(self, transport: Any) -> None:
        """Purge teleport staging and register the target query handler.

        A failure is logged and startup continues: teleport is an optional
        capability and must never keep the daemon from coming up.
        """

        import shutil

        from mobe.core.app.application.model_binding.teleport import LandingState
        from mobe.core.engine.teleport.wiring.routines import AppTargetRoutines
        from mobe.core.engine.teleport.wiring.target import (
            RegistryTargetHost,
            start_teleport_target,
        )

        try:
            from mobe.core.edge.adapters.storage.bundle_stream.interface import unpack_stream

            host = RegistryTargetHost(
                node_id=self.node_id,
                owner=self.owner,
                registry=self.agents,
                activation_registry=self._agent_registry,
                mobe_home=self.mobe_home,
                state_dir=self.state_dir,
                runtime_available=lambda harness: shutil.which(harness) is not None,
                landing_state=LandingState(self),
                notice_reporter=self._report_agent_runtime_notices,
            )
            self._teleport_target = start_teleport_target(
                transport,
                host=host,
                unpack_stream=unpack_stream,
                mobe_home=self.mobe_home,
                state_dir=self.state_dir,
                routines=AppTargetRoutines(self),
            )
        except Exception as error:  # noqa: BLE001 - teleport is optional
            self._teleport_target = None
            self._log(
                "error",
                "teleport",
                "teleport.target.unavailable",
                exceptionClass=type(error).__name__,
                detail=str(error),
            )

    def _startup_finalize_runtime(self, graph: _StartupGraph) -> None:
        """Restore persona routes, seed bindings, report recovery completion."""
        self._start_teleport_target(graph.transport)
        self._restore_persona_routes()
        try:
            try:
                graph.org_endpoint.publish_accepted()
            except Exception as error:  # noqa: BLE001 - startup stays available
                self._log(
                    "warn",
                    "org",
                    "org.context.publish_failed",
                    detail=str(error),
                )
            self._require_org_context_bridge().publish_accepted()
            self._ensure_session_route_coordinator()
            # Bindings are per daemon generation; re-derive them from desired
            # state so the A1 uniqueness gate survives a restart.
            self._seed_agent_bindings()
            self._startup_ensure_main_agent()
            # The registry imported any pre-sqlite agents/*.json records at
            # construction; the registry itself has no logging seam, so the
            # import is reported here where it can be seen.
            if self.agents.imported_legacy:
                self._log(
                    "info",
                    "agents",
                    "agent.registry.imported",
                    files=list(self.agents.imported_legacy),
                    detail=(
                        "pre-sqlite agent records imported into "
                        "agents.sqlite3; originals kept as *.json.imported"
                    ),
                )
        except BaseException:
            self._close()
            raise
        self._log(
            "info",
            "daemon",
            "service.recovery.completed",
            # attempted/restored/failed are deliberately absent: the event
            # bridge stopped restoring harnesses, so its summary reports 0 for
            # all three regardless of what was declared. Logging them here
            # described a recovery that had not happened, in a success shape
            # -- failed=0 reads as "nothing went wrong" when the truth was
            # "nothing ran". The real counts are in harness.recovery.completed
            # and adapter.recovery.completed, emitted where the work occurs.
            previousRunUnclean=graph.recovery.previous_run_unclean,
        )
