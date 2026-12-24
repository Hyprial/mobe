"""The files of agy in an agent home. agy cannot be bound to a model yet, so its data stays."""

from mobe.core.runtime.ports.interface import HarnessHome

AGY_HOME = HarnessHome(
    roots=("secrets/native/agy", "state/sessions/agy", "state/home/.gemini"),
    refusal="agy members cannot be moved yet",
)

__all__ = ["AGY_HOME"]
