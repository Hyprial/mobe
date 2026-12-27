"""A stand-in for the two list operations; it follows ``signed-roster-v1.md`` and verifies with the real R1 code."""

from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.app.application.netendpoints.reconciliation.roster_issue import SignedRosters
from mobe.core.domain.cells.kinds.org.signed_roster import STATES, sign_row, verify_row
from mobe.core.edge.services.forwarding import ForwardingSidecarError


def seed(label):
    return hashlib.sha256(b"mobe-signed-roster-test/" + label.encode()).digest()


def public(label):
    return base64.b64encode(Ed25519PrivateKey.from_private_bytes(seed(label)).public_key().public_bytes_raw()).decode()


class RosterSidecar:
    """One device's stored list. ``failure`` is raised by the next put instead of storing.

    In the networks of ``memberships`` this device is an ordinary member. ``several`` means
    more than one valid managing device: only a put with ``signer`` is refused then.
    """

    def __init__(self, org, page=2):
        self.org, self.page = org, page
        self.signer, self.rows, self.calls, self.failure = None, {}, [], None
        self.memberships, self.several = set(), False

    def __call__(self, op, params, *, timeout=None):
        self.calls.append((op, params))
        if params["tailnetId"] in self.memberships:
            empty = {"tailnetId": params["tailnetId"], "digest": "d"}
            if op == "signed-roster-get":
                return empty | {"signer": None, "offered": None, "rows": [], "next": ""}
            assert "signer" not in params and params["rows"] == []
            return empty | {"refused": []}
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
        if self.several:
            raise ForwardingSidecarError("several managing devices", code="AUTHORITY_REQUIRED")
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

    def lose(self):
        """Forget everything and return the rows as another device still holds them."""
        kept, self.rows, self.signer = self.rows, {}, None
        return kept

    def receive(self, rows):
        """Merge rows from another device: ``join``, then the further removal, then ``n``."""
        for device, item in rows.items():
            mine = self.rows.get(device)
            if mine is None or self._place(item[1]) > self._place(mine[1]):
                self.rows[device] = item

    @staticmethod
    def _place(row):
        return row["join"], STATES.index(row["state"]), row["n"]


def table(root, role="authority", **fields):
    return SimpleNamespace(
        tailnet_id=root, role=role, closed=False, member_ready=True, revision=1, authority_device_ids=("a",), **fields,
    )


def signed_rosters(app, label="owner-1"):
    """The object under test with a synthetic key; ``label`` of the result selects the key."""
    state = SimpleNamespace(label=label)
    rosters = SignedRosters(
        app, signer=lambda: public(state.label), sign=lambda raws: [sign_row(raw, seed(state.label)) for raw in raws],
    )
    rosters.test_key = state
    return rosters
