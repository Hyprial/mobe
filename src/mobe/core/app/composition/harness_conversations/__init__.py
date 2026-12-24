"""The one table of harnesses that can continue a conversation, by harness name.

Each entry finds the file of a conversation. The adapters are imported on first
use: this package is loaded with the daemon.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from types import MappingProxyType

from mobe.core.runtime.ports.interface import ConversationPlaces


@cache
def conversation_locators() -> Mapping[str, Callable[[str, str, ConversationPlaces], Path]]:
    from mobe.core.edge.adapters.harness.claude.interface import conversations as claude
    from mobe.core.edge.adapters.harness.codex.interface import conversations as codex
    from mobe.core.edge.adapters.harness.pi.interface import conversations as pi

    return MappingProxyType({"claude": claude.locate, "codex": codex.locate, "pi": pi.locate})
