"""OwnerKeyPort sources backed by the durable issuer state.

Only the signed-in owner is resolved here. Cross-owner reads are an OrgFS/Org
permission path and deliberately return unavailable from this source.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from mobe.core.app.user_key.verifier import OwnerKeyPort

from .state import IssuerState


def owner_key_port(
    *,
    state: IssuerState,
    keys: Callable[[], Mapping[str, Any]],
    clock: Callable[[], float] = time.time,
) -> OwnerKeyPort:
    """A verifier whose binding and revocation documents come from ``state``."""
    owner = state.owner
    subject = state.subject

    def resolve(owner_value: str) -> str | None:
        return subject if owner_value == owner else None

    def binding(owner_value: str, key_id: str) -> str | None:
        return state.binding_token(key_id) if owner_value == owner else None

    def revocations(sub: str) -> str | None:
        return state.revocation_token() if sub == subject else None

    return OwnerKeyPort(
        issuer=state.issuer,
        keys=keys,
        subject=resolve,
        binding=binding,
        revocations=revocations,
        clock=clock,
    )
