"""What a verified local user may call, and how one call is checked.

Decision (2026-12-24, #2429): every entry that acts as the local user reads the same
rules: the browser page today, a paired app next.  The rules know the daemon's
declarations and its live state, and nothing about a transport: no status code, no
header, no session.  An entry authenticates its caller, hands over who the user is,
and turns a refusal into its own reply.

``methods`` builds the callable methods from one live catalog and checks one call,
``phase`` says which of them an account state allows, ``confirmation`` pairs a preview
with its execute.  The reason words are the ones the catalog already published.
"""

from .confirmation import (
    confirmation_fields as confirmation_fields,
    missing_preview_pairs as missing_preview_pairs,
)
from .methods import (
    PageAccessError as PageAccessError,
    PageMethod as PageMethod,
)

__all__ = ["PageAccessError", "PageMethod", "confirmation_fields", "missing_preview_pairs"]
