"""Zenoh session configuration and environment overrides.

Each peer advertises its own lease.  A 30-second default tolerates transient
DERP stalls but can delay genuine silent-peer detection, and therefore native
liveliness removal, to roughly 30 seconds after the last frame.  Presence has
no additional expiry timer.  During a mixed-version rollout, each direction
uses the remote peer's advertised lease; complete protection from the former
6-second threshold requires both ends to run the new default.
"""
from __future__ import annotations

import json
from dataclasses import fields
from typing import Self

import zenoh

from mobe.core.runtime.ports import (
    DEFAULT_QUERY_QUEUE_CAPACITY,
    TransportSettings,
    environment_flag,
)

CALLBACK_LANES = 4

QUERY_WORKERS = 4

OVERFLOW_LOG_EVERY = 100

def _validate_endpoints(endpoints: tuple[str, ...]) -> None:
    """Refuse a malformed locator before anything live is touched."""

    for endpoint in endpoints:
        protocol, separator, address = endpoint.partition("/")
        if protocol == "unixsock-stream":
            # The slot-pool locator shape: the address is an absolute
            # socket path, not host:port (stable-zenoh-session-slots §3).
            if separator and address.startswith("/") and len(address) > 1:
                continue
            raise ValueError(f"not a zenoh endpoint: {endpoint!r}")
        host, colon, port = address.rpartition(":")
        if not separator or not protocol or not colon or not host or not port.isdigit():
            raise ValueError(f"not a zenoh endpoint: {endpoint!r}")

def locator_port(endpoint: str) -> int | None:
    """The port a TCP zenoh locator dials, or ``None`` when it names none.

    This reads **zenoh's** locator grammar -- ``<protocol>/<host>:<port>``,
    optionally followed by a ``?``-query of locator options -- not the
    ``agent:``/``adapter:`` identity grammar owned by :mod:`mobe.uri`.  A
    ``unixsock-stream`` locator names a socket path, so it has no port.  This
    module owns the locator grammar, so link diagnostics asks here instead of
    taking the string apart again.
    """

    address = endpoint.partition("/")[2].partition("?")[0]
    host, colon, port = address.rpartition(":")
    if not colon or not host or not port.isdigit():
        return None
    return int(port)

class ZenohConfig(TransportSettings):
    """The settings as the Python adapter turns them into a native configuration."""

    __slots__ = ()

    @classmethod
    def of(cls, settings: TransportSettings) -> Self:
        if isinstance(settings, cls):
            return settings
        return cls(**{item.name: getattr(settings, item.name) for item in fields(TransportSettings)})

    def to_json(self) -> str:
        return json.dumps(
            {
                "mode": self.mode,
                "listen": {"endpoints": list(self.listen)},
                "connect": {
                    "endpoints": list(self.connect),
                    # A configured peer endpoint is a desired link, not a
                    # one-shot startup attempt.  Zenoh's closed_link callback
                    # reuses this retry policy after a lease expiry.
                    "exit_on_failure": False,
                    "retry": {
                        "period_init_ms": self.connect_retry_initial_ms,
                        "period_max_ms": self.connect_retry_max_ms,
                        "period_increase_factor": self.connect_retry_multiplier,
                    },
                },
                "scouting": {
                    "multicast": {"enabled": self.multicast_scouting},
                    "gossip": {"enabled": self.gossip_scouting},
                },
                "transport": {
                    "link": {
                        "tx": {
                            # Each side advertises its lease to the other.
                            # With four keepalives this yields one frame every
                            # lease/4 when the link is otherwise idle.
                            "lease": self.lease_ms,
                            "keep_alive": self.keep_alive,
                        }
                    },
                    "shared_memory": {"enabled": self.shared_memory},
                },
            },
            separators=(",", ":"),
        )

    def build(self) -> zenoh.Config:
        return zenoh.Config.from_json5(self.to_json())


__all__ = [
    "CALLBACK_LANES",
    "DEFAULT_QUERY_QUEUE_CAPACITY",
    "OVERFLOW_LOG_EVERY",
    "QUERY_WORKERS",
    "ZenohConfig",
    "environment_flag",
    "locator_port",
]
