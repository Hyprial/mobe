# Decision record (file header; no inline comments by repository rule):
# - Moved from core/edge/adapters/transport/transport/keys.py into core/runtime/ports/transport
#   so domain/messaging and transport adapters share key-space formatting through runtime/ports.
# - The msg/ namespace is owned by the delivery line and disjoint from registry/ (agent-entity
#   line) by construction. Queries must use concrete forms because a queryable replies with the
#   query's own key expression, which a wildcard cannot be.
"""Canonical, versioned Zenoh key-expression layout."""

from __future__ import annotations

import base64
import re

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._:-]+$")

AGENT_TELEPORT_OPS = ("prepare", "chunk", "receive", "commit", "abort")


def _orgfs_segment(value: str, *, name: str) -> str:
    if not isinstance(value, str) or _SAFE_SEGMENT.fullmatch(value) is None:
        raise ValueError(f"{name} must be a safe key segment")
    return value


class KeySpace:
    prefix = "mobe/v1"

    @staticmethod
    def encode_identity(value: str) -> str:
        if not value:
            raise ValueError("identity must not be empty")
        if _SAFE_SEGMENT.fullmatch(value):
            return value
        encoded = (
            base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")
        )
        return f"~{encoded}"

    @staticmethod
    def decode_identity(value: str) -> str:
        if not value.startswith("~"):
            return value
        encoded = value[1:]
        padding = "=" * (-len(encoded) % 4)
        return base64.urlsafe_b64decode(encoded + padding).decode("utf-8")

    def announced_identity(self, segment: str) -> str | None:
        """Read a device name from a received key; None when it is not valid.

        An encoded segment must be the canonical encoding of a nonblank name.
        Older daemons announce a mailbox name without encoding it, so a
        segment without the encoding marker is read as it is.
        """

        try:
            identity = self.decode_identity(segment)
            canonical = self.encode_identity(identity)
        except ValueError:
            return None
        if not identity.strip() or segment.startswith("~") and canonical != segment:
            return None
        return identity

    def owner_direct(self, device: str) -> str:
        return f"{self.prefix}/owner-direct/v1/{self.encode_identity(device)}"

    def direct_message(self, device: str) -> str:
        return f"{self.prefix}/dm/{self.encode_identity(device)}"

    def group_channel(self, device: str) -> str:
        return f"{self.prefix}/group/v1/{self.encode_identity(device)}"

    def conversation_sync(self, device: str) -> str:
        return f"{self.prefix}/conversation-sync/v1/{self.encode_identity(device)}"

    def user_device(self, owner: str, device: str) -> str:
        return f"{self.prefix}/user-device/{self.encode_identity(owner)}/{self.encode_identity(device)}"

    def feed_read(self, device: str) -> str:
        return f"{self.prefix}/feed-read/{self.encode_identity(device)}"

    def _pac_workflow(self, owner: str, node: str) -> str:
        return f"{self.prefix}/pac-workflow/{self.encode_identity(owner)}/{self.encode_identity(node)}"

    def pac_workflow_request(self, owner: str, node: str) -> str:
        return f"{self._pac_workflow(owner, node)}/request"

    def pac_workflow_reply(self, owner: str, node: str, token: str) -> str:
        return f"{self._pac_workflow(owner, node)}/reply/{self.encode_identity(token)}"

    def pac_workflow_reply_all(self, owner: str, node: str) -> str:
        return f"{self._pac_workflow(owner, node)}/reply/*"

    def is_pac_workflow_reply(self, key: str, token: str) -> bool:
        return key.startswith(f"{self.prefix}/pac-workflow/") and key.endswith(f"/reply/{self.encode_identity(token)}")

    def inbox(self, actor: str, message_id: str) -> str:
        return f"{self.prefix}/inbox/{self.encode_identity(actor)}/{self.encode_identity(message_id)}"

    def inbox_all(self, actor: str) -> str:
        return f"{self.prefix}/inbox/{self.encode_identity(actor)}/**"

    def receipt(self, sender: str, message_id: str) -> str:
        return f"{self.prefix}/receipt/{self.encode_identity(sender)}/{self.encode_identity(message_id)}"

    def receipt_all(self, sender: str) -> str:
        return f"{self.prefix}/receipt/{self.encode_identity(sender)}/**"

    def receipt_any(self) -> str:
        return f"{self.prefix}/receipt/**"

    def fetch_receipt(self, sender: str, message_id: str) -> str:
        """Queryable proof that a pull consumer fetched one inbox row."""

        return (
            f"{self.prefix}/fetch-receipt/{self.encode_identity(sender)}/"
            f"{self.encode_identity(message_id)}"
        )

    def fetch_receipt_any(self) -> str:
        return f"{self.prefix}/fetch-receipt/**"

    def parse_fetch_receipt(self, key: str) -> tuple[str, str] | None:
        """The sender and message of a received fetch receipt; None when it is not one."""

        prefix = f"{self.prefix}/fetch-receipt/"
        if not key.startswith(prefix):
            return None
        segments = key[len(prefix) :].split("/")
        if len(segments) != 2 or not all(segments):
            return None
        return self.decode_identity(segments[0]), self.decode_identity(segments[1])

    def custody(self, mailbox: str, message_id: str) -> str:
        return f"{self.prefix}/custody/{self.encode_identity(mailbox)}/{self.encode_identity(message_id)}"

    def custody_all(self, mailbox: str) -> str:
        return f"{self.prefix}/custody/{self.encode_identity(mailbox)}/**"

    def custody_receipt(self, sender: str, message_id: str) -> str:
        return f"{self.prefix}/custody-receipt/{self.encode_identity(sender)}/{self.encode_identity(message_id)}"

    def custody_receipt_any(self) -> str:
        return f"{self.prefix}/custody-receipt/**"

    def system_notice(self, node: str, message_id: str) -> str:
        """A non-receipted alarm addressed to the sender's daemon."""

        return (
            f"{self.prefix}/system-notice/{self.encode_identity(node)}/"
            f"{self.encode_identity(message_id)}"
        )

    def system_notice_all(self, node: str) -> str:
        return f"{self.prefix}/system-notice/{self.encode_identity(node)}/**"

    def progress(self, node: str, message_id: str) -> str:
        """A non-receipted progress event addressed to the sender's daemon."""

        return (
            f"{self.prefix}/progress/{self.encode_identity(node)}/"
            f"{self.encode_identity(message_id)}"
        )

    def progress_all(self, node: str) -> str:
        return f"{self.prefix}/progress/{self.encode_identity(node)}/**"

    def registry(self, actor: str) -> str:
        return f"{self.prefix}/registry/{self.encode_identity(actor)}"

    def actor_liveliness(self, actor: str) -> str:
        return f"{self.prefix}/liveliness/actor/{self.encode_identity(actor)}"

    def actor_liveliness_all(self) -> str:
        return f"{self.prefix}/liveliness/actor/*"

    def parse_actor_liveliness(self, key: str) -> str | None:
        """The announced actor of a received token key; None when it is not one."""

        prefix = f"{self.prefix}/liveliness/actor/"
        if not key.startswith(prefix):
            return None
        return self.announced_identity(key[len(prefix) :])

    def mailbox_liveliness(self, node: str) -> str:
        return f"{self.prefix}/liveliness/mailbox/{self.encode_identity(node)}"

    def mailbox_liveliness_keys(self, node: str) -> tuple[str, ...]:
        """Every key a daemon may announce this name under, encoded first."""

        encoded = self.mailbox_liveliness(node)
        raw = f"{self.prefix}/liveliness/mailbox/{node}"
        if raw == encoded or node.startswith("~") or set(node) & set("/*$?#"):
            return (encoded,)
        return encoded, raw

    def mailbox_liveliness_all(self) -> str:
        return f"{self.prefix}/liveliness/mailbox/*"

    def daemon_liveliness(self, node: str, generation: str) -> str:
        """One daemon process's generation-bearing liveliness token.

        Actor and mailbox tokens name an identity only, so two daemons
        sharing one node identity declare byte-identical keys and no
        observer can tell one instance from two. The generation segment
        makes each process's token distinct, which is what lets a peer
        notice a duplicate instance of its own node identity.
        """

        return (
            f"{self.prefix}/liveliness/daemon/{self.encode_identity(node)}/"
            f"{self.encode_identity(generation)}"
        )

    def daemon_liveliness_for_node(self, node: str) -> str:
        """Wildcard matching every daemon generation of one node identity."""

        return f"{self.prefix}/liveliness/daemon/{self.encode_identity(node)}/*"

    def user_delivery(self, owner: str, message_id: str) -> str:
        return (
            f"{self.prefix}/user/{self.encode_identity(owner)}/"
            f"{self.encode_identity(message_id)}"
        )

    def user_delivery_any(self) -> str:
        return f"{self.prefix}/user/**"

    def user_receipt(self, sender: str, message_id: str) -> str:
        return (
            f"{self.prefix}/user-receipt/{self.encode_identity(sender)}/"
            f"{self.encode_identity(message_id)}"
        )

    def user_receipt_any(self) -> str:
        return f"{self.prefix}/user-receipt/**"

    def user_status(self, owner: str, sender: str, key: str) -> str:
        return (
            f"{self.prefix}/user-status/{self.encode_identity(owner)}/"
            f"{self.encode_identity(sender)}/{self.encode_identity(key)}"
        )

    def user_status_any(self) -> str:
        return f"{self.prefix}/user-status/**"

    def org_context(self, node: str) -> str:
        """Best-effort announcement of one node's accepted document."""

        return f"{self.prefix}/org/context/{self.encode_identity(node)}"

    def org_context_any(self) -> str:
        return f"{self.prefix}/org/context/*"

    def org_request(self, node: str) -> str:
        """Queryable for one node's accepted document (never its pending set)."""

        return f"{self.prefix}/org/request/{self.encode_identity(node)}"

    def org_request_any(self) -> str:
        return f"{self.prefix}/org/request/*"

    def agent_teleport(self, node: str, op: str, operation_id: str) -> str:
        """One teleport request key addressed to a target node."""

        if op not in AGENT_TELEPORT_OPS:
            raise ValueError(f"unknown teleport op: {op!r}")
        return (
            f"{self.prefix}/agent-teleport/{self.encode_identity(node)}/"
            f"{op}/{self.encode_identity(operation_id)}"
        )

    def agent_teleport_all(self, node: str) -> str:
        """Declaration side: one handler serves every op of the local node."""

        return f"{self.prefix}/agent-teleport/{self.encode_identity(node)}/**"

    def parse_agent_teleport(self, key: str) -> list[str] | None:
        """The node, op and operation segments of a teleport key, still encoded."""

        prefix = f"{self.prefix}/agent-teleport/"
        if not key.startswith(prefix):
            return None
        segments = key[len(prefix) :].split("/")
        return segments if len(segments) == 3 else None

    def orgfs_blob(self, digest: str) -> str:
        return (
            f"{self.prefix}/org/fs/blob/"
            f"{_orgfs_segment(digest, name='digest')}"
        )

    def orgfs_blob_any(self) -> str:
        """Declaration side: one blob query handler for every digest."""

        return f"{self.prefix}/org/fs/blob/*"

    def orgfs_announce(self, node: str) -> str:
        return (
            f"{self.prefix}/org/fs/announce/"
            f"{_orgfs_segment(node, name='node')}"
        )

    def orgfs_announce_all(self) -> str:
        return f"{self.prefix}/org/fs/announce/*"

    def parse_orgfs_announce(self, key: str) -> str | None:
        """The announcing node of a received key, unchecked; None for another key."""

        prefix = f"{self.prefix}/org/fs/announce/"
        return key[len(prefix) :] if key.startswith(prefix) else None

    def orgfs3_sync(self, space_id: str, node: str) -> str:
        """Protocol 3 pull queryable of one node's copy of one space."""

        return (
            f"{self.prefix}/org/fs3/sync/"
            f"{_orgfs_segment(space_id, name='space_id')}/"
            f"{_orgfs_segment(node, name='node')}"
        )

    def orgfs3_sync_any(self, node: str) -> str:
        """Declaration side: one pull handler for every space of one node."""

        return f"{self.prefix}/org/fs3/sync/*/{_orgfs_segment(node, name='node')}"

    def orgfs3_update(self, space_id: str) -> str:
        """Protocol 3 broadcast channel of one space's committed updates."""

        return (
            f"{self.prefix}/org/fs3/update/"
            f"{_orgfs_segment(space_id, name='space_id')}"
        )

    def message_status_root(self, sender: str) -> str:
        """Every terminal record a holder has for this sender."""

        return f"{self.prefix}/msg/status/{self.encode_identity(sender)}"

    def message_status(self, sender: str, message_id: str) -> str:
        """One sent message's terminal record."""

        return (
            f"{self.prefix}/msg/status/{self.encode_identity(sender)}/"
            f"{self.encode_identity(message_id)}"
        )

    def message_status_any(self) -> str:
        """Declaration side: one status queryable serves a whole node."""

        return f"{self.prefix}/msg/status/**"

    def parse_message_status(self, key: str) -> tuple[str, str | None]:
        """Split ``msg/status/<sender>[/<message_id>]`` into its identities."""

        prefix = f"{self.prefix}/msg/status/"
        if not key.startswith(prefix):
            raise ValueError(f"not a delivery-status key: {key}")
        segments = [segment for segment in key[len(prefix) :].split("/") if segment]
        if not segments or len(segments) > 2:
            raise ValueError(f"not a delivery-status key: {key}")
        sender = self.decode_identity(segments[0])
        message_id = self.decode_identity(segments[1]) if len(segments) == 2 else None
        return sender, message_id


__all__ = ["AGENT_TELEPORT_OPS", "KeySpace"]
