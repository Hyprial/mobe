"""The organization registry and request mailbox routes of the sign-in stand-in (see ``_signin_stand_in``).

State lives in memory. A creator is not in the member index until it adds itself. Other members see ``creator: null``. A request proof is signed
when the authority lists the mailbox, so a request that waits longer than one proof lasts can still be approved.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any

if (siblings := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, siblings)

from _signin_stand_in import Account, Issuer, Reject, Request, b64url

REGISTRY = "/api/auth/mobe/org-registry/orgs"
MAILBOX = "/api/auth/mobe/org-request"
ADDRESS = "mobe-org:v2:"
REQUEST_MILLISECONDS = 3_600_000
INVITE_MILLISECONDS = 7 * 86_400_000
PROOF_SECONDS = 300
MAX_OPEN_MAILBOXES = 20
MAX_PENDING_REQUESTS = 50


def wire_bytes(value: object, length: int) -> str:
    """One canonical unpadded base64url value of exactly ``length`` bytes."""
    if isinstance(value, str):
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (binascii.Error, ValueError):
            raw = b""
        if len(raw) == length and b64url(raw) == value:
            return value
    raise Reject(400, "invalid_request")


class Registry:
    def __init__(self, issuer: Issuer) -> None:
        self.issuer = issuer
        self.orgs: dict[str, dict[str, Any]] = {}
        self.members: set[tuple[str, str]] = set()
        one = REGISTRY + "/{id}"
        for method, template, handler in (
            ("POST", REGISTRY, self.claim),
            ("GET", REGISTRY, self.listed),
            ("GET", REGISTRY + "/default", self.default),
            ("GET", one, self.read),
            ("GET", one + "/join-address", self.address),
            ("POST", one + "/join-address", self.set_address),
            ("POST", one + "/delete", self.delete),
            ("POST", one + "/members/self", self.join),
            ("POST", one + "/members/self/delete", self.leave),
            ("POST", one + "/members/remove", self.remove),
        ):
            issuer.route(method, template, handler)

    def view(self, row: dict[str, Any], account: Account) -> dict[str, Any]:
        return dict(row) if row["creator"] == account.uid else {**row, "creator": None}

    def personal(self, account: Account) -> dict[str, Any] | None:
        return next((row for row in self.orgs.values()
                     if row["creator"] == account.uid and row["type"] == "personal"), None)

    def visible(self, row: dict[str, Any], account: Account) -> bool:
        return row["creator"] == account.uid or (row["id"], account.uid) in self.members

    def row(self, request: Request) -> tuple[Account, dict[str, Any]]:
        account = self.issuer.account_for(request)
        row = self.orgs.get(request.params[0])
        if row is None:
            raise Reject(404, "org_not_found")
        return account, row

    def owned(self, request: Request) -> tuple[Account, dict[str, Any]]:
        account, row = self.row(request)
        if row["creator"] != account.uid:
            raise Reject(403, "forbidden")
        return account, row

    def claim(self, request: Request) -> tuple:
        account = self.issuer.account_for(request)
        org_id, kind = request.fields("id", "type")
        try:
            parsed = uuid.UUID(org_id)
        except ValueError:
            raise Reject(400, "invalid_request") from None
        if parsed.version != 4 or str(parsed) != org_id or kind not in ("personal", "group"):
            raise Reject(400, "invalid_request")
        row = self.orgs.get(org_id)
        if row is not None:
            if row["creator"] != account.uid:
                raise Reject(409, "org_id_conflict")
            if row["type"] != kind:
                raise Reject(409, "org_type_mismatch")
            return 200, {"outcome": "existing", "org": dict(row)}
        if kind == "personal" and (winner := self.personal(account)) is not None:
            raise Reject(409, "personal_org_exists", org=dict(winner))
        row = {"id": org_id, "type": kind, "creator": account.uid,
               "createdAt": int(self.issuer.clock() * 1000), "joinAddress": None}
        self.orgs[org_id] = row
        return 201, {"outcome": "created", "org": dict(row)}

    def listed(self, request: Request) -> tuple:
        account = self.issuer.account_for(request)
        return 200, {"orgs": [self.view(row, account) for row in self.orgs.values() if self.visible(row, account)]}

    def default(self, request: Request) -> tuple:
        row = self.personal(self.issuer.account_for(request))
        if row is None:
            raise Reject(404, "org_not_found")
        return 200, {"org": dict(row)}

    def read(self, request: Request) -> tuple:
        account, row = self.row(request)
        if not self.visible(row, account):
            raise Reject(404, "org_not_found")
        return 200, {"org": self.view(row, account)}

    def address(self, request: Request) -> tuple:
        account, row = self.row(request)
        if row["type"] == "personal" and row["creator"] != account.uid:
            raise Reject(404, "org_not_found")
        return 200, {name: row[name] for name in ("id", "type", "joinAddress")}

    def set_address(self, request: Request) -> tuple:
        _, row = self.owned(request)
        body = request.json()
        if set(body) != {"joinAddress"}:
            raise Reject(400, "invalid_request")
        address = body["joinAddress"]
        if address is not None:
            self.check_address(address, row["id"])
        row["joinAddress"] = address
        return 200, {"org": dict(row)}

    def check_address(self, address: object, org_id: str) -> None:
        if not isinstance(address, str) or not address.startswith(ADDRESS) or len(address) > 4096:
            raise Reject(400, "invalid_request")
        text = address.removeprefix(ADDRESS)
        try:
            record = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        except (binascii.Error, ValueError):
            raise Reject(400, "invalid_request") from None
        if not isinstance(record, dict) or record.get("orgId") != org_id or record.get("issuer") != self.issuer.origin:
            raise Reject(400, "invalid_request")

    def delete(self, request: Request) -> tuple:
        _, row = self.owned(request)
        del self.orgs[row["id"]]
        self.members = {pair for pair in self.members if pair[0] != row["id"]}
        return 200, {"id": row["id"], "deleted": True}

    def join(self, request: Request) -> tuple:
        account, row = self.row(request)
        if row["type"] == "personal" and row["creator"] != account.uid:
            raise Reject(404, "org_not_found")
        pair = (row["id"], account.uid)
        created = pair not in self.members
        self.members.add(pair)
        return 201 if created else 200, {"orgId": row["id"], "memberUid": account.uid, "created": created}

    def drop(self, org_id: str, member: str) -> bool:
        pair = (org_id, member.removeprefix("u."))
        found = pair in self.members
        self.members.discard(pair)
        return found

    def leave(self, request: Request) -> tuple:
        account = self.issuer.account_for(request)
        org_id = request.params[0]
        return 200, {"orgId": org_id, "memberUid": account.uid, "deleted": self.drop(org_id, account.uid)}

    def remove(self, request: Request) -> tuple:
        _, row = self.owned(request)
        member = request.fields("memberUid")[0]
        return 200, {"orgId": row["id"], "memberUid": member, "deleted": self.drop(row["id"], member)}


class Mailboxes:
    def __init__(self, issuer: Issuer) -> None:
        self.issuer = issuer
        self.boxes: dict[str, dict[str, Any]] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        for method, template, handler in (
            ("POST", MAILBOX + "/mailbox", self.create),
            ("GET", MAILBOX + "/mailbox/requests", self.listed),
            ("POST", MAILBOX + "/mailbox/close", self.close),
            ("POST", MAILBOX + "/request", self.post),
            ("GET", MAILBOX + "/request/{id}", self.read),
            ("POST", MAILBOX + "/request/{id}/reply", self.reply),
        ):
            issuer.route(method, template, handler)

    def now(self) -> int:
        return int(self.issuer.clock() * 1000)

    def create(self, request: Request) -> tuple:
        account = self.issuer.account_for(request)
        body = request.json() if request.body else {}
        purpose = body.get("purpose", "public")
        if set(body) - {"purpose"} or purpose not in ("invite", "public"):
            raise Reject(400, "invalid_request")
        if sum(box["uid"] == account.uid and not box["closed"] for box in self.boxes.values()) >= MAX_OPEN_MAILBOXES:
            raise Reject(409, "mailbox_limit_reached")
        mailbox_id, capability = secrets.token_urlsafe(16), "mbc_" + secrets.token_urlsafe(32)
        now = self.now()
        self.boxes[mailbox_id] = {"uid": account.uid, "capability": capability, "closed": False}
        answer = {"mailboxId": mailbox_id, "capability": capability, "createdAt": now}
        if purpose == "invite":
            answer["expiresAt"] = now + INVITE_MILLISECONDS
        return 201, answer

    def authority(self, request: Request, *, closed_is_fine: bool = False) -> str:
        offered = request.bearer().encode()
        for mailbox_id, box in self.boxes.items():
            if secrets.compare_digest(box["capability"].encode(), offered):
                if box["closed"] and not closed_is_fine:
                    raise Reject(410, "mailbox_closed")
                return mailbox_id
        raise Reject(401, "invalid_token")

    def status(self, entry: dict[str, Any]) -> str:
        if entry["status"] == "pending" and entry["expiresAt"] <= self.now():
            return "expired"
        return entry["status"]

    def post(self, request: Request) -> tuple:
        account = self.issuer.account_for(request)
        mailbox_id, device_key, nonce = request.fields("mailboxId", "devicePublicKey", "nonce")
        wire_bytes(device_key, 32)
        wire_bytes(nonce, 16)
        box = self.boxes.get(mailbox_id)
        if box is None:
            raise Reject(404, "mailbox_not_found")
        if box["closed"]:
            raise Reject(410, "mailbox_closed")
        for entry in self.requests.values():
            if ((entry["mailboxId"], entry["uid"], entry["devicePublicKey"]) == (mailbox_id, account.uid, device_key)
                    and self.status(entry) in ("pending", "replied") and entry["expiresAt"] > self.now()):
                return 200, self.receipt(entry)
        if sum(e["mailboxId"] == mailbox_id and self.status(e) == "pending" for e in self.requests.values()) >= MAX_PENDING_REQUESTS:
            raise Reject(429, "mailbox_full")
        now = self.now()
        entry = {"requestId": secrets.token_urlsafe(16), "mailboxId": mailbox_id, "uid": account.uid,
                 "name": account.username, "devicePublicKey": device_key, "nonce": nonce, "status": "pending",
                 "createdAt": now, "expiresAt": now + REQUEST_MILLISECONDS, "repliedAt": None,
                 "replyCiphertext": None, "reason": None}
        self.requests[entry["requestId"]] = entry
        return 201, self.receipt(entry)

    def receipt(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {name: entry[name] for name in ("mailboxId", "requestId", "status", "createdAt", "expiresAt")}

    def read(self, request: Request) -> tuple:
        account = self.issuer.account_for(request)
        entry = self.requests.get(request.params[0])
        if entry is None or entry["uid"] != account.uid:
            raise Reject(404, "request_not_found")
        if self.boxes[entry["mailboxId"]]["closed"]:
            raise Reject(410, "mailbox_closed")
        names = ("requestId", "mailboxId", "createdAt", "expiresAt", "repliedAt", "replyCiphertext", "reason")
        return 200, {**{name: entry[name] for name in names}, "status": self.status(entry)}

    def proof(self, entry: dict[str, Any]) -> str:
        now = int(self.issuer.clock())
        return self.issuer.sign("mobe-org-request-proof+jwt", {
            "iss": self.issuer.origin, "aud": "mobe-org-request-authority", "sub": entry["uid"],
            "preferred_username": entry["name"], "requestId": entry["requestId"], "mailboxId": entry["mailboxId"],
            "devicePublicKey": entry["devicePublicKey"], "nonce": entry["nonce"], "jti": secrets.token_urlsafe(16),
            "iat": now, "exp": now + PROOF_SECONDS,
        })

    def listed(self, request: Request) -> tuple:
        mailbox_id = self.authority(request)
        wanted, limit = request.query.get("status", "pending"), request.query.get("limit", "200")
        if wanted not in ("pending", "all") or not limit.isdecimal() or not 1 <= int(limit) <= 200:
            raise Reject(400, "invalid_request")
        rows = []
        for entry in self.requests.values():
            status = self.status(entry)
            if entry["mailboxId"] != mailbox_id or (wanted == "pending" and status != "pending"):
                continue
            names = ("requestId", "uid", "devicePublicKey", "nonce", "createdAt", "expiresAt", "repliedAt")
            row = {**{name: entry[name] for name in names}, "status": status}
            if status == "pending":
                row["proof"] = self.proof(entry)
            rows.append(row)
        return 200, {"mailboxId": mailbox_id, "requests": rows[:int(limit)]}

    def reply(self, request: Request) -> tuple:
        mailbox_id = self.authority(request)
        entry = self.requests.get(request.params[0])
        if entry is None or entry["mailboxId"] != mailbox_id:
            raise Reject(404, "request_not_found")
        body = request.json()
        decision = body.get("decision")
        if decision == "approve" and set(body) == {"decision", "replyCiphertext"}:
            sealed = body["replyCiphertext"]
            if not isinstance(sealed, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,32768}", sealed):
                raise Reject(400, "invalid_request")
            change = {"status": "replied", "replyCiphertext": sealed}
        elif decision == "refuse" and set(body) == {"decision", "reason"}:
            reason = body["reason"]
            if not isinstance(reason, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", reason):
                raise Reject(400, "invalid_request")
            change = {"status": "refused", "reason": reason}
        else:
            raise Reject(400, "invalid_request")
        status = self.status(entry)
        if status == "expired":
            raise Reject(410, "request_expired")
        if status != "pending":
            raise Reject(409, "request_not_pending", status=status)
        entry.update(change, repliedAt=self.now())
        return 201, {"requestId": entry["requestId"], "status": entry["status"], "repliedAt": entry["repliedAt"]}

    def close(self, request: Request) -> tuple:
        mailbox_id = self.authority(request, closed_is_fine=True)
        self.boxes[mailbox_id]["closed"] = True
        return 200, {"mailboxId": mailbox_id, "closed": True}
