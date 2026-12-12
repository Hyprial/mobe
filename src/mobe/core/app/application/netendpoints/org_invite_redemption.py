"""Compose the trusted issuer with the fixed authority's Org invitation handler."""

import time
from pathlib import Path
from typing import Any

from mobe.core.app.configuration.identity import bound_user_uid
from mobe.core.app.identity.jwks import JwksSource, JwksUnavailable
from mobe.core.app.identity.org_join_proof import verify_org_join_proof
from mobe.core.app.login.oidc import _request_json
from mobe.core.domain.cells.kinds.org.interface import serve_org_invite_redemption as settle_org_invite_redemption


def _issuer_document(url: str) -> object:
    status, data = _request_json(url, timeout=4.0)
    if status != 200:
        raise JwksUnavailable("Org join issuer public document unavailable")
    return data


def serve_org_invite_redemption(app: Any, data: dict[str, Any]) -> dict[str, object] | None:
    issuer = app.identity_issuer
    if not issuer:
        return None
    home = Path(app.mobe_home)
    owner = str(app.owner)
    serving_uid = bound_user_uid(home, owner, app.user_id, issuer)
    if serving_uid is None:
        return None

    def verify(proof: str) -> str | None:
        source = getattr(app, "_org_join_jwks", None)
        if source is None or source.issuer != issuer:
            source = app._org_join_jwks = JwksSource(issuer=issuer, request_json=_issuer_document)
        subject = verify_org_join_proof(proof, source=source, now=time.time())
        if (subject.issuer != issuer or app.identity_issuer != issuer or str(app.owner) != owner
                or bound_user_uid(home, owner, app.user_id, issuer) != serving_uid):
            return None
        return subject.uid

    return settle_org_invite_redemption(app, data, issuer=issuer, verify=verify, clock=time.time)
