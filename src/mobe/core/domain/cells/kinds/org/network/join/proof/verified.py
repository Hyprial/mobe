"""The principal an org-join proof or a local record resolves to."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class VerifiedPrincipal:
    issuer: str
    uid: str
    generation: int | None
