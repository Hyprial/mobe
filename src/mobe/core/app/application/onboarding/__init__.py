"""Assembly-only acquisition point for the M2 onboarding request port.

The single public acquisition point is ``DaemonApplication.onboarding``.  This
mixin owns no identity, credential, journal or phase state: it stores the one
request port the bootstrap/promotion wiring assembled and runs its daemon-ready
hook at the existing ``_write_pid_file`` boundary.

The admitted ``CallContext`` is attached by the public control/HTTP transport
with ``admitted_onboarding_context`` for exactly the duration of one handler and
cleared in a ``finally`` block.  Request bodies, bearer tokens and
``trusted_message_origin`` cannot construct or modify it.  This keeps caller
identity out of the request parameter domain before any handler runs.

The MRO line that adds this mixin to ``DaemonApplication`` is a public-line
(contract/assembly) edit.  Here the mixin is deliberately independent of the
concrete port and of the runtime.

The serving port binds issuer traffic to the same selected home as the
bootstrap dispatcher and the promoted serving runtime.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

from mobe.core.edge.api.interface import (
    admitted_onboarding_context as admitted_onboarding_context,
    current_onboarding_context as current_onboarding_context,
)
from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface

from ..messaging.subscription import notify_readiness


class _OnboardingAssemblyMixin:
    """Hold the one assembled onboarding request port for this application."""

    _onboarding_port: Any | None = None
    _onboarding_http_ready: bool = False
    #: True only when this daemon assembled a *serving* account port; the IPC
    #: operator context is synthesized solely behind this marker.
    _onboarding_serving: bool = False
    #: One operator surface per daemon generation (never re-minted per request),
    #: so get/cancel see the same view that begin_auth recorded.
    _onboarding_operator_surface: Any | None = None

    @property
    def has_onboarding_host(self) -> bool:
        """Whether a real onboarding host registered itself on this application.

        The host owns the request port and the durable phase decision. Only
        that host sets the marker. A request, bearer, phase/home/view field,
        or trusted message origin cannot set it. Without registration, every
        onboarding method stays disabled.
        """
        return self._onboarding_http_ready

    @property
    def onboarding(self) -> Any:
        """The single acquisition point used by the six request handlers."""

        port = self._onboarding_port
        if port is None:
            raise DaemonRequestError(
                ipc_errors.DAEMON_NOT_READY,
                "onboarding services are not assembled",
            )
        return port

    def install_onboarding(self, port: Any) -> None:
        """Install the request port once; assembly code calls this, requests never do."""

        if port is None:
            raise ValueError("an onboarding request port is required")
        for name in (
            "status",
            "begin_auth",
            "get",
            "cancel",
            "ensure_device",
            "initialize",
            "take_post_reply",
        ):
            if not callable(getattr(port, name, None)):
                raise ValueError(
                    f"the onboarding request port is missing {name}()"
                )
        if self._onboarding_port is not None:
            raise RuntimeError("onboarding services are already assembled")
        self._onboarding_port = port
        # The catalog projects the onboarding methods from "a host is registered"
        # (catalog.py), so the marker belongs to registration, not to the one
        # assembly path that happens to install the port today.
        self._onboarding_http_ready = True
        notify_readiness(self)

    def record_request_failure(self, level: str, event: str, **fields: Any) -> None:
        """Send a request failure to this application's daemon log."""

        self._log(level, "daemon", event, **fields)

    def onboarding_context(
        self, *, trusted_message_origin: str | None
    ) -> CallContext:
        """Return the admitted frame; never derive identity from request input."""

        context = current_onboarding_context()
        if context is not None:
            # An admitted control frame always wins: the GUI's own v2 frames also
            # arrive with origin "ipc", and they must keep their local-gui caller.
            return context
        if (
            trusted_message_origin == "ipc"
            and self._onboarding_serving
            and self._onboarding_port is not None
        ):
            # The daemon's own local operator (the CLI forwarded over the request
            # socket).  Identity comes from this process, never from params.
            return CallContext(
                surface=self._operator_surface(),
                phase="serving",
                caller="local-operator",
            )
        raise DaemonRequestError(
            ipc_errors.CALLER_NOT_AUTHORIZED,
            "no admitted control frame is attached to this request",
        )

    def _operator_surface(self) -> Any:
        surface = self._onboarding_operator_surface
        if surface is None:
            surface = Surface(
                home_binding=str(self.mobe_home),
                host_control_session_id=f"daemon-operator-{self.epoch}",
                view_session_id="local-operator",
                transport_generation=self.epoch,
            )
            self._onboarding_operator_surface = surface
        return surface

    def _write_pid_file(self) -> None:
        """Assemble the account port, publish daemon.json, then signal ready.

        Invariants, in order:

        * the port is assembled *before* ``daemon.json`` is published, so the
          file a CLI treats as "the daemon is ready" never appears before the
          account port exists;
        * requests cannot be handled in between: ``_start_server`` only binds,
          listens and sets a timeout, and the accept loop starts later in
          ``_serve`` (DaemonStartupPhase after PID_FILE), so an early client
          only queues in the kernel backlog;
        * direct-``_serve`` test drivers bypass this hook entirely (they never
          run the startup sequence), so such a fixture must call
          ``_assemble_onboarding()`` itself instead of relying on startup.
        """

        self._assemble_onboarding()
        super()._write_pid_file()
        port = self._onboarding_port
        hook = getattr(port, "on_daemon_ready", None) if port is not None else None
        if callable(hook):
            launch_identity = getattr(self, "_startup_identity_transaction", None)
            if launch_identity is not None:
                from .account_lifecycle import ServingOnboardingGateway

                if isinstance(port, ServingOnboardingGateway):
                    port.on_daemon_ready(borrow_identity=launch_identity.borrow)
                    return
            hook()

    def _assemble_onboarding(self) -> None:
        """Install the serving account port exactly once, from durable state.

        A promotion may already have installed a port in this same process (it
        owns the bootstrap journal); attach the reply service to that port
        without reopening its journal.  An already-authenticated home gets
        the one journal owner it needs; an ownerless home gets no port at all,
        and ``auth.logout`` answers DAEMON_NOT_READY truthfully.  The port's
        daemon-owned logout requests this daemon's own stop through
        ``self._request_stop`` (the same fire-and-forget entry the internal
        ``shutdown`` path uses) after a terminal receipt is durable.
        """

        from mobe.core.app.application.onboarding.account_lifecycle import (
            ServingOnboardingGateway,
            startup_decision,
        )
        from mobe.core.app.application.onboarding.service import default_profile_resolver
        from mobe.core.app.onboarding.operations import OperationService
        from mobe.core.app.configuration.network_profile import issuer_transport
        from mobe.identity import IdentityCredentialService

        if self._onboarding_port is not None:
            port = self._onboarding_port
            if isinstance(port, ServingOnboardingGateway):
                port._recovery.user_key_ready = self._request_signing_key_handover
                port._relogin_driver.discover_organizations = self._discover_organizations_on_login
                if getattr(port, "first_run_attempt", None) is None:
                    port.first_run_attempt = self._first_run_attempt_port(port, port._operations.root)
            return

        decision = startup_decision(home=self.mobe_home)
        if decision.mode != "serving":
            return
        transport = issuer_transport(os.environ, home=self.mobe_home)
        service = OperationService.open(self.state_dir / "onboarding")
        gateway = ServingOnboardingGateway(
            operations=service,
            home=self.mobe_home,
            state_dir=self.state_dir,
            request_stop=lambda: self._request_stop("auth-logout"),
            on_logout_accepted=getattr(getattr(self, "_subscriptions", None), "seal", None),
            profile_resolver=default_profile_resolver,
            identity_factory=IdentityCredentialService,
            transport=transport,
            scheduler=getattr(self, "_maintenance_scheduler", None),
        )
        gateway._recovery.user_key_ready = self._request_signing_key_handover
        gateway._relogin_driver.discover_organizations = self._discover_organizations_on_login
        gateway.first_run_attempt = self._first_run_attempt_port(gateway, service.root)
        self.install_onboarding(gateway)
        self._onboarding_serving = True
        self._resume_first_login_discovery(gateway._recovery)

    def _resume_first_login_discovery(self, recovery: Any) -> None:
        admission = getattr(self, "org_request_admission", None)
        discovery = getattr(admission, "registry_lifecycle", None)
        if discovery is None or not discovery.enabled:
            return

        offline = getattr(self, "_owed_startup_replay", None) is not None
        reported: str | None = None

        def failed(error: Exception) -> str:
            nonlocal reported
            code = getattr(error, "code", None) or ipc_errors.DAEMON_ERROR
            if code != reported:
                self._log("warn", "org", "org.discovery.failed", code=code)
            reported = code
            return code

        try:
            receipt = recovery.interrupted_first_login()
            if receipt is None:
                return
            principal = admission.principal()
            if principal.owner != receipt.account_owner:
                return
        except Exception as error:
            failed(error)
            return

        def find_default_organization() -> bool:
            """Search once; False while a later try could still find the organization."""

            try:
                while not self.stop_event.is_set():
                    if recovery.join(0.25):
                        if not recovery.recovered(receipt) or self.stop_event.is_set():
                            return False
                        discovery.discover(before_join=lambda: None, bound_principal=principal)
                        if reported is not None:
                            self._log("info", "org", "org.discovery.recovered")
                        return True
            except Exception as error:
                return failed(error) in {ipc_errors.IDENTITY_CONFLICT, ipc_errors.IDENTITY_UNBOUND}
            return False

        def discover() -> None:
            if not find_default_organization() and offline and not self.stop_event.is_set():
                from mobe.core.app.composition.tailnet import OwedDiscovery

                self._owed_discovery = OwedDiscovery(find_default_organization)

        self._organization_discovery_after_restore = discover

    def _request_signing_key_handover(self) -> None:
        from mobe.core.app.application.netendpoints.reconciliation.signing_keys import handover_for

        handover_for(self).request()

    def _discover_organizations_on_login(
        self, *, before_join: Callable[[], None] | None = None
    ) -> None:
        from mobe.core.app.daemon_wiring.onboarding.org_registry import discover_organizations_for_app

        self._request_signing_key_handover()
        discover_organizations_for_app(self, before_join=before_join)

    def _first_run_attempt_port(self, gateway: Any, onboarding_root: Any) -> Any:
        """Compose the P3 attempt over the identity registry and live inbox."""

        from mobe.core.app.application.onboarding.first_run.port import (
            FirstRunAttemptPort,
        )
        from mobe.core.app.application.onboarding.first_run.selection import (
            agent_selection_reader,
            bound_request_sender,
            current_attempt_reader,
            login_epoch_reader,
            reply_reader,
            send_binding_reader,
        )
        from mobe.core.app.application.onboarding.first_run.service import (
            FirstRunAttemptService,
        )
        from mobe.core.app.onboarding.first_run import FirstRunStore
        from mobe.core.app.onboarding.first_run_attempt import (
            FirstRunAttemptStore,
        )

        domains = getattr(self, "_agent_session_domains", None)
        registry = getattr(domains, "_registry", None)
        select_agent = (
            agent_selection_reader(registry) if registry is not None
            else lambda _agent_uri: None
        )
        attempt_service = FirstRunAttemptService(
            home=self.mobe_home,
            onboarding_root=onboarding_root,
            attempts=FirstRunAttemptStore(onboarding_root),
            receipts=FirstRunStore(onboarding_root),
            login_epoch=login_epoch_reader,
            select_agent=select_agent,
            send_binding=lambda sender, recipient, conversation, key: send_binding_reader(
                getattr(self, "_inbox", None)
            )(sender, recipient, conversation, key),
            original_sender=lambda attempt: bound_request_sender(self._inbox, attempt),
            reply_for=lambda sender, recipient, request, conversation: reply_reader(
                getattr(self, "_inbox", None)
            )(sender, recipient, request, conversation),
        )

        current = current_attempt_reader(
            attempt_service,
            lambda: login_epoch_reader(self.mobe_home),
            select_agent,
        )
        return FirstRunAttemptPort(gateway, attempt_service, current=current)


__all__ = [
    "_OnboardingAssemblyMixin",
    "admitted_onboarding_context",
    "current_onboarding_context",
]
