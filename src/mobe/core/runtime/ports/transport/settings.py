# Decision record (file header; no inline comments by repository rule):
# - Moved from the Python adapter's config module (#1563): callers past the port
#   hold these settings without naming an implementation.  The environment
#   variables keep their names, defaults and errors.
# - How long a publisher or declaration waits for the transport lock (or for a
#   session rebuild to finish) before failing loudly with the holder's name and
#   stack: rebuilds measured 0.7-9.2 s on 2026-09-26/27, and 30 s leaves room
#   for the slowest without hiding a wedge.
# - A single put slower than DEFAULT_PUT_SLOW_SECONDS is logged: with congestion
#   control DROP a put should never take seconds.
# - DEFAULT_CALLBACK_QUEUE_CAPACITY bounds the samples waiting for a subscriber
#   callback, per hand-off lane.
# - DEFAULT_QUERY_QUEUE_CAPACITY bounds the queries waiting for the shared query
#   workers; one count per transport, not one per queryable declaration.
# - Discovery is off by default: a node reaches exactly the endpoints it was
#   told about.  Gossip lets peers learn about each other THROUGH a common peer,
#   which is what makes a hub-and-spoke deployment into a mesh.
"""Transport session settings and their environment overrides."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from threading import TIMEOUT_MAX
from typing import Self

from .defaults import DEFAULT_CONNECT_RETRY_MAX_MS, DEFAULT_LEASE_MS

DEFAULT_KEEP_ALIVE = 4
DEFAULT_CONNECT_RETRY_INITIAL_MS = 500
DEFAULT_CONNECT_RETRY_MULTIPLIER = 2.0
DEFAULT_LOCK_WAIT_SECONDS = 30.0
DEFAULT_PUT_SLOW_SECONDS = 5.0
DEFAULT_CALLBACK_QUEUE_CAPACITY = 4096
DEFAULT_QUERY_QUEUE_CAPACITY = 512


def _environment_integer(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error

def environment_flag(name: str, default: bool = False) -> bool:
    """A switch, fail-loud like its integer/float siblings.

    Unset means ``default``.  An unrecognised value raises rather than
    quietly falling back: a typo would otherwise leave the operator believing
    they had flipped something they had not -- and in the direction that
    matters, believing a thing is ON when it is off.
    """

    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean (1/0, true/false, yes/no, on/off)")

def _environment_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be a number") from error


@dataclass(frozen=True, slots=True)
class TransportTuning:
    lock_wait_seconds: float
    put_slow_seconds: float
    callback_queue_capacity: int
    query_queue_capacity: int

    @classmethod
    def from_environment(cls) -> Self:
        lock_wait = _environment_float("MOBE_ZENOH_LOCK_WAIT_SECONDS", DEFAULT_LOCK_WAIT_SECONDS)
        if not 0 <= lock_wait <= TIMEOUT_MAX:
            raise ValueError("MOBE_ZENOH_LOCK_WAIT_SECONDS must be a finite, nonnegative timeout")
        query_capacity = _environment_integer("MOBE_ZENOH_QUERY_QUEUE_CAPACITY", DEFAULT_QUERY_QUEUE_CAPACITY)
        if query_capacity < 1:
            raise ValueError("MOBE_ZENOH_QUERY_QUEUE_CAPACITY must be a positive integer")
        return cls(
            lock_wait_seconds=lock_wait,
            put_slow_seconds=_environment_float("MOBE_ZENOH_PUT_SLOW_SECONDS", DEFAULT_PUT_SLOW_SECONDS),
            callback_queue_capacity=max(0, _environment_integer(
                "MOBE_ZENOH_CALLBACK_QUEUE_CAPACITY", DEFAULT_CALLBACK_QUEUE_CAPACITY
            )),
            query_queue_capacity=query_capacity,
        )


@dataclass(frozen=True, slots=True)
class TransportSettings:
    """What a session is opened with, whichever implementation opens it."""

    listen: tuple[str, ...] = ()
    connect: tuple[str, ...] = ()
    mode: str = "peer"
    gossip_scouting: bool = False
    multicast_scouting: bool = False
    shared_memory: bool = False
    lease_ms: int = DEFAULT_LEASE_MS
    keep_alive: int = DEFAULT_KEEP_ALIVE
    connect_retry_initial_ms: int = DEFAULT_CONNECT_RETRY_INITIAL_MS
    connect_retry_max_ms: int = DEFAULT_CONNECT_RETRY_MAX_MS
    connect_retry_multiplier: float = DEFAULT_CONNECT_RETRY_MULTIPLIER
    tuning: TransportTuning | None = None

    def runtime_tuning(self) -> TransportTuning:
        return self.tuning if self.tuning is not None else TransportTuning.from_environment()

    def __post_init__(self) -> None:
        if not isinstance(self.lease_ms, int) or self.lease_ms <= 0:
            raise ValueError("lease_ms must be a positive integer")
        if not isinstance(self.keep_alive, int) or self.keep_alive <= 0:
            raise ValueError("keep_alive must be a positive integer")
        if (
            not isinstance(self.connect_retry_initial_ms, int)
            or self.connect_retry_initial_ms <= 0
        ):
            raise ValueError("connect_retry_initial_ms must be a positive integer")
        if (
            not isinstance(self.connect_retry_max_ms, int)
            or self.connect_retry_max_ms < self.connect_retry_initial_ms
        ):
            raise ValueError(
                "connect_retry_max_ms must be an integer greater than or equal to "
                "connect_retry_initial_ms"
            )
        if (
            not isinstance(self.connect_retry_multiplier, (int, float))
            or not math.isfinite(self.connect_retry_multiplier)
            or self.connect_retry_multiplier < 1
        ):
            raise ValueError("connect_retry_multiplier must be a finite number >= 1")

    @classmethod
    def from_environment(
        cls,
        *,
        listen: tuple[str, ...] = (),
        connect: tuple[str, ...] = (),
        mode: str = "peer",
        gossip_scouting: bool = False,
        multicast_scouting: bool = False,
        shared_memory: bool = False,
    ) -> Self:
        """Build a session config with fail-loud operational overrides."""

        return cls(
            listen=listen,
            connect=connect,
            mode=mode,
            gossip_scouting=gossip_scouting,
            multicast_scouting=multicast_scouting,
            shared_memory=shared_memory,
            lease_ms=_environment_integer("MOBE_ZENOH_LEASE_MS", DEFAULT_LEASE_MS),
            keep_alive=_environment_integer("MOBE_ZENOH_KEEP_ALIVE", DEFAULT_KEEP_ALIVE),
            connect_retry_initial_ms=_environment_integer(
                "MOBE_ZENOH_CONNECT_RETRY_INITIAL_MS",
                DEFAULT_CONNECT_RETRY_INITIAL_MS,
            ),
            connect_retry_max_ms=_environment_integer(
                "MOBE_ZENOH_CONNECT_RETRY_MAX_MS", DEFAULT_CONNECT_RETRY_MAX_MS
            ),
            connect_retry_multiplier=_environment_float(
                "MOBE_ZENOH_CONNECT_RETRY_MULTIPLIER",
                DEFAULT_CONNECT_RETRY_MULTIPLIER,
            ),
            tuning=TransportTuning.from_environment(),
        )


__all__ = [
    "DEFAULT_CALLBACK_QUEUE_CAPACITY",
    "DEFAULT_CONNECT_RETRY_INITIAL_MS",
    "DEFAULT_CONNECT_RETRY_MULTIPLIER",
    "DEFAULT_KEEP_ALIVE",
    "DEFAULT_LOCK_WAIT_SECONDS",
    "DEFAULT_PUT_SLOW_SECONDS",
    "DEFAULT_QUERY_QUEUE_CAPACITY",
    "TransportSettings",
    "TransportTuning",
    "environment_flag",
]
