"""Serve registered daemon IPC methods with restore and admission checks.

Restore-light methods enter the registry before the restore gate. Other
methods pass restore and admission checks first.
"""
from __future__ import annotations
from collections.abc import Mapping
import hashlib
import os
from typing import Any
from mobe import __version__
from mobe.core.runtime.ports import verified_local_gateway
from mobe.kernel import DaemonRequestError, EXPOSURE_KINDS, MODEL_GATEWAY_KIND, ipc_errors, process_parent_pid
from mobe.kernel import DEFAULT_PEER_PORT
from mobe.core.edge.services.interface import (
    ADMISSION_KEYS,
    ForwardingSidecarError,
    validate_exposure_target,
    validate_peer_key_address,
)
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _required_string,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel.interface import (
    IPC_MESSAGE_READ_BODY,
    IPC_MESSAGE_SETTLE_HINT,
)
_RESTORE_GATE_LIGHT_METHODS = frozenset({"ping", "shutdown", "daemon.catalog"})
_IPC_STATS_METHODS = frozenset(
    {
        "worker.channel.request",
        "adapter.list",
        "adapter.reload",
        "adapter.start",
        "adapter.status",
        "adapter.stop",
        "agent.cell.get",
        "agent.cell.update",
        "agent.create",
        "agent.config.rebind",
        "agent.destroy",
        "agent.destroy.preview",
        "agent.reset",
        "agent.reset.preview",
        "agent.get",
        "agent.grant",
        "agent.grants",
        "agent.home-census",
        "agent.list",
        "agent.migrate.execute",
        "agent.migrate.preflight",
        "agent.migrate.rollback",
        "agent.readiness",
        "agent.rename",
        "agent.resolve",
        "agent.restore-policy",
        "agent.restore-threshold",
        "agent.provider.login",
        "agent.provider.default",
        "agent.revoke",
        "agent.secret.grant",
        "agent.secret.list",
        "agent.secret.revoke",
        "agent.unblock",
        "autoupdate.configure",
        "autoupdate.status",
        "autoupdate.trigger",
        "daemon.catalog",
        "dispatch.matrix.resolve",
        "down",
        "hosts",
        "identity.whoami",
        "identity.users.list",
        "identity.users.add",
        "management.adapter.remove",
        "message.ack",
        "message.pending.list",
        "message.pending.batch",
        "message.pending.wait",
        "message.query",
        IPC_MESSAGE_READ_BODY,
        "message.reply",
        "message.send", "message.send.lookup",
        IPC_MESSAGE_SETTLE_HINT,
        "message.status",
        "network.expose",
        "network.exposures",
        "network.modelGateway",
        "network.peerKey",
        "network.unexpose",
        "org.acl.grant",
        "org.acl.ls",
        "org.acl.revoke",
        "org.create",
        "org.delete",
        "org.fetch",
        "org.invite",
        "org.join",
        "org.join.preview",
        "org.join.confirm",
        "org.leave",
        "org.list",
        "org.network",
        "org.publish",
        "org.remove",
        "org.rename",
        "org.repair",
        "orgfs.create",
        "orgfs.checkout",
        "orgfs.export",
        "orgfs.import",
        "orgfs.invite",
        "orgfs.join",
        "orgfs.ls",
        "orgfs.members",
        "orgfs.mkdir",
        "orgfs.move",
        "orgfs.read",
        "orgfs.remove",
        "orgfs.remove_member",
        "orgfs.resolve",
        "orgfs.restore",
        "orgfs.space_purge",
        "orgfs.spaces",
        "orgfs.stat",
        "orgfs.status",
        "orgfs.trash",
        "orgfs.watch",
        "orgfs.write",
        "outbox.list",
        "outbox.prune",
        "pac.actor.stop",
        "pac.gc.preview",
        "pac.flag.reset",
        "pac.flag.set",
        "pac.graph.activate",
        "pac.graph.close",
        "ping",
        "progress.list",
        "ps",
        "routine.add",
        "routine.audit",
        "routine.list",
        "routine.pause",
        "routine.remove",
        "routine.resume",
        "routine.set",
        "routine.status",
        "service.connect",
        "service.disconnect",
        "service.grant",
        "service.grants",
        "service.guide",
        "service.list",
        "service.revoke",
        "shutdown",
        "targets",
        "top.snapshot",
        "upgrade.steps.run", "upgrade.steps.status",
        "workflow.cancel", "workflow.complete",
        "workflow.fail",
        "workflow.history.list",
        "workflow.history.status",
        "workflow.list",
        "workflow.node.inspect",
        "workflow.plan",
        "workflow.expansion.plan",
        "workflow.remote.current",
        "workflow.start",
        "workflow.status",
        "workflow.worker.restart",
        "workflow.worker.stop",
    }
)

class _IpcDispatchMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _interactive_identity_binding_peer(self, peer_pid: object) -> bool:
        """Match an IPC peer to a persisted interactive session's process.

        The interactive_sessions table is deleted (S9 layer F), so no peer
        matches.  R29 removed every caller except the two key management
        modules that the magpie retirement change deletes; this check goes
        with them.
        """

        del peer_pid
        return False

    def _require_local_operator(self, params, origin, message):
        """Raise the KP-308 refusal: identity or origin first, then process topology."""
        if origin != "ipc" or any(key in params for key in ("actor", "sessionRef", "onBehalfOf")):
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, message)
        if not self._is_local_operator(params, origin):
            raise DaemonRequestError(ipc_errors.LOCAL_OPERATOR_REQUIRED, message)

    def _is_local_operator(self, params, origin, *, desktop_shell_pid=None):
        """Admit local operator IPC, not a relay, session or descendant of a managed process.

        The origin and actor/sessionRef/onBehalfOf gate matches the worker
        envelope rules.  The managed peer and ancestry walk are a process
        topology guard: a peer descended from a member terminal this daemon
        hosts, from any process in this home's private hc core (adopted or
        not), or from the daemon itself, is not an operator.  R29 removed
        caller classification by identity binding, so this check reads only
        process topology (coordinator 2026-12-09).  Delivery retry, owner
        device approval, the owner-only key and model methods and confirmed
        deletion share it (#1582); see KP-308 for their refusal codes.  The
        private-core rule is the ``_private_core_hosts_peer`` port the
        daemon application binds; an unbound port refuses.  The
        Windows bootstrap proxy admission may supply the OS desktop shell
        as an additional verified root.  All intervening hops must still be
        readable and unmanaged.  The rule and its threat model are in
        ``docs/design/owner-device-approval-process-topology-2026-12-09.md``.
        """
        if origin != "ipc" or any(key in params for key in ("actor", "sessionRef", "onBehalfOf")):
            return False
        pid = getattr(getattr(self, "_ipc_peer", None), "pid", None)
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return False
        connector = getattr(self, "_member_terminal_connector", None)
        try:
            if connector is not None and connector.owns_peer(pid):
                return False
        except DaemonRequestError:
            return False
        private_core_hosts_peer = getattr(self, "_private_core_hosts_peer", None)
        if private_core_hosts_peer is None or private_core_hosts_peer(pid):
            return False
        visited = set()
        for _ in range(64):
            if pid in visited or pid == os.getpid():
                return False
            if type(desktop_shell_pid) is int and desktop_shell_pid > 1 and pid == desktop_shell_pid:
                return True
            visited.add(pid)
            pid = process_parent_pid(pid)
            if pid is None:
                return False
            if pid <= 1:
                return True
        return False

    def _identity_binding_operator(
        self,
        params: JsonObject,
        *,
        trusted_message_origin: str | None,
    ) -> tuple[bool, int | None]:
        """Apply R2i's zero-cost agent refusals before the future ancestry walk.

        Two callers are recognized as agents: daemon workers and requests
        that carry an actor or sessionRef.  The third, an IPC peer whose pid
        and birth matched a persisted interactive session, no longer matches:
        S9 layer F deleted that table.
        Everything else, including an agent's own shell running the CLI and a
        peer whose process cannot be read, counts as an unverified operator.
        R29 removed every caller except the agents_admin credential module
        that the magpie retirement change deletes; this check goes with it.
        """

        peer = self._ipc_peer
        peer_pid = getattr(peer, "pid", None)
        caller_pid = (
            peer_pid
            if isinstance(peer_pid, int) and not isinstance(peer_pid, bool)
            else None
        )
        carries_session_identity = any(
            key in params for key in ("actor", "sessionRef")
        )
        # The IPC server records only the peer pid per connection; there is no
        # connection-level actor or session to consult.
        operator = not (
            trusted_message_origin == "worker"
            or carries_session_identity
            or self._interactive_identity_binding_peer(caller_pid)
        )
        return operator, caller_pid

    def handle(
        self,
        method: str,
        params: JsonObject,
        *,
        _trusted_message_origin: str | None = None,
    ) -> Any:
        """Serve the restore-light methods before touching business state.

        The catalog remains available during restore so /readyz can report it.
        """
        if method in _RESTORE_GATE_LIGHT_METHODS:
            return METHOD_REGISTRY.invoke(
                self,
                method,
                params,
                trusted_message_origin=_trusted_message_origin,
            )
        if not self._restore_done.is_set():
            # PR #332 F4②: the minted exception IS the registered class; the
            # envelope's ``code`` is serialised from it (``_response`` reads
            # ``.code``), and every client deserialises that code back into
            # this same class.
            raise ipc_errors.DaemonRestoringError(
                "daemon is restoring its connectors; only the light methods "
                "(ping, shutdown) are served until restore completes"
            )
        if method in {
            "service.connect",
            "service.disconnect",
            "service.grant",
            "service.grants",
            "service.guide",
            "service.list",
            "service.revoke",
        }:
            return METHOD_REGISTRY.invoke(
                self, method, params, trusted_message_origin=_trusted_message_origin
            )
        assert self._inbox is not None
        assert self._harnesses is not None
        assert self._presence is not None
        if method in METHOD_REGISTRY:
            return METHOD_REGISTRY.invoke(
                self,
                method,
                params,
                trusted_message_origin=_trusted_message_origin,
            )
        raise DaemonRequestError(ipc_errors.METHOD_NOT_FOUND, f"unknown daemon method {method}")

    def _ipc_ping(self, *, catalog_only: bool = False) -> Any:
        """Report in-memory readiness while restore is still running.

        Pollers can run every 0.5 seconds. The projection uses resolved
        identity, endpoints and cached diagnostics so it needs no desired
        state reads, actor round trips, or Lark calls. The first reconcile
        round advances the phase monotonically from serving to reconciled.
        """
        restore_done = self._restore_done.is_set()
        snapshot = {
            "running": True,
            "pid": os.getpid(),
            "epoch": self.epoch,
            "version": __version__,
            "nodeId": self.node_id,
            "owner": self.owner,
            "identityMode": self.identity_mode,
            "identityIssuer": self.identity_issuer,
            "socket": str(self.socket_path),
            "phase": (
                "restoring"
                if not restore_done
                else (
                    "reconciled"
                    if self._readiness_first_round.is_set()
                    else "serving"
                )
            ),
            "restorePending": not restore_done,
        }
        if catalog_only:
            return snapshot
        return {
            **snapshot,
            "storageHealth": self._storage_health_status(),
            "zenoh": {
                "listen": list(self.zenoh_listen),
                "connect": list(self.zenoh_connect),
                "session": self._zenoh_session_status(),
                "isolated": self._network_isolation_status()["effective"],
                "isolation": self._network_isolation_status(),
            },
            "forwarding": self._forwarding_status_json(),
        }

    def _ipc_worker_channel_request(self, params) -> Any:
        from mobe.kernel import WorkerBinding, bound_request

        if set(params) != {"actor", "sessionRef", "daemonEpoch", "request"}:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Invalid worker envelope")
        binding = WorkerBinding(params["actor"], params["sessionRef"], params["daemonEpoch"])
        inner_method, inner_params = bound_request(params["request"], binding)
        # A relay is a capability of THIS managed worker generation. An
        # interactive session alone must not authorize this transport, and
        # a restart never silently renews an old relay. Reuse the existing
        # supervisor projection and session fence, not a parallel ledger.
        if (
            binding.daemon_epoch != self.epoch
            or self._worker_session_ref(binding.actor) != binding.session_ref
        ):
            raise DaemonRequestError(ipc_errors.STALE_SESSION, "Worker channel binding expired")
        if self._fence_interactive_session(binding.actor, inner_params) != binding.actor:
            raise DaemonRequestError(ipc_errors.STALE_SESSION, "Worker channel actor moved")
        return self.handle(
            inner_method, inner_params, _trusted_message_origin="worker"
        )

    def _ipc_network_exposures(self) -> Any:
        return {
            "exposures": self._exposure_store.list(),
            "rejected": self._exposure_store.rejected(),
        }

    def _verified_model_gateway(self) -> tuple[str, int, int | None] | None:
        endpoint = verified_local_gateway(self)
        if endpoint is None:
            return None
        host, port = endpoint
        address = f"[{host}]" if ":" in host else host
        target = validate_exposure_target(f"tcp:{address}:{port}")
        matches = [
            row["port"] for row in self._exposure_store.list()
            if row.get("kind") == MODEL_GATEWAY_KIND
            and row["target"] == target and row["proxyProtocol"] == "none"
        ]
        if len(matches) > 1:
            return None
        return target, port, matches[0] if matches else None

    def _ipc_network_model_gateway(self) -> dict[str, object]:
        gateway = self._verified_model_gateway()
        if gateway is None:
            return {"ready": False, "port": None, "exposurePort": None}
        _, port, exposure_port = gateway
        return {"ready": True, "port": port, "exposurePort": exposure_port}

    def _ipc_network_expose(self, params) -> Any:
        port = params.get("port")
        target = params.get("target")
        proxy_protocol = params.get("proxyProtocol", "v2")
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= 65535
        ):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "port must be between 1 and 65535"
            )
        if port == DEFAULT_PEER_PORT:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"port {port} is reserved for peer forwarding",
            )
        controlled = set(params) == {"port"}
        if controlled:
            try:
                gateway = self._verified_model_gateway()
                if gateway and any(
                    isinstance(item["exposure"], dict) and item["exposure"].get("port") == port
                    for item in self._exposure_store.rejected()
                ):
                    gateway = None
            except ForwardingSidecarError:
                gateway = None
            if gateway is None or gateway[1] != port or gateway[2] not in (None, port):
                raise DaemonRequestError("FORWARDING_UNAVAILABLE", "model gateway unavailable or port conflict")
            target, proxy_protocol = gateway[0], "none"
        if not isinstance(target, str) or not target:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "target must be a non-empty string"
            )
        if proxy_protocol not in {"v2", "none"}:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "proxyProtocol must be v2 or none",
            )
        kind = MODEL_GATEWAY_KIND if controlled else params.get("kind")
        if "kind" in params and (not isinstance(kind, str) or kind not in EXPOSURE_KINDS):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "kind must be model-gateway or omitted"
            )
        if kind == MODEL_GATEWAY_KIND and proxy_protocol == "v2":
            raise DaemonRequestError(
                ipc_errors.MODEL_GATEWAY_PROXY_UNSUPPORTED,
                "a model-gateway exposure takes no PROXY preface; expose it with --proxy-protocol none",
            )
        try:
            target = validate_exposure_target(target)
        except ForwardingSidecarError as error:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, str(error)
            ) from error
        try:
            exposure = {
                "port": port,
                "target": target,
                "proxyProtocol": proxy_protocol,
            }
            record = {**exposure, "kind": kind} if kind is not None else dict(exposure)
            existing = next(
                (
                    item
                    for item in self._exposure_store.list()
                    if item.get("port") == port
                ),
                None,
            )
            if existing is not None and existing != record:
                raise ForwardingSidecarError(
                    f"port {port} is already exposed; unexpose it before changing the target"
                )
            self._start_forwarding_supervisor()
            supervisor = self._forwarding_supervisor
            if supervisor is None:
                raise ForwardingSidecarError("forwarding sidecar is not configured")
            if existing is None:
                applied = supervisor.expose(exposure, admission=ADMISSION_KEYS, keys=())
            else:
                applied = supervisor.ensure_exposure(exposure)
                if applied is None:
                    return {"exposure": existing}
            try:
                if controlled and applied != exposure:
                    raise ForwardingSidecarError("unexpected model gateway exposure")
                if "kind" in record:
                    applied = {**applied, "kind": record["kind"]}
                self._exposure_store.set(applied)
            except Exception:
                try:
                    supervisor.unexpose(port)
                except Exception:  # noqa: BLE001 - preserve persistence cause
                    pass
                raise
            self._notify_service_admission_changed()
            return {"exposure": applied}
        except ForwardingSidecarError as error:
            code = (
                "SIDECAR_EXPOSE_UNSUPPORTED"
                if str(error).startswith("SIDECAR_EXPOSE_UNSUPPORTED")
                else "FORWARDING_UNAVAILABLE"
            )
            if controlled:
                raise DaemonRequestError(code, "model gateway exposure unavailable") from None
            raise DaemonRequestError(code, str(error)) from error

    def _notify_service_admission_changed(self) -> None:
        """Tell the state owner the inputs changed. A host without one is not broken.

        ``network.expose`` runs in this mixin, whose host is the application
        only in a serving daemon; a bare host owns no admission enforcement.
        The owner's method is the one the service grant handler calls too.
        This method is named apart from it on purpose: both live on mixins of
        the same class, and one name would let one hide the other. The owner
        logs a tick it could not offer, so the exposure path never raises.
        """

        changed = getattr(self, "_service_admission_changed", None)
        if callable(changed):
            changed("network.expose")

    def _remove_exposure(self, supervisor: Any, port: int) -> list[dict[str, Any]]:
        """Take a port off the sidecar and out of the store, and keep it closed.

        The owner that enforces admission wraps ``remove`` in the enforcer's
        own step, which registers the port so that no derivation exposes it
        again, waits for a push of the port already in flight, and revokes the
        port's grants once the removal has succeeded. That wait is bounded;
        at its bound the step raises ``ForwardingSidecarError`` before the
        removal is asked for, nothing has changed, and the caller's error is
        the one the exposure path already reports. A host that owns no
        admission enforcement runs the step as it is.

        Returns the grants the owner's revocation could not revoke, as
        ``{org, grantId, code}`` entries; a host without enforcement revokes
        nothing and returns none.
        """

        def remove() -> None:
            supervisor.unexpose(port)
            self._exposure_store.remove(port)

        unexposing = getattr(self, "_service_port_unexposing", None)
        if callable(unexposing):
            return list(unexposing(port, remove))
        remove()
        return []

    def _ipc_network_unexpose(self, params) -> Any:
        port = params.get("port")
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= 65535
        ):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "port must be between 1 and 65535"
            )
        self._start_forwarding_supervisor()
        supervisor = self._forwarding_supervisor
        if supervisor is None:
            raise DaemonRequestError(
                "FORWARDING_UNAVAILABLE", "forwarding sidecar is not configured"
            )
        try:
            unrevoked = self._remove_exposure(supervisor, port)
        except ForwardingSidecarError as error:
            code = (
                "SIDECAR_EXPOSE_UNSUPPORTED"
                if str(error).startswith("SIDECAR_EXPOSE_UNSUPPORTED")
                else "FORWARDING_UNAVAILABLE"
            )
            raise DaemonRequestError(code, str(error)) from error
        return {"port": port, "removed": True, "unrevoked": unrevoked}

    def _ipc_network_peer_key(self, params) -> Any:
        address = params.get("addr")
        if not isinstance(address, str) or not address:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "addr must be an IP:port string"
            )
        try:
            validate_peer_key_address(address)
        except ForwardingSidecarError as error:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, str(error)
            ) from error
        self._start_forwarding_supervisor()
        supervisor = self._forwarding_supervisor
        if supervisor is None:
            raise DaemonRequestError(
                "FORWARDING_UNAVAILABLE", "forwarding sidecar is not configured"
            )
        try:
            return supervisor.peer_key(address)
        except ForwardingSidecarError as error:
            code = (
                "SIDECAR_EXPOSE_UNSUPPORTED"
                if str(error).startswith("SIDECAR_EXPOSE_UNSUPPORTED")
                else "FORWARDING_UNAVAILABLE"
            )
            raise DaemonRequestError(code, str(error)) from error

    def _ipc_pac_gc_preview(self) -> Any:
        """Serve the read-only PAC GC preview behind ``workflow gc --dry-run``.

        The only handler sat inside the ``agent.*`` family, which a ``pac.*``
        method never reaches, so the declared method answered
        METHOD_NOT_FOUND.  That unreachable branch stays in registry_ops.py
        until #1502 splits that file; removing it here would repair a debt
        the structural baseline pins to #1502.
        """

        collector = getattr(self, "_pac_gc", None)
        if collector is None:
            raise DaemonRequestError(
                "PAC_GC_UNAVAILABLE", "PAC GC service is unavailable"
            )
        return collector.preview()

    @property
    def autoupdate_ready(self) -> bool:
        return getattr(self, "_autoupdate", None) is not None

    def autoupdate_status(self) -> Any:
        return {
            "ok": True,
            "trigger": "daemon",
            "environmentPathDigest": hashlib.sha256(
                os.environ.get("PATH", "").encode()
            ).hexdigest(),
            "schedule": [
                {"hour": hour, "minute": minute}
                for hour, minute in self._autoupdate.schedule
            ],
            **self._autoupdate.status(),
            **self._autoupdate.settings.read(),
        }

    def autoupdate_trigger(self) -> Any:
        triggered = self._autoupdate.trigger("ipc")
        return {
            "ok": True,
            "triggered": triggered,
            "reason": (
                "accepted by daemon scheduler"
                if triggered
                else "an update is already active or pending"
            ),
            "scheduler": self._autoupdate.status(),
        }

    def autoupdate_configure(self, params: Mapping[str, Any]) -> Any:
        return self._autoupdate.settings.configure(params)

    def _ipc_shutdown(self, params=None) -> Any:
        expected = (params or {}).get("expectedEpoch")
        if "expectedEpoch" in (params or {}):
            expected = _required_string(expected, "expectedEpoch")
            if expected != self.epoch:
                raise DaemonRequestError(
                    "DAEMON_EPOCH_MISMATCH",
                    "shutdown plan belongs to another daemon epoch",
                )
        self._request_stop("ipc-shutdown")
        return {
            "ok": True,
            "stopping": True,
            "pid": os.getpid(),
            "epoch": self.epoch,
            "stateDir": str(self.state_dir),
            "lockPath": str(self.state_dir / "daemon.lock"),
        }
