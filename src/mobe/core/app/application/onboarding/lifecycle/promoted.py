# Decision record:
# - One implementation turns a constructed ``DaemonApplication`` into the
#   serving end of a promoted bootstrap.  Its one caller is the daemon's
#   ownerless lifecycle loop; the GUI host that used to carry a second copy
#   (``run_promoted``) was deleted in Z-6b.
# - The helper only wires the serving onboarding port: it migrates the
#   journal's transport generation, adopts the migrated surface, installs the
#   port and marks the application as serving.  It never starts, stops or
#   interrupts anything; the caller owns ``run_daemon`` and ``interrupt``.
# - The port's issuer transport comes from issuer_transport(os.environ), the
#   shared proxy rule (step 4, t1rd 2026-12-08 Q2).
# - Step 5 L1 (t1rd 2026-12-08, A7 and Q6): the same transport, identity
#   factory and profile resolver also build the application's
#   InviteShortLinks (``_invite_short_links``) for the org.invite short link.
"""Install the serving onboarding port on a promoted application."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from mobe.core.app.onboarding.operations import (
    ControllerIdentity,
    RecoveryAuthority,
)
from mobe.core.app.onboarding.runtime import BootstrapRuntime
from mobe.core.edge.api.request_catalog.onboarding import CallContext

from mobe.core.app.application.invites import InviteShortLinks
from mobe.core.app.application.invites.short_link import short_link_endpoint
from mobe.core.app.configuration.network_profile import issuer_transport
from mobe.identity import IdentityCredentialService

from ..account_lifecycle import ServingOnboardingGateway
from ..service import default_profile_resolver

__all__ = ["install_serving_port"]


def install_serving_port(
    runtime: BootstrapRuntime,
    application: Any,
    *,
    context: CallContext,
    completed: Callable[[], None],
) -> Any:
    """Migrate the claim to ``context`` and mount the serving port; return the application."""

    surface = context.surface
    owner = context.owner
    controller = ControllerIdentity.current()
    transport = issuer_transport(os.environ)
    port = ServingOnboardingGateway(
        operations=runtime.operation_service,
        home=runtime.home,
        state_dir=runtime.state_dir,
        complete_initialize=completed,
        promotion_operation_id=runtime.claimed_operation_id,
        request_stop=lambda: application._request_stop("auth-logout"),
        profile_resolver=default_profile_resolver,
        identity_factory=IdentityCredentialService,
        transport=transport,
    )
    port.migrate_generation(
        context,
        authority=RecoveryAuthority(
            home_binding=surface.home_binding,
            host_control_session_id=surface.host_control_session_id,
            view_session_id=surface.view_session_id,
            owner=owner,
            controller_pid=controller.pid,
            controller_birth=controller.birth_identity,
        ),
    )
    runtime.adopt_promoted_surface(surface)
    application._invite_short_links = InviteShortLinks(
        identity_factory=IdentityCredentialService,
        profile_resolver=default_profile_resolver,
        transport=transport,
        endpoint=short_link_endpoint(os.environ),
    )
    application.install_onboarding(port)
    application._onboarding_serving = True
    return application
