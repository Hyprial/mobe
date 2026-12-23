# Decision record (file header; no inline comments by repository rule):
# - Session defaults are port values, not properties of one implementation: the Python
#   adapter and the Rust binding must open a session with the same lease and retry cap.
# - The values are exported through the ``mobe.core.runtime.ports`` public face only. An
#   adapter that imported this submodule directly would bypass that face (module boundary
#   rule M4), so the first home tried here was rejected by the boundary gate.
# - This module imports neither Zenoh nor any adapter, so a script that only needs the
#   numbers (a contract runner computing a staleness threshold) does not load a session
#   implementation to read them.
# - The Rust crate keeps the same two numbers as ``TransportConfig::DEFAULT_LEASE_MS`` and
#   ``TransportConfig::DEFAULT_CONNECT_RETRY_MAX_MS``; its config test pins them to the
#   JSON5 the Python adapter used to produce.
"""Default session timing shared by every transport implementation."""

from __future__ import annotations

DEFAULT_LEASE_MS = 30_000

DEFAULT_CONNECT_RETRY_MAX_MS = 8_000

__all__ = ["DEFAULT_CONNECT_RETRY_MAX_MS", "DEFAULT_LEASE_MS"]
