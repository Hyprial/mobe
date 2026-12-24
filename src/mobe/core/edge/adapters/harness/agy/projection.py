"""Which sign-in an agy launch uses."""

from __future__ import annotations

import shlex

from mobe.kernel import HarnessLaunchSpec


def uses_native_sign_in(spec: HarnessLaunchSpec) -> bool:
    """Whether agy signs in with its own account instead of a model vendor's key."""

    return spec.model_provider is None


def native_sign_in_command(actor: str) -> str:
    """The command that stores a sign-in of agy's own for this agent."""

    return f"mobe agent provider login agy --actor {shlex.quote(actor)}"
