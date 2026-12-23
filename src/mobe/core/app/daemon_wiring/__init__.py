# Decision 2026-12-20 (#1357): the static application-port conformance assertions live here, in the
# composition root (design application-port section 4), not in application/__init__.py, which is at
# the 1000-line limit. They run only under TYPE_CHECKING; runtime conformance is tested per port.
"""Explicit upper composition callbacks for DaemonApplication."""

from typing import TYPE_CHECKING, cast

from .routines import routine_runtime_factory, routine_text_loader
from .usage import usage_factory
from .quota import quota_evaluator_factory, quota_hook_consumer_factory
from .hooks import hook_consumers, reply_reminder_consumer_factory


def daemon_stdio_stamp():
    """Return ``(stamp, context)`` that stamps a supervised daemon's stdio.

    A service manager appends stdout/stderr to one file across restarts, so
    each record must name when it was written and which daemon wrote it.
    """
    from mobe.kernel import LogStamp, stamp_std_streams

    stamp = LogStamp()
    return stamp, stamp_std_streams(stamp)


def org_request_mailbox_factory(home, resolve_principal, *, wire_contract=None):
    """Composition-root factory holding ``issuer_transport(os.environ, home=home)``."""
    import os
    from mobe.core.app.configuration.network_profile import issuer_transport
    from mobe.identity import IdentityCredentialService

    return IdentityCredentialService().create_org_request_mailbox(
        home,
        resolve_principal=resolve_principal,
        transport=issuer_transport(os.environ, home=home),
        wire_contract=wire_contract,
    )


def org_registry_claim_factory(home, resolve_principal, *, wire_contract=None):
    """Composition-root factory holding ``issuer_transport(os.environ, home=home)`` for org UUID claims."""
    import os
    from mobe.core.app.configuration.network_profile import issuer_transport
    from mobe.core.domain.cells.kinds.org.network.request.operations import validate_registry_locator
    from mobe.identity import IdentityCredentialService

    return IdentityCredentialService().create_org_registry_claim(
        home,
        resolve_principal=resolve_principal,
        transport=issuer_transport(os.environ, home=home),
        wire_contract=wire_contract,
        validate_locator=validate_registry_locator,
    )


def org_request_verifier_factory(*, home, keys_source=None, timeout: float = 15.0):
    import os
    from mobe.core.app.configuration.network_profile import issuer_transport
    from mobe.core.app.identity.jwks import JwksMailboxRequestVerifier

    return JwksMailboxRequestVerifier(
        transport=issuer_transport(os.environ, home=home),
        keys_source=keys_source,
        timeout=timeout,
    )


def daemon_dependencies():
    """Constructor callbacks; usage_factory belongs only to from_environment."""
    from .onboarding.org_mailbox import OrgRequestAdmission
    from mobe.core.app.service.discovery import discover_installed_services
    from mobe.core.app.service.discovery import ServiceDiscoveryError
    from mobe.core.edge.services.interface import ServiceConnectError
    from mobe.kernel import ipc_errors

    def service_discovery():
        # Convert at the composition boundary: the daemon consumes this
        # callback without knowing biz types (rank direction), while the
        # operator-facing message (directory + offending field names, the
        # split spec's field-naming requirement) survives verbatim.
        try:
            return discover_installed_services()
        except ServiceDiscoveryError as error:
            raise ServiceConnectError(
                ipc_errors.SERVICE_REGISTRY_INVALID, str(error)
            ) from error

    return {
        "quota_evaluator_factory": quota_evaluator_factory,
        "quota_hook_consumer_factory": quota_hook_consumer_factory,
        "reply_reminder_consumer_factory": reply_reminder_consumer_factory,
        "hook_consumers": hook_consumers,
        "org_request_admission_factory": lambda app: OrgRequestAdmission(
            app,
            org_request_mailbox_factory,
            org_request_verifier_factory(home=app.mobe_home),
            registry_claim_factory=org_registry_claim_factory,
        ),
        "routine_runtime_factory": routine_runtime_factory,
        "routine_text_loader": routine_text_loader,
        "service_discovery": service_discovery,
    }


__all__ = [
    "daemon_dependencies",
    "org_registry_claim_factory",
    "org_request_mailbox_factory",
    "org_request_verifier_factory",
    "usage_factory",
]


if TYPE_CHECKING:
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.application.onboarding.bootstrap.wire import _WireApplication
    from mobe.core.edge.api.interface import (
        AdapterPort, AgentPort, ConversationsPort, DaemonPort, DaemonProxyPort,
        DaemonServiceReadinessPort, FeedPort,
        IdentityPort, MaintenancePort, MessagePort, MobilePort, ModelConfigurationPort, NetworkPort,
        NotificationsPort, OnboardingApplicationPort, OrgPort, PacControlPort, RequestFailureLogPort,
        RoutinePort, SecretCatalogPort, ServiceConnectPort,
        TeleportPort, UserAccountPort, WorkerRelayPort, WorkflowPort,
    )

    _check_adapter_port: AdapterPort = cast("DaemonApplication", None)
    _check_agent_port: AgentPort = cast("DaemonApplication", None)
    _check_conversations_port: ConversationsPort = cast("DaemonApplication", None)
    _check_daemon_port: DaemonPort = cast("DaemonApplication", None)
    _check_daemon_proxy_port: DaemonProxyPort = cast("DaemonApplication", None)
    _bootstrap_proxy_port: DaemonProxyPort = cast("_WireApplication", None)
    _check_daemon_service_readiness_port: DaemonServiceReadinessPort = cast("DaemonApplication", None)
    _check_feed_port: FeedPort = cast("DaemonApplication", None)
    _check_identity_port: IdentityPort = cast("DaemonApplication", None)
    _check_maintenance_port: MaintenancePort = cast("DaemonApplication", None)
    _check_message_port: MessagePort = cast("DaemonApplication", None)
    _check_mobile_port: MobilePort = cast("DaemonApplication", None)
    _check_model_configuration_port: ModelConfigurationPort = cast("DaemonApplication", None)
    _check_network_port: NetworkPort = cast("DaemonApplication", None)
    _check_notifications_port: NotificationsPort = cast("DaemonApplication", None)
    _check_onboarding_application_port: OnboardingApplicationPort = cast("DaemonApplication", None)
    _bootstrap_onboarding_application_port: OnboardingApplicationPort = cast("_WireApplication", None)
    _check_org_port: OrgPort = cast("DaemonApplication", None)
    _check_pac_control_port: PacControlPort = cast("DaemonApplication", None)
    _check_request_failure_log_port: RequestFailureLogPort = cast("DaemonApplication", None)
    _bootstrap_request_failure_log_port: RequestFailureLogPort = cast("_WireApplication", None)
    _check_routine_port: RoutinePort = cast("DaemonApplication", None)
    _check_secret_catalog_port: SecretCatalogPort = cast("DaemonApplication", None)
    _check_service_connect_port: ServiceConnectPort = cast("DaemonApplication", None)
    _check_teleport_port: TeleportPort = cast("DaemonApplication", None)
    _check_user_account_port: UserAccountPort = cast("DaemonApplication", None)
    _check_worker_relay_port: WorkerRelayPort = cast("DaemonApplication", None)
    _check_workflow_port: WorkflowPort = cast("DaemonApplication", None)
