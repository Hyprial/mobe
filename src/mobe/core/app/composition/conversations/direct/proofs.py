"""Signer-independent, issuer-attested identities on private device channels."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
from typing import Any

from mobe.core.app.application.onboarding.service import default_profile_resolver
from mobe.core.app.configuration.network_profile import issuer_transport
from mobe.core.app.identity.jwks import JwksSource
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.app.user_key.issuer.client import IssuerClient
from mobe.core.app.user_key.issuer.state import IssuerState
from mobe.identity import IdentityCredentialService, UserKey
from mobe.kernel import canonical_user_uri, is_user_id_segment, parse_user_uri

from .channel import Channel, Device


def _lookup(home: Path, profile: Any, subject: str, key_id: str) -> dict:
    """Look up only the local account's existing public documents."""
    def lookup(post_json, get_json):
        client = IssuerClient(issuer=profile.issuer, post_json=post_json)
        return client.lookup(subject=subject, key_id=key_id)

    identity = IdentityCredentialService()
    try:
        return identity.with_access_token(
            home, issuer=profile.issuer, client_id=profile.client_id,
            transport=issuer_transport(os.environ, home=home), action=lookup, timeout=8.0,
        )
    finally:
        identity.close()


class MemberProofs:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._source: JwksSource | None = None

    def _profile(self, link: Channel) -> Any:
        profile = default_profile_resolver(Path(self.app.mobe_home))
        if urlsplit(link.issuer).scheme != "https" or profile.issuer != link.issuer:
            raise ValueError("untrusted account issuer")
        return profile

    def _keys(self, link: Channel):
        with self._lock:
            if not self._source or self._source.issuer != link.issuer:
                profile = self._profile(link)
                self._source = JwksSource.from_transport(
                    issuer=profile.issuer,
                    transport=issuer_transport(os.environ, home=Path(self.app.mobe_home)),
                    timeout=5.0,
                )
            source = self._source
        return source()

    def _verify(self, link: Channel, device: Device, user: str, frame: dict):
        binding, revocations = frame["binding"], frame["revocations"]
        if not all(isinstance(v, str) and 0 < len(v) <= 65536 for v in (binding, revocations)):
            raise ValueError("missing member proof")
        keys, now = self._keys(link), time.time()
        signed = UserKey.verify_binding(binding, issuer=link.issuer, keys=keys, now=now)
        revoked = UserKey.verify_revocations(revocations, issuer=link.issuer, keys=keys, now=now)
        if (signed.sub != revoked.sub or user != canonical_user_uri("u." + signed.sub)
                or not is_user_id_segment(parse_user_uri(user) or "")
                or signed.owner != parse_user_uri(device.owner)
                or signed.device_uid != device.uid):
            raise ValueError("inconsistent member proof")
        return signed, revoked

    def confirm(self, link: Channel, user: str, frame: dict) -> None:
        signed, revoked = self._verify(link, link.remote, user, frame)
        state = IssuerState(
            state_dir=Path(self.app.state_dir) / "direct-user-trust", owner=signed.owner,
            subject=signed.sub, issuer=link.issuer,
        )
        token = frame["revocations"]
        if state.revocation_token() != token and not state.record_revocation(
            revoked=revoked, revocation_token=token,
        ):
            raise ValueError("stale member proof")
        if signed.key_id in revoked.revoked_key_ids:
            raise ValueError("revoked member proof")

    def public(self, link: Channel) -> dict:
        home = Path(self.app.mobe_home)
        profile = self._profile(link)
        status = signer_for(self.app).status()
        key = status["keyId"]
        if status["state"] not in ("bound", "unbound") or not UserKey.valid_key_id(key):
            raise ValueError("no current account key")
        subject = (parse_user_uri(link.source) or "").removeprefix("u.")
        state = IssuerState(
            state_dir=Path(self.app.state_dir), owner=self.app.owner, subject=subject, issuer=link.issuer,
        )
        frame = {"binding": state.binding_token(key), "revocations": state.revocation_token()}
        if all(frame.values()):
            try:
                signed, revoked = self._verify(link, link.local, link.source, frame)
            except UserKey.Error:
                pass
            else:
                if (signed.owner == self.app.owner and signed.key_id == key
                        and signed.public_key == status["publicKey"] and key not in revoked.revoked_key_ids):
                    return frame
                raise ValueError("inconsistent local account key")
        answer = _lookup(home, profile, subject, key)
        token = answer["revocations"]
        revoked = UserKey.verify_revocations(token, issuer=link.issuer, keys=self._keys(link), now=time.time())
        if revoked.sub != subject or not state.record_revocation(revoked=revoked, revocation_token=token):
            raise ValueError("stale local revocations")
        signed, revoked = self._verify(link, link.local, link.source, answer)
        if (signed.owner != self.app.owner or signed.key_id != key or signed.public_key != status["publicKey"]
                or not state.record(binding=signed, binding_token=answer["binding"],
                                    revoked=revoked, revocation_token=token)):
            raise ValueError("unverified local account key")
        return {"binding": answer["binding"], "revocations": token}
