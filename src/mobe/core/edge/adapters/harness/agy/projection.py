"""How agy gets a sign-in of its own."""

from __future__ import annotations

import shlex


def native_sign_in_command(actor: str) -> str:
    """The command that stores a sign-in of agy's own for this agent."""

    return f"mobe agent provider login agy --actor {shlex.quote(actor)}"
