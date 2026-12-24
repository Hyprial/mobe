"""The one table of what each harness declares about its files, for the harness part of a move."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from types import MappingProxyType

from mobe.core.runtime.ports.interface import HarnessHome


@cache
def harness_homes() -> Mapping[str, HarnessHome]:
    from mobe.core.edge.adapters.harness.agy.interface import AGY_HOME
    from mobe.core.edge.adapters.harness.claude.interface import CLAUDE_HOME
    from mobe.core.edge.adapters.harness.codex.interface import CODEX_HOME
    from mobe.core.edge.adapters.harness.pi.interface import PI_HOME

    return MappingProxyType({"claude": CLAUDE_HOME, "codex": CODEX_HOME, "pi": PI_HOME, "agy": AGY_HOME})
