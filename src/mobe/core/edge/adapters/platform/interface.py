"""Public face of the platform adapter intent record.

S9 layer F3 (2026-12-09) opened this face so the desired-state registration
helpers, moved out of the deleted ``desired_state/sessions.py``, read the
adapter record through it instead of growing the module-boundary ledger.
"""

from .spec import DEFAULT_ADAPTER_PROVIDER, AdapterSpec

__all__ = ["AdapterSpec", "DEFAULT_ADAPTER_PROVIDER"]
