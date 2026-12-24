# GUI session contract v2. A view credential owns independently authenticated
# sessions, ordered by their last successful validation. The binding sequence
# distinguishes eviction from invalidation on the status route. Only launch grants
# have a time limit, and credentials stay in the host's memory.
"""GUI sessions, launch grants and same-origin admission."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import sys
import threading
import time
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Callable, Literal, Protocol
from urllib.parse import urlsplit

from .config import HostConfig, is_loopback_name
from .envelope import HostFailure

MAX_SESSIONS_PER_VIEW = 8
SESSION_REFUSALS = frozenset({"SESSION_REQUIRED", "CSRF_REJECTED"})

GrantStatus = Literal["ok", "invalid", "used", "expired"]


class Handle(Protocol):
    def cancel(self) -> None: ...


class Clock(Protocol):
    """Wall-clock milliseconds plus one-shot callbacks; replaced by a fake in tests."""

    def now_ms(self) -> int: ...

    def call_later(self, delay_seconds: float, callback: Callable[[], None]) -> Handle: ...


class SystemClock:
    """The production clock: wall time and the running asyncio loop."""

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def call_later(self, delay_seconds: float, callback: Callable[[], None]) -> Handle:
        return asyncio.get_running_loop().call_later(delay_seconds, callback)


def random_token() -> str:
    """32 random bytes, base64url, for credentials, generations and CSRF."""
    return secrets.token_urlsafe(32)


def equal_strings(left: str | None, right: str | None) -> bool:
    """Constant-time equality that treats a missing value as unequal."""
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def session_required() -> HostFailure:
    return HostFailure(401, "SESSION_REQUIRED", "a live GUI session is required")


def log_session_refusal(failure: HostFailure, *, route: str, now_ms: int) -> None:
    """Record a refused session check; every other failure is ignored."""
    if failure.code not in SESSION_REFUSALS:
        return
    moment = datetime.fromtimestamp(now_ms / 1000, UTC).isoformat(timespec="milliseconds")
    record = {
        "event": "session_refused",
        "time": moment.replace("+00:00", "Z"),
        "code": failure.code,
        "status": failure.status,
        "route": route,
    }
    with suppress(OSError):
        print(json.dumps(record, separators=(",", ":")), file=sys.stderr, flush=True)


@dataclass(frozen=True)
class SessionMethod:
    name: str
    mutates: bool
    callable: bool
    state: str
    timeout_seconds: int | None = None
    stream: bool = False


@dataclass(frozen=True)
class SessionAuthority:
    """What one upstream probe established; copied into every session minted from it."""

    driver: str
    phase: str
    catalog_digest: str
    declaration_digest: str
    backend_epoch: str
    http_contract_version: int
    catalog_version: str
    methods: tuple[SessionMethod, ...]
    backend_phase: str | None = None


@dataclass
class View:
    credential: str
    sessions: OrderedDict[str, GuiSession] = field(default_factory=OrderedDict, repr=False)


@dataclass
class GuiSession:
    phase: str
    view: str
    generation: str
    csrf: str
    catalog_digest: str
    declaration_digest: str
    backend_epoch: str
    http_contract_version: int
    catalog_version: str
    methods: dict[str, SessionMethod]
    checked_invites: dict[str, int] = field(default_factory=dict, repr=False)


class SessionStore:
    """View credentials, their sessions and the one-time launch grant."""

    def __init__(
        self,
        config: HostConfig,
        *,
        clock: Clock | None = None,
        tokens: Callable[[], str] = random_token,
    ) -> None:
        self._clock = clock or SystemClock()
        self._tokens = tokens
        self._launch_grant = config.launch_grant
        self._launch_ttl_ms = config.launch_ttl_ms
        self._publication_path = config.publication_path
        self._views: list[View] = []
        self._binding = 0
        self._grant_used = False
        self._grant_lock = threading.Lock()
        self._launch_expires_at: int | None = (
            self._clock.now_ms() + self._launch_ttl_ms if self._publication_path is None else None
        )

    @property
    def now(self) -> int:
        return self._clock.now_ms()

    @property
    def active_count(self) -> int:
        return sum(len(view.sessions) for view in self._views)

    def activate_launch_grant(self) -> int | None:
        """Start the grant clock once publication exists; ``None`` while it does not."""
        if self._launch_expires_at is not None:
            return self._launch_expires_at
        if self._publication_path is None or not os.path.exists(self._publication_path):
            return None
        self._launch_expires_at = self._clock.now_ms() + self._launch_ttl_ms
        return self._launch_expires_at

    def grant_status(self, raw: str) -> GrantStatus:
        with self._grant_lock:
            return self._grant_state(raw)

    def _grant_state(self, raw: str) -> GrantStatus:
        if not equal_strings(raw, self._launch_grant):
            return "invalid"
        if self._grant_used:
            return "used"
        expires_at = self.activate_launch_grant()
        if expires_at is None or self._clock.now_ms() >= expires_at:
            return "expired"
        return "ok"

    def mint(self, grant: str, authority: SessionAuthority) -> tuple[GrantStatus, GuiSession | None]:
        with self._grant_lock:
            status = self._grant_state(grant)
            if status != "ok":
                return status, None
            view = View(self._tokens())
            session = self._issue(view, authority)
            self._views.append(view)
            self._grant_used = True
            return status, session

    def refresh(self, credential: str | None, authority: SessionAuthority) -> GuiSession:
        return self._issue(self.require_view(credential), authority)

    def require_view(self, credential: str | None) -> View:
        for view in self._views:
            if equal_strings(view.credential, credential):
                return view
        raise session_required()

    def invalidate_business_sessions(self) -> None:
        for view in self._views:
            view.sessions.clear()
        self._binding += 1

    def status(self, credential: str | None, generation: str | None) -> dict[str, bool | str]:
        view = self.require_view(credential)
        if self._current(view, generation) is not None:
            return {"current": True}
        if generation is not None and generation.startswith(f"{self._binding}."):
            return {"current": False, "reason": "evicted"}
        return {"current": False}

    def _current(self, view: View, generation: str | None, *, touch: bool = True) -> GuiSession | None:
        if generation is None or (session := view.sessions.get(generation)) is None:
            return None
        if touch:
            view.sessions.move_to_end(generation)
        return session

    def validate(self, credential: str | None, generation: str | None, *, touch: bool = True) -> GuiSession:
        view = self.require_view(credential)
        session = self._current(view, generation, touch=touch)
        if session is None:
            raise session_required()
        return session

    def csrf_matches(self, session: GuiSession, candidate: str | None) -> bool:
        return equal_strings(session.csrf, candidate)

    def revoke_view(self, session: GuiSession) -> None:
        self._views.remove(self.require_view(session.view))

    def _issue(self, view: View, authority: SessionAuthority) -> GuiSession:
        session = GuiSession(
            phase=authority.phase,
            view=view.credential,
            generation=f"{self._binding}.{self._tokens()}",
            csrf=self._tokens(),
            catalog_digest=authority.catalog_digest,
            declaration_digest=authority.declaration_digest,
            backend_epoch=authority.backend_epoch,
            http_contract_version=authority.http_contract_version,
            catalog_version=authority.catalog_version,
            methods={method.name: method for method in authority.methods},
        )
        if len(view.sessions) == MAX_SESSIONS_PER_VIEW:
            view.sessions.popitem(last=False)
        view.sessions[session.generation] = session
        return session


def require_same_origin(
    *,
    host: str | None,
    origin: str | None,
    fetch_site: str | None,
    listener_port: int | None,
    require_origin: bool,
) -> str:
    """Enforce the loopback Host, the exact Origin and same-origin Fetch Metadata."""
    if not host:
        raise HostFailure(403, "HTTP_HOST_DENIED", "Host header is required")
    try:
        parsed = urlsplit(f"http://{host}")
        port = parsed.port
        hostname = parsed.hostname or ""
    except ValueError:
        raise HostFailure(403, "HTTP_HOST_DENIED", "Host header is not a loopback origin") from None
    if (
        not is_loopback_name(hostname)
        or port is None
        or port == 80
        or port != listener_port
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or "@" in host
    ):
        raise HostFailure(403, "HTTP_HOST_DENIED", "Host header must name this loopback listener")
    shown = f"[{hostname}]" if ":" in hostname else hostname
    expected = f"http://{shown}:{port}"
    if origin is None:
        if require_origin:
            raise HostFailure(403, "ORIGIN_REQUIRED", "an explicit same-origin Origin header is required")
    elif origin != expected:
        raise HostFailure(403, "ORIGIN_REJECTED", "Origin does not match this loopback listener")
    if fetch_site is not None and fetch_site not in ("same-origin", "none"):
        raise HostFailure(403, "ORIGIN_REJECTED", "cross-site request metadata is not accepted")
    return expected
