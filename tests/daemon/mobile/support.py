'''Test doubles and isolated fixtures for mobile pairing and authorization tests.'''

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mobe.core.app.configuration.identity import bound_user_uid
from mobe.core.edge.api.request_catalog.mobile.codec import NODEKEY_RE, TAILCAT_ADDRESS_RE
from mobe.core.edge.api.request_catalog.mobile.state import MobileAccessStore
from mobe.identity import HomeBinding, write_settings_identity

VECTOR_OWNER_UID = 'u:test'
VECTOR_SERVER_PUBLIC = 'nodekey:' + ('0' * 63) + '1'
VECTOR_TARGET_HOST = 'h.g6emb5da7ocvmy7ms74nhhexwz'
VECTOR_ADDRESS = 'tcINTROPLACEHOLDER'
CLIENT_PUBLIC_A = 'nodekey:' + ('a' * 64)
CLIENT_PUBLIC_B = 'nodekey:' + ('b' * 64)

TEST_OWNER = 'alice'
TEST_USER_ID = '00000000-0000-4000-8000-000000000001'
TEST_OWNER_UID = f'u.{TEST_USER_ID}'
TEST_ISSUER = 'https://auth.example.test'


class FakeClock:
    def __init__(self, now_ms: int = 1_794_412_500_000) -> None:
        self._now = now_ms

    def __call__(self) -> int:
        return self._now

    def advance_ms(self, delta: int) -> int:
        self._now += delta
        return self._now


class FakeForwardingSupervisor:
    def __init__(self, *, state: str = 'running', server_public: str | None = VECTOR_SERVER_PUBLIC, address: str | None = None, has_backend: bool = True) -> None:
        self.state, self._ok = state, has_backend
        self._ctrl = SimpleNamespace(server_public=server_public, live_address=lambda: address)

    def endpoints(self) -> Any:
        return SimpleNamespace(controller=self._ctrl) if self._ok else None

    def close(self) -> None:
        return None


def bind_home_identity(home: Path, *, owner: str = TEST_OWNER, user_id: str = TEST_USER_ID, issuer: str = TEST_ISSUER) -> str:
    write_settings_identity(owner, mode='oidc', issuer=issuer, user_id=user_id, home_account=HomeBinding(issuer=issuer, user_id=user_id, owner=owner), mobe_home=home)
    return f'u.{user_id}'


@dataclass
class FakeDaemonApp:
    mobe_home: Path
    owner: str | None = TEST_OWNER
    user_id: str | None = TEST_USER_ID
    user_issuer: str = TEST_ISSUER
    restore_done: bool = True
    forwarding_supervisor: Any = None
    logs: list[tuple[str, str, str, dict[str, Any]]] = field(default_factory=list)
    _store: MobileAccessStore | None = None

    def __post_init__(self) -> None:
        self.state_dir = self.mobe_home / 'state'
        if self._store is None:
            self._store = MobileAccessStore(self.state_dir / 'mobile-access.json', log=self._log)
            self._store.bump_generation()

    def is_restore_complete(self) -> bool:
        return self.restore_done

    def mobile_access_store(self) -> MobileAccessStore:
        assert self._store is not None
        return self._store

    def trusted_owner_uid(self) -> str | None:
        return None if not self.owner else bound_user_uid(self.mobe_home, self.owner, self.user_id, self.user_issuer)

    def mobile_forwarding_server_public(self) -> str | None:
        sup = self.forwarding_supervisor
        if sup is None or getattr(sup, 'state', None) != 'running':
            return None
        pub = getattr(getattr(sup.endpoints() if callable(getattr(sup, 'endpoints', None)) else None, 'controller', None), 'server_public', None)
        return pub if isinstance(pub, str) and NODEKEY_RE.fullmatch(pub) else None

    def mobile_forwarding_intro(self) -> tuple[str, str] | None:
        pub = self.mobile_forwarding_server_public()
        if pub is None:
            return None
        fn = getattr(self.forwarding_supervisor, 'endpoints', None)
        live = getattr(getattr(fn() if callable(fn) else None, 'controller', None), 'live_address', None)
        addr = live() if callable(live) else None
        return (addr, pub) if isinstance(addr, str) and TAILCAT_ADDRESS_RE.fullmatch(addr) else None

    def _log(self, lvl: str, comp: str, ev: str, **kw: Any) -> None:
        self.logs.append((lvl, comp, ev, kw))
