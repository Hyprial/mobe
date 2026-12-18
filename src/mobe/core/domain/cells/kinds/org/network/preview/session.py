"""One-shot checked invitations confined to a serving daemon and its admitted GUI host."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import secrets
import threading
import time
from typing import Any

from mobe.identity import decode_invite, encode_invite, read_login_generation
from mobe.kernel import DaemonRequestError, ipc_errors

from ..create.metadata import org_key_for_space_id, validate_name
from ..request.invitations import is_account_invitation


@dataclass(frozen=True, repr=False)
class Checked:
    link: Any
    digest: str
    proof: str
    identity: tuple
    expires: int

    def verify(self, app, service, *, actor=False):
        current = _identity(app, service, self.link)
        if actor:
            current = (*current[:-1], self.identity[-1])
        if self.identity != current or _now() >= self.expires:
            raise _invalid()


_lock = threading.Lock()


def _now():
    return time.time_ns() // 1_000_000


def _invalid():
    return DaemonRequestError("INVITE_INVALID", "Check the invitation again.")


def _unavailable():
    return DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Invitation check unavailable.")


def _identity(app, service, link):
    generation = read_login_generation(service._home)
    _, device = service._validate_join(link)
    if generation is None or not app.epoch or not app.owner or not app.user_id:
        raise _invalid()
    return (
        app.epoch, app.owner, app.user_id, generation, device.owner, device.device_id,
        device.device_uid, device.client_public, device.server_public, device.key_generation,
        getattr(getattr(app, "_ipc_peer", None), "pid", None),
    )


def preview(app, service, params):
    if set(params) != {"link"} or not isinstance(params["link"], str) or not params["link"].strip():
        raise _invalid()
    raw = params["link"]
    if is_account_invitation(raw):
        raise _unavailable()
    link = decode_invite(raw)
    if not link.tailnet or link.tailnet["version"] != 3 or link.org != org_key_for_space_id(link.space_id):
        raise _invalid()
    if link.parent_org is not None:
        raise _unavailable()
    principal = _identity(app, service, link)
    digest = hashlib.sha256(encode_invite(link).encode()).hexdigest()
    port = service._tailnet_port()
    if not callable(getattr(port, "preview_invitation", None)) or not callable(getattr(port, "confirm_invitation", None)):
        raise _unavailable()
    result = port.preview_invitation(link.tailnet, digest)
    if (
        set(result) != {"name", "spaceId", "expiresAtMs", "proof"}
        or result["spaceId"] != link.space_id or type(result["expiresAtMs"]) is not int
        or not isinstance(result["proof"], str) or not 0 < len(result["proof"]) <= 256
        or result["expiresAtMs"] > link.tailnet["expiresAtMs"]
    ):
        raise _invalid()
    name = validate_name(result["name"])
    expires = min(result["expiresAtMs"], _now() + 120_000)
    checked = Checked(link, digest, result["proof"], principal, expires)
    checked.verify(app, service)
    token = secrets.token_urlsafe(32)
    with _lock:
        cache = getattr(app, "_checked_invites", {})
        cache = {k: v for k, v in cache.items() if v.identity == principal and v.expires > _now()}
        while len(cache) >= 64:
            cache.pop(next(iter(cache)))
        cache[token] = checked
        app._checked_invites = cache
    return dict(name=name, spaceId=link.space_id, expiresAtMs=expires, operationId=token)


def take(app, service, params):
    if set(params) != {"operationId"} or not isinstance(params["operationId"], str):
        raise _invalid()
    with _lock:
        checked = getattr(app, "_checked_invites", {}).pop(params["operationId"], None)
    if checked is None:
        raise _invalid()
    checked.verify(app, service)
    return checked
