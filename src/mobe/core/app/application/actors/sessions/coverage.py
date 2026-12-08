"""Turn-coverage scope of a persisted interactive session: declaration, else the legacy source table.

Decision record (design §3.1, §5 E2): `scope` is a claim about what a producer
can actually observe. A producer that follows every native turn claims
`whole-session`; a producer that only sees its own deliveries claims
`carrier-deliveries` and must not support a whole-session idle claim. The
declaration path rode on the removed ``session.refresh`` (S9), so sessions
resolve through the explicit table below: an unlisted kind is carrier-only by
default and the session turn module stays harness-neutral. Adding a source to
that table is a coverage claim, not a convenience.
"""

from __future__ import annotations

from mobe.core.runtime.harness.capabilities import WHOLE_SESSION_SOURCES

# The legacy table is the harness capability table (single source of truth,
# eeea03f727); this module must not spell harness sources itself.
LEGACY_WHOLE_SESSION_SOURCES = WHOLE_SESSION_SOURCES


def whole_session_scope(declared: str | None, *, source: str) -> bool:
    """Resolve the effective claim: explicit declaration, else the legacy table."""

    if declared is not None:
        return declared == "whole-session"
    return source in LEGACY_WHOLE_SESSION_SOURCES
