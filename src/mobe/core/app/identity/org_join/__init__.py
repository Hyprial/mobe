"""This machine's org-join principals, read from settings and the login generation.

The proof port itself (verification, typed errors, ``VerifiedPrincipal``)
lives in ``mobe.core.domain.cells.kinds.org.network.join.proof`` (port v2.2)
and is consumed through ``mobe.core.domain.cells.kinds.org.interface``; the
composition root injects these readers into the redemption handler.
"""

from .principal import current_principal, serving_principal

__all__ = ["current_principal", "serving_principal"]
