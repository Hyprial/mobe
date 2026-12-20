# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - HarnessConcurrency and the fixed concurrency lookup moved from
#   core/runtime/harness/capabilities into core/runtime/ports/harness so
#   harness adapters consume them via the runtime.ports public face.
"""Fixed concurrency declarations for managed harness kinds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = [
    "HarnessConcurrency",
    "concurrency",
]


@dataclass(frozen=True, slots=True)
class HarnessConcurrency:
    """The bounded admission contract for a managed harness kind."""

    mode: Literal["sequential", "pool"]
    concurrency: int

    def __post_init__(self) -> None:
        if self.mode not in {"sequential", "pool"}:
            raise ValueError(f"unknown concurrency mode {self.mode!r}")
        if self.concurrency < 1:
            raise ValueError("harness concurrency must be positive")
        if self.mode == "sequential" and self.concurrency != 1:
            raise ValueError("sequential harnesses must have concurrency=1")


_CONCURRENCY: dict[tuple[str, bool], HarnessConcurrency] = {
    ("jev", True): HarnessConcurrency("pool", 10),
    ("jev", False): HarnessConcurrency("pool", 10),
}


def concurrency(harness: str, *, headless: bool) -> HarnessConcurrency:
    """Return the fixed admission declaration for one harness kind."""

    try:
        return _CONCURRENCY[(harness, headless)]
    except KeyError:
        raise KeyError((harness, headless)) from None
