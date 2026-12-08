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
"""Recipient Magpie provider for a model-gateway service grant."""

import hashlib
import json
import re
from typing import Protocol

from mobe.core.runtime.ports import ModelProviderError

from .accounts import _rows
from .admin import MagpieManagement

_CHAT = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/v1")


class GrantOrigin(Protocol):
    org: str
    grantor: str
    grant_id: str


def provider_id(origin: GrantOrigin) -> str:
    digest = hashlib.sha256(json.dumps([origin.org, origin.grantor, origin.grant_id]).encode()).hexdigest()
    return "mobe-grant-" + digest[:24]


def _catalog(state: dict) -> dict[str, dict]:
    if state.get("fileError"):
        raise ModelProviderError("gateway_response")
    return {row.get("id"): row for row in _rows(state, "providers")}


def _after(state: dict) -> dict[str, dict]:
    try:
        return _catalog(state)
    except ModelProviderError:
        raise ModelProviderError("outcome_unknown") from None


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
        after = _after(self._management.request("provider/save", body))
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
        row = _catalog(self._management.request("providers")).get(ident)
        if row is not None:
            if not _owned(row, ident):
                raise ModelProviderError("conflict")
            if ident in _after(self._management.request("provider/delete", {"id": ident})):
                raise ModelProviderError("outcome_unknown")
        return {"providerId": ident, "state": "removed"}
