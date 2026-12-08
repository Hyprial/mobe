"""The invite short-link endpoint constant, kept at this path on purpose.

Decision record (step 5 L1, t257 ruling 2026-12-08, allowlist zero growth):
- The short link moved into the daemon (KP-275): the identity credential port
  mints it and ``mobe.core.app.application.invites`` asks for it; the CLI only
  relays the ``org.invite`` answer.  Everything else that lived here was
  deleted.
- Only ``SHORT_LINK_ENDPOINT`` stays, at this already recorded path, because the
  rename allowlist only shrinks: a new file holding the organization domain
  would be growth.  The entry for this file shrinks from two spans to one.  The
  assembly points and the app package import the constant from here;
  ``MOBE_SHORTLINK_ENDPOINT`` overrides it.
"""

from __future__ import annotations

SHORT_LINK_ENDPOINT = "https://hyprial.ai/j"

__all__ = ["SHORT_LINK_ENDPOINT"]
