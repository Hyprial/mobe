# Decisions (D4 slice 4, 2026-12-07):
# - The grant is the authorization (owner 2026-12-07). The provider carries no key:
#   Magpie lets a provider at 127.0.0.1 be saved without one (keyOptional), and the
#   grantor's gateway takes the forwarded loopback request.
# - The id is derived from the whole origin (org, grantor, grantId), never from a
#   display name. The name is the id, so Magpie's freeName cannot rename it silently.
# - provider/save with new=true adds beside an existing id or name under the next
#   free one (provider.Add, v0.1.4777), so it is not create-only. The id and the name
#   are checked free first, and the saved state must show exactly that one new id.
# - Ownership is read from the row: our name, no preset, no key, chat at a loopback
#   /v1. Anything else under our id is a user edit or a foreign object: conflict,
#   nothing written or deleted.
# - Every provider action answers with the whole state; it is the read-back.
# Decisions (D4 slice 5, 2026-12-08):
# - The id cannot be turned back into an origin, so a private ledger lists the
#   origins whose provider may exist. A row is written before the first save and
#   dropped only after a withdrawal reads back absent, so a restart can still
#   withdraw what a revoked grant left behind.
# - A ledger that cannot be read changes nothing; one that cannot be written
#   stops the save it was meant to record.
# - A mapping that is not listening deactivates the provider; it comes back when
#   the mapping does. A grant that is no longer wanted is withdrawn unless the
#   caller says it is only unreadable now ("held").
# - A failed withdrawal keeps its row and is retried ("withdrawing"); a conflict
#   means the object is not provably ours, so the row is released and nothing is
#   written or deleted.
# Decisions (P2 grant boundary, 2026-12-12):
# - Operator mutations and grant reconciliation share one per-home lock through
#   MagpieMutationPolicy; unrelated homes never share a lock.
# - protected() consults the existing ledger, returning True for ledger-owned
#   IDs and ambiguous reserved mobe-grant- names (even when no ledger exists),
#   and raising ModelProviderError("grant_ledger_unreadable") when the ledger
#   cannot be read. Reserved names alone never prove grant ownership for
#   reconciliation or withdrawal.
# - While the current thread holds guard(), protected() caches one lazy ledger
#   snapshot (including None for unreadable) and clears it on outermost guard
#   exit or ledger write, avoiding repeated ledger reads/hashes per catalog().
"""Recipient Magpie provider for a model-gateway service grant."""

import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock, get_ident
from typing import Protocol

from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import PrivateAccessUnsupported, read_private_file, write_private_file_atomic

from .accounts import _rows
from .admin import MagpieManagement

_CHAT = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/v1")
GRANT_PROVIDER_PREFIX = "mobe-grant-"


class GrantOrigin(Protocol):
    org: str
    grantor: str
    grant_id: str


def provider_id(origin: GrantOrigin) -> str:
    digest = hashlib.sha256(json.dumps([origin.org, origin.grantor, origin.grant_id]).encode()).hexdigest()
    return GRANT_PROVIDER_PREFIX + digest[:24]


_Diagnostics = dict[tuple[str, str, str], tuple[str, str]]
_LEDGER_READ = ("ledger-read", "ledger_unreadable")
_LEDGER_WRITE = ("ledger-write", "ledger_unwritable")


class _ProviderFailure(ModelProviderError):
    def __init__(self, step: str, reason: str) -> None:
        super().__init__(reason)
        self.step = step


@contextmanager
def _during(step: str) -> Iterator[None]:
    try:
        yield
    except ModelProviderError as error:
        reason = error.reason
        if step in {"save-readback", "delete-readback"}:
            reason = "outcome_unknown"
        elif reason == "gateway_response" and error.detail == "timeout":
            reason = "gateway_timeout"
        raise _ProviderFailure(step, reason) from None
    except (OSError, PrivateAccessUnsupported):
        raise _ProviderFailure(step, "management_unavailable") from None


def _catalog(state: dict) -> dict[str, dict]:
    if not isinstance(state, dict) or state.get("fileError"):
        raise ModelProviderError("gateway_response")
    providers = {}
    for row in _rows(state, "providers"):
        ident = row.get("id")
        if not isinstance(ident, str) or not ident or ident in providers:
            raise ModelProviderError("gateway_response")
        providers[ident] = row
    return providers


def _owned(row: dict, ident: str) -> bool:
    return (
        row.get("name") == ident
        and row.get("preset") == ""
        and not _rows(row, "keyList", nullable=True)
        and _CHAT.fullmatch(str(row.get("chat"))) is not None
    )


class MagpieGrantProviders:
    def __init__(self, management: MagpieManagement):
        self._management = management

    def apply_granted_provider(self, origin: GrantOrigin, mapping: dict) -> dict:
        ident = provider_id(origin)
        chat = f"http://{mapping['loopbackHost']}:{mapping['actualPort']}/v1"
        with _during("management"):
            before = _catalog(self._management.request("providers"))
            row = before.get(ident)
            body = {"id": ident, "name": ident, "chat": chat}
            if row is None:
                if any(other.get("name") == ident for other in before.values()):
                    raise ModelProviderError("conflict")
                body["new"] = True
            elif not _owned(row, ident):
                raise ModelProviderError("conflict")
            elif row.get("chat") == chat:
                return {"providerId": ident, "state": "ready"}
        with _during("save"):
            result = self._management.request("provider/save", body)
        with _during("save-readback"):
            after = _catalog(result)
            saved = after.get(ident)
            if (
                set(after) - set(before) != {ident} - set(before)
                or saved is None
                or not _owned(saved, ident)
                or saved.get("chat") != chat
            ):
                raise ModelProviderError("outcome_unknown")
        return {"providerId": ident, "state": "ready"}

    def withdraw(self, origin: GrantOrigin) -> dict:
        ident = provider_id(origin)
        with _during("management"):
            row = _catalog(self._management.request("providers")).get(ident)
            if row is not None and not _owned(row, ident):
                raise ModelProviderError("conflict")
        if row is not None:
            with _during("delete"):
                result = self._management.request("provider/delete", {"id": ident})
            with _during("delete-readback"):
                if ident in _catalog(result):
                    raise ModelProviderError("outcome_unknown")
        return {"providerId": ident, "state": "removed"}


LEDGER_VERSION = 1
LEDGER_MAX_BYTES = 1 << 20


@dataclass(frozen=True, slots=True)
class OwnedOrigin:
    org: str
    grantor: str
    grant_id: str


def _key(origin: GrantOrigin) -> tuple[str, str, str]:
    return (origin.org, origin.grantor, origin.grant_id)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(pairs) != len(fields):
        raise ValueError("duplicate ledger field")
    return fields


def _read_ledger(path: Path) -> set[tuple[str, str, str]] | None:
    try:
        data, _ = read_private_file(path, max_bytes=LEDGER_MAX_BYTES)
        record = json.loads(data, object_pairs_hook=_unique_fields)
    except FileNotFoundError:
        try:
            for ancestor in path.parents:
                if ancestor.exists():
                    return set() if ancestor.is_dir() else None
        except OSError:
            return None
        return None
    except (OSError, PrivateAccessUnsupported, ValueError, RecursionError):
        return None
    if not isinstance(record, dict) or set(record) != {"version", "owned"}:
        return None
    if type(record["version"]) is not int or record["version"] != LEDGER_VERSION:
        return None
    rows = record["owned"]
    if not isinstance(rows, list) or not all(
        isinstance(row, list) and len(row) == 3 and all(isinstance(part, str) for part in row) for row in rows
    ):
        return None
    return {tuple(row) for row in rows}


def _write_ledger(path: Path, owned: set[tuple[str, str, str]]) -> bool:
    data = json.dumps({"version": LEDGER_VERSION, "owned": sorted(map(list, owned))}).encode()
    try:
        write_private_file_atomic(path, data)
    except (OSError, PrivateAccessUnsupported):
        return False
    return True


def _owned_provider_ids(path: Path) -> frozenset[str] | None:
    owned = _read_ledger(path)
    if owned is None:
        return None
    return frozenset(provider_id(OwnedOrigin(*key)) for key in owned)


def _is_reserved_grant_name(provider: str) -> bool:
    return isinstance(provider, str) and provider.lower().startswith(GRANT_PROVIDER_PREFIX)


class MutationPolicy(Protocol):
    def guard(self) -> AbstractContextManager[object]: ...
    def protected(self, provider: str) -> bool: ...


_UNSET = object()


class MagpieMutationPolicy:
    """Per-home mutation lock and fail-closed grant-ownership guard."""

    def __init__(
        self,
        ledger: Path,
        *,
        lock: AbstractContextManager[object] | None = None,
    ):
        self._ledger = Path(ledger)
        self._lock = RLock() if lock is None else lock
        self._guard_owner: int | None = None
        self._guard_depth = 0
        self._snapshot: frozenset[str] | None | object = _UNSET

    @contextmanager
    def guard(self) -> Iterator[None]:
        with self._lock:
            ident = get_ident()
            if self._guard_depth == 0:
                self._guard_owner = ident
                self._snapshot = _UNSET
            self._guard_depth += 1
            try:
                yield
            finally:
                self._guard_depth -= 1
                if self._guard_depth == 0:
                    self._guard_owner = None
                    self._snapshot = _UNSET

    def _invalidate(self) -> None:
        if self._guard_owner == get_ident():
            self._snapshot = _UNSET

    def _owned_snapshot(self) -> frozenset[str] | None:
        if self._guard_owner != get_ident():
            return _owned_provider_ids(self._ledger)
        if self._snapshot is _UNSET:
            self._snapshot = _owned_provider_ids(self._ledger)
        return self._snapshot

    def require_readable(self) -> frozenset[str]:
        owned = self._owned_snapshot()
        if owned is None:
            raise ModelProviderError("grant_ledger_unreadable")
        return owned

    def protected(self, provider: str) -> bool:
        return provider in self.require_readable() or _is_reserved_grant_name(provider)


def _invalidate_policy(policy: MutationPolicy) -> None:
    if isinstance(policy, MagpieMutationPolicy):
        policy._invalidate()


class MagpieGrantGateways:
    """Keep one owned provider per wanted grant, and only those, across restarts."""

    def __init__(
        self,
        management: MagpieManagement,
        ledger: Path,
        *,
        policy: MutationPolicy,
    ):
        if policy is None:
            raise TypeError("policy is required")
        self._providers = MagpieGrantProviders(management)
        self._ledger = Path(ledger)
        self._policy: MutationPolicy = policy

    def reconcile(
        self, wanted: Mapping[GrantOrigin, dict | str], held: Callable[[OwnedOrigin], bool],
        *, diagnostics: _Diagnostics | None = None,
    ) -> dict[tuple[str, str, str], str]:
        if diagnostics is None:
            diagnostics = {}
        with self._policy.guard():
            owned = _read_ledger(self._ledger)
            if owned is None:
                diagnostics.update({_key(origin): _LEDGER_READ for origin in wanted})
                return {_key(origin): "unavailable" for origin in wanted}
            recorded = set(owned)
            states = {}
            for origin, mapping in wanted.items():
                key = _key(origin)
                if not isinstance(mapping, dict):
                    states[key] = self._withdraw(origin, owned, diagnostics, "pending") if key in owned else "pending"
                    continue
                if key not in owned:
                    if not _write_ledger(self._ledger, owned | {key}):
                        diagnostics[key] = _LEDGER_WRITE
                        states[key] = "unavailable"
                        continue
                    _invalidate_policy(self._policy)
                    owned.add(key)
                    recorded = set(owned)
                states[key] = self._apply(origin, mapping, owned, diagnostics)
            for key in sorted(owned - set(map(_key, wanted))):
                origin = OwnedOrigin(*key)
                states[key] = "held" if held(origin) else self._withdraw(origin, owned, diagnostics, "removed")
            if owned != recorded:
                if _write_ledger(self._ledger, owned):
                    _invalidate_policy(self._policy)
                else:
                    for key in recorded - owned:
                        if states[key] != "conflict":
                            states[key] = "withdrawing"
                            diagnostics[key] = _LEDGER_WRITE
            return states

    def _apply(
        self, origin: GrantOrigin, mapping: dict, owned: set[tuple[str, str, str]], diagnostics: _Diagnostics
    ) -> str:
        try:
            self._providers.apply_granted_provider(origin, mapping)
        except _ProviderFailure as error:
            diagnostics[_key(origin)] = (error.step, error.reason)
            return self._failed(origin, owned, error, "unavailable")
        return "ready"

    def _withdraw(
        self, origin: GrantOrigin, owned: set[tuple[str, str, str]], diagnostics: _Diagnostics, done: str
    ) -> str:
        try:
            self._providers.withdraw(origin)
        except _ProviderFailure as error:
            diagnostics[_key(origin)] = (error.step, error.reason)
            return self._failed(origin, owned, error, "withdrawing")
        owned.discard(_key(origin))
        return done

    @staticmethod
    def _failed(origin: GrantOrigin, owned: set[tuple[str, str, str]], error: ModelProviderError, state: str) -> str:
        if error.reason != "conflict":
            return state
        owned.discard(_key(origin))
        return "conflict"
