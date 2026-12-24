"""Which sign-in an agy launch uses."""

from __future__ import annotations

from mobe.kernel import HarnessLaunchSpec


def uses_native_sign_in(spec: HarnessLaunchSpec) -> bool:
    """Whether agy signs in with its own account instead of a model vendor's key."""

    return spec.model_provider is None
