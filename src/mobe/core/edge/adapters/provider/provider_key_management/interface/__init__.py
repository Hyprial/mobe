"""Public face of the provider key management adapter."""

from __future__ import annotations


def preauthorize(*args, **kwargs):
    from ..ipc import preauthorize as _preauthorize

    return _preauthorize(*args, **kwargs)


def legacy_gate_closed(*args, **kwargs):
    from ..legacy import _gate_closed

    return _gate_closed(*args, **kwargs)


__all__ = [
    "legacy_gate_closed",
    "preauthorize",
]
