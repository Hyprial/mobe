# Decision notes (exposure kind, D4; architecture review of #367, 2026-12-07):
# - The exposure kinds are a published value set: the network.expose and
#   network.exposures schemas, the IPC check, the exposure store and the
#   service.kind of a service grant document read the one set kept here. A layer that needs it imports it from mobe.kernel and
#   keeps no copy of its own.
# - UNREVOKED_CODES (D4 slice 2, architecture review of #384, 2026-12-07) is
#   the published value set of network.unexpose's unrevoked[].code: the
#   daemon error codes a grant revocation can raise. The request schema and the
#   service grant module that fills the list read it from here, for the same
#   reason as the exposure kinds.
# - Core boundary slice 1 (#1332, 2026-12-19): ``FORWARDING_TARGET_ENV``,
#   ``TAILCAT_DERP_ENV``, ``FORWARDING_SETTINGS_KEY`` and
#   ``ForwardingConfigurationError`` live here beside ``FORWARDING_COMMAND_ENV``
#   and ``FORWARDING_UP_ENV`` so tailnet sidecar configuration and daemon
#   configuration share the same env keys and error type without edge importing
#   ``core/app``.
# - ADDRESS_NOTICE_ENV (#2699): the sidecar reads the same variable. With it on, the
#   address of the managing device may differ between invitation, receipt and settings;
#   the device number, both keys, the owner and the port still have to match. It is for
#   trials and is not a setting for users, so no command or document for users names it.
"""Dependency-free constants shared by forwarding configuration and runtime."""

from __future__ import annotations

import os
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from mobe.error.codes import (
    SERVICE_NOT_AUTHORIZED,
    SERVICE_NOT_REGISTERED,
    SERVICE_UNAVAILABLE,
    SUBMIT_OUTCOME_UNKNOWN,
)


# The port every mobe node listens on. A well-known port lets a directory of
# hosts become a list of endpoints without a second lookup.
DEFAULT_PEER_PORT = 7447

FORWARDING_COMMAND_ENV = "MOBE_FORWARDING_COMMAND"
FORWARDING_UP_ENV = "MOBE_FORWARDING_UP"
FORWARDING_TARGET_ENV = "MOBE_FORWARDING_INBOUND_TARGET"
TAILCAT_DERP_ENV = "MOBE_TAILCAT_DERP"
ADDRESS_NOTICE_ENV = "MOBE_ADDRESS_NOTICE"
FORWARDING_SETTINGS_KEY = "forwarding"


def address_notice_enabled() -> bool:
    return os.environ.get(ADDRESS_NOTICE_ENV) == "1"


class ForwardingConfigurationError(RuntimeError):
    """Refused forwarding environment or policy configuration."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)

SERVICE_CONTROL_TIMEOUT_SECONDS = 3.0
SERVICE_REGISTRY_READ_TIMEOUT_SECONDS = 1.0
SERVICE_RECONCILE_INTERVAL_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class MembershipBudget:
    seconds: float
    legs: tuple[str, ...]


# Each operation has one shared deadline (`seconds`); the per-leg entries are
# independent caps under that deadline, not slices that add up to it. The
# composite values (join=105, join-ipc=110, join-cli=120) are hand-set totals.
MEMBERSHIP_BUDGETS: Mapping[str, MembershipBudget] = MappingProxyType({
    "membership-init": MembershipBudget(10.0, ("membership-init",)),
    "membership-status": MembershipBudget(10.0, ("membership-status",)),
    "invite-preview-v1": MembershipBudget(35.0, ("invite-preview-v1",)),
    "invite-confirm-v1": MembershipBudget(65.0, ("invite-confirm-v1", "roster-fetch")),
    "invite-project-v1": MembershipBudget(10.0, ("invite-project-v1",)),
    "invite-invalidate-v1": MembershipBudget(10.0, ("invite-invalidate-v1",)),
    "invite-decisions": MembershipBudget(10.0, ("invite-decisions",)),
    "invite-withdraw": MembershipBudget(10.0, ("invite-withdraw",)),
    "invite-create": MembershipBudget(10.0, ("invite-create",)),
    "replica-allow": MembershipBudget(10.0, ("replica-allow",)),
    "replica-offer": MembershipBudget(30.0, ("replica-offer",)),
    "authority-set": MembershipBudget(10.0, ("authority-set",)),
    "authority-repin": MembershipBudget(10.0, ("authority-repin",)),
    "tailnet-shutdown": MembershipBudget(10.0, ("tailnet-shutdown",)),
    "tailnet-forget": MembershipBudget(10.0, ("tailnet-forget",)),
    "invite-redeem": MembershipBudget(65.0, ("invite-redeem", "roster-fetch")),
    "roster-fetch": MembershipBudget(35.0, ("roster-fetch",)),
    "member-announce": MembershipBudget(35.0, ("member-announce",)),
    "member-revoke": MembershipBudget(35.0, ("member-revoke",)),
    "dm-roster": MembershipBudget(35.0, ("dm-roster",)),
    "dm-seal": MembershipBudget(10.0, ("dm-seal",)),
    "dm-open": MembershipBudget(10.0, ("dm-open",)),
    "org-roster-evidence": MembershipBudget(10.0, ("org-roster-evidence",)),
    "org-roster-seal": MembershipBudget(10.0, ("org-roster-seal",)),
    "org-roster-open": MembershipBudget(10.0, ("org-roster-open",)),
    "signed-roster-get": MembershipBudget(10.0, ("signed-roster-get",)),
    "signed-roster-put": MembershipBudget(10.0, ("signed-roster-put",)),
    "signing-key-set": MembershipBudget(10.0, ("signing-key-set",)),
    "join": MembershipBudget(105.0, ("invite-redeem", "member-announce", "bootstrap")),
    "join-ipc": MembershipBudget(110.0, ("join",)),
    "join-cli": MembershipBudget(120.0, ("join",)),
})
MEMBERSHIP_REPLY_MARGIN_SECONDS = 1.0

MODEL_GATEWAY_KIND = "model-gateway"
EXPOSURE_KINDS = frozenset({MODEL_GATEWAY_KIND})
UNREVOKED_CODES = frozenset(
    {SERVICE_NOT_AUTHORIZED, SERVICE_NOT_REGISTERED, SERVICE_UNAVAILABLE, SUBMIT_OUTCOME_UNKNOWN}
)
