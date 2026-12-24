"""A stand-in for the two list operations; it follows ``signed-roster-v1.md`` and verifies with the real R1 code."""

from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.app.application.netendpoints.reconciliation.roster_issue import SignedRosters
from mobe.core.domain.cells.kinds.org.signed_roster import sign_row, verify_row
from mobe.core.edge.services.forwarding import ForwardingSidecarError


def seed(label):
    return hashlib.sha256(b"mobe-signed-roster-test/" + label.encode()).digest()


def public(label):
    return base64.b64encode(Ed25519PrivateKey.from_private_bytes(seed(label)).public_key().public_bytes_raw()).decode()


class RosterSidecar:
    """One device's stored list. ``failure`` is raised by the next put instead of storing."""

    def __init__(self, org, page=2):
        self.org, self.page = org, page
        self.signer, self.rows, self.calls, self.failure = None, {}, [], None

    def __call__(self, op, params, *, timeout=None):
        self.calls.append((op, params))
        assert params["tailnetId"] == self.org
        return self.get(params) if op == "signed-roster-get" else self.put(params)

    @property
    def puts(self):
        return [params for op, params in self.calls if op == "signed-roster-put"]

    def read(self):
        return {device: row for device, (_, row) in self.rows.items()}

    def get(self, params):
        names = [name for name in sorted(self.rows) if name > params.get("after", "")]
        shown = names[:self.page]
        return {
            "tailnetId": self.org, "signer": self.signer, "offered": None, "digest": "d",
            "rows": [self.rows[name][0] for name in shown], "next": shown[-1] if len(names) > len(shown) else "",
        }

    def put(self, params):
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise ForwardingSidecarError("not now", code=failure)
        signer = params.get("signer")
        if signer is None:
            assert params["rows"] == []
            return {"tailnetId": self.org, "digest": "d", "refused": []}
        if self.signer not in (None, signer):
            raise ForwardingSidecarError("another key", code="ROSTER_SIGNER_CONFLICT")
        self.signer = signer
        for item in params["rows"]:
            raw, signature = (base64.b64decode(item[name], validate=True) for name in ("raw", "signature"))
            row = verify_row(raw, signature, [signer], self.org)
            old = self.rows.get(row["device"])
            assert old is None or (row["join"], row["n"]) > (old[1]["join"], old[1]["n"])
            self.rows[row["device"]] = (item, row)
        self.rows = {name: item for name, item in self.rows.items() if item[1]["signer"] == signer}
        return {"tailnetId": self.org, "digest": "d", "refused": []}

    def repin(self):
        self.signer = None


def table(root, role="authority", **fields):
    return SimpleNamespace(tailnet_id=root, role=role, closed=False, member_ready=True, revision=1, **fields)


def signed_rosters(app, label="owner-1"):
    """The object under test with a synthetic key; ``label`` of the result selects the key."""
    state = SimpleNamespace(label=label)
    rosters = SignedRosters(
        app, signer=lambda: public(state.label), sign=lambda raws: [sign_row(raw, seed(state.label)) for raw in raws],
    )
    rosters.test_key = state
    return rosters
