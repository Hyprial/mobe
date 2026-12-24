"""Configuration and budgets for the embedded HTTP request app."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_BUDGETS = {
    "requestTimeoutSeconds": 15,
    "headerTimeoutSeconds": 5,
    "maxRequestBytes": 262144,
    "maxResponseBytes": 8388608,
    "maxConcurrentRequests": 8,
    "shutdownDrainSeconds": 5,
}


@dataclass(frozen=True, slots=True)
class Budgets:
    request_timeout: float
    header_timeout: float
    max_request_bytes: int
    max_response_bytes: int
    max_concurrent: int
    shutdown_drain: float


@dataclass(frozen=True, slots=True)
class RequestHttpConfig:
    socket_path: Path
    owner: str | None
    actor: str | None
    allowed_hosts: tuple[str, ...]
    budgets: Budgets
    principal_kind: str = "local-operator"
    home: Path | None = None
    state_dir: Path | None = None


def _budgets(values: dict[str, int]) -> Budgets:
    return Budgets(
        request_timeout=float(values["requestTimeoutSeconds"]),
        header_timeout=float(values["headerTimeoutSeconds"]),
        max_request_bytes=values["maxRequestBytes"],
        max_response_bytes=values["maxResponseBytes"],
        max_concurrent=values["maxConcurrentRequests"],
        shutdown_drain=float(values["shutdownDrainSeconds"]),
    )
