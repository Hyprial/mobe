"""Conversation-backed daemon feed service: queries, replies, related, likes, saves, reads.

Decision notes (feed/recap slice 4c, #746 §4, 2026-12-13):

- Authenticates every call through ``conversation_subject`` and resolves
  conversation membership and entries via the internal Python conversation
  projections (``_ipc_conversations_list``, ``get_group``,
  ``_ipc_conversations_history``), never opening a second feed store.
- Keeps ONLY a lightweight ``FeedIndex`` of conversation identity, org scope,
  version fingerprint, and published block sort keys — never retaining bodies,
  excerpts, titles, tags, participant names, or replies — and builds every
  returned view row fresh from verified conversations per request.
- Shared likes write independent ``reaction:like:<blockId>:<principal>`` map
  keys into the source conversation's ``.blocks`` CRDT document (never creating
  a source file for an interaction); viewer saves and read marks stay in the
  viewer's owner-home personal state map.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any

from mobe.core.app.application.messaging.inbox_surface.history import conversation_subject
from mobe.core.app.composition.cells import CellSpaces
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, is_group_id_segment, parse_user_uri

from .index import (
    FeedIndex,
    IndexedBlockRef,
    IndexedConversation,
    decode_cursor,
    encode_cursor,
    format_feed_ref,
    parse_feed_ref,
)
from .storage import (
    BlockMap,
    ConversationBlocksPort,
    PersonalStatePort,
    apply_block_like,
    apply_read,
    apply_save,
    decode_block_likes,
    is_read,
    is_saved,
)

_DEFAULT_LIST_LIMIT = 20
_DEFAULT_PAGE_LIMIT = 50
_MAX_LIMIT = 100
_EXCERPT_MAX = 280


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _identity_subset(params: dict[str, Any]) -> dict[str, Any]:
    return {
        k: params[k]
        for k in ("from", "actor", "sessionRef", "onBehalfOf")
        if k in params and params[k] is not None
    }


def _excerpt(text: str) -> str:
    return text[:_EXCERPT_MAX]


def _party(principal: str, *, names: dict[str, str], kinds: dict[str, str]) -> dict[str, str]:
    kind = kinds.get(principal) or ("user" if parse_user_uri(principal) is not None else "agent")
    display = names.get(principal) or parse_user_uri(principal) or principal
    return {"id": principal, "kind": kind, "displayName": display}


def _block_id_of(entry: dict[str, Any]) -> str:
    return str(entry.get("blockId") or entry.get("messageId") or "")


def _author_of(entry: dict[str, Any]) -> str:
    return str(entry.get("author") or entry.get("from") or "")


def _is_published_recap(entry: dict[str, Any]) -> bool:
    return entry.get("kind") == "recap" and entry.get("published") is True


def _block_not_found(conversation_id: str, block_id: str) -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.BLOCK_NOT_FOUND,
        "this conversation has no published recap block with this id",
        {"conversationId": conversation_id, "blockId": block_id},
    )


def _org_not_joined(org: str) -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.ORG_SPACE_NOT_JOINED,
        "this device has not joined the organisation's space",
        {"org": org},
    )


@dataclass(frozen=True, slots=True)
class _ConversationView:
    """Ephemeral per-request conversation projection — never retained in FeedIndex."""

    conversation_id: str
    kind: str
    title: str | None
    org: str | None
    member_names: dict[str, str]
    member_kinds: dict[str, str]
    entries: tuple[dict[str, Any], ...]
    published_recaps: dict[str, dict[str, Any]]


def _version_fingerprint(
    head: dict[str, Any] | None, doc_version: str | None, org: str | None,
) -> str:
    head_key = None if head is None else {
        "lastMessageAtMs": head.get("lastMessageAtMs"),
        "lastMessageId": head.get("lastMessageId"),
        "messages": head.get("messages"),
        "memberCount": head.get("memberCount"),
        "title": head.get("title"),
    }
    payload = json.dumps(
        {"head": head_key, "docVersion": doc_version, "org": org},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _reply_chain(entries: tuple[dict[str, Any], ...], root_block_id: str) -> list[dict[str, Any]]:
    ordered = sorted(entries, key=lambda item: (int(item["createdAtMs"]), str(item["messageId"])))
    chain_ids: set[str] = {root_block_id}
    replies: list[dict[str, Any]] = []
    for entry in ordered:
        if entry.get("kind") != "message" or entry.get("messageClass") == "system":
            continue
        reply_to = entry.get("replyTo")
        parent_id = reply_to.get("messageId") if isinstance(reply_to, dict) else None
        if isinstance(parent_id, str) and parent_id in chain_ids:
            chain_ids.add(str(entry["messageId"]))
            replies.append(entry)
    return replies


def _limit(raw: Any, default: int) -> int:
    return default if raw is None else max(1, min(int(raw), _MAX_LIMIT))


class FeedService:
    """In-memory indexed feed queries and block interactions over conversation projections."""

    def __init__(
        self,
        app: Any,
        *,
        blocks_port: ConversationBlocksPort,
        personal_port: PersonalStatePort,
        index: FeedIndex | None = None,
    ) -> None:
        self._app = app
        self._blocks = blocks_port
        self._personal = personal_port
        self._index = index if index is not None else FeedIndex()

    @property
    def index(self) -> FeedIndex:
        return self._index

    def invalidate_conversation(self, conversation_id: str) -> None:
        self._index.invalidate(conversation_id)

    def _authenticate(
        self, method: str, params: dict[str, Any], trusted_origin: str | None,
    ) -> tuple[str, dict[str, Any]]:
        subject = conversation_subject(self._app, method, params, trusted_origin)
        viewer = self._canonical_id(subject)
        identity = _identity_subset(params) or {"from": subject}
        return viewer, identity

    def _require_org_joined(self, org: str) -> None:
        hook = getattr(self._app, "_feed_org_joined", None)
        if callable(hook):
            if not hook(org):
                raise _org_not_joined(org)
            return
        placement = getattr(self._app, "_conversation_placement", None)
        if placement is None:
            raise _org_not_joined(org)
        try:
            orgs = CellSpaces(placement.read_fs()).org_spaces()
        except Exception as error:  # noqa: BLE001
            raise ipc_errors.DaemonUnavailableError("organisation spaces cannot be read now") from error
        if org not in orgs:
            raise _org_not_joined(org)

    def _conversation_org(self, conversation_id: str) -> str | None:
        hook = getattr(self._app, "_feed_conversation_org", None)
        if callable(hook):
            value = hook(conversation_id)
            return None if value is None else str(value)
        placement = getattr(self._app, "_conversation_placement", None)
        if placement is None:
            return None
        from mobe.core.domain.messaging.interface import block_path

        try:
            fs = placement.read_fs()
            org_spaces = CellSpaces(fs).org_spaces()
            path = block_path(conversation_id)
        except Exception:  # noqa: BLE001
            return None
        for org, ref in org_spaces.items():
            try:
                fs.stat(ref.space_id, path)
                return org
            except StorageError:
                continue
        return None

    def _list_readable_heads(
        self, identity: dict[str, Any], trusted_origin: str | None,
    ) -> list[dict[str, Any]]:
        heads: list[dict[str, Any]] = []
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            req: dict[str, Any] = {**identity, "kinds": ["direct", "group"], "limit": 200}
            if cursor is not None:
                req["cursor"] = cursor
            page = self._app._ipc_conversations_list(
                "conversations.list", req, _trusted_message_origin=trusted_origin,
            )
            heads.extend(page.get("conversations") or ())
            nxt = page.get("nextCursor")
            if not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = str(nxt)
        return heads

    def _read_all_history_entries(
        self, conversation_id: str, identity: dict[str, Any], trusted_origin: str | None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        pages: list[list[dict[str, Any]]] = []
        member_names: dict[str, str] = {}
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            req: dict[str, Any] = {**identity, "conversationId": conversation_id, "limit": 200}
            if cursor is not None:
                req["cursor"] = cursor
            page = self._app._ipc_conversations_history(
                "conversations.history", req, _trusted_message_origin=trusted_origin,
            )
            names = page.get("memberNames")
            if isinstance(names, dict):
                member_names.update({str(k): str(v) for k, v in names.items()})
            pages.append(list(page.get("entries") or ()))
            nxt = page.get("nextCursor")
            if not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = str(nxt)
        combined: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for batch in pages:
            for entry in batch:
                mid = str(entry.get("messageId") or "")
                if mid and mid not in seen_ids:
                    seen_ids.add(mid)
                    combined.append(entry)
        combined.sort(key=lambda item: (int(item["createdAtMs"]), str(item["messageId"])))
        return combined, member_names

    def _read_group_detail(
        self, conversation_id: str, identity: dict[str, Any], trusted_origin: str | None,
    ) -> dict[str, Any]:
        hook = getattr(self._app, "_feed_get_group", None)
        if callable(hook):
            return hook(conversation_id, identity, trusted_origin)
        from mobe.core.app.application.messaging.inbox_surface.groups import get_group

        return get_group(
            self._app, {**identity, "conversationId": conversation_id}, trusted_origin=trusted_origin,
        )

    def _load_conversation(
        self,
        conversation_id: str,
        *,
        viewer: str,
        identity: dict[str, Any],
        trusted_origin: str | None,
        head: dict[str, Any] | None = None,
    ) -> tuple[_ConversationView, bool]:
        is_group = is_group_id_segment(conversation_id)
        title: str | None = None
        can_manage = False
        member_names: dict[str, str] = {}
        member_kinds: dict[str, str] = {}
        if is_group:
            detail = self._read_group_detail(conversation_id, identity, trusted_origin)
            title = str(detail.get("title") or "") or None
            can_manage = bool(detail.get("canManageMembers"))
            for member in detail.get("members") or ():
                mid = str(member["memberId"])
                member_names[mid] = str(member.get("displayName") or mid)
                member_kinds[mid] = str(member.get("kind") or "agent")
        entries, history_names = self._read_all_history_entries(
            conversation_id, identity, trusted_origin,
        )
        for mid, name in history_names.items():
            member_names.setdefault(mid, name)
        if not is_group and head is None and not entries:
            raise DaemonRequestError(
                ipc_errors.CONVERSATION_NOT_FOUND,
                "no readable conversation has this id",
                {"conversationId": conversation_id},
            )
        if not is_group:
            owner_id = canonical_user_uri(str(self._app.owner))
            member_names.setdefault(owner_id, str(self._app.owner))
            member_kinds.setdefault(owner_id, "user")
            can_manage = viewer == owner_id
        org = self._conversation_org(conversation_id)
        doc_version = self._blocks.doc_version(conversation_id)
        published_recaps = {
            _block_id_of(e): e for e in entries if _is_published_recap(e) and _block_id_of(e)
        }
        block_refs = tuple(
            IndexedBlockRef(
                conversation_id=conversation_id,
                block_id=bid,
                published_at_ms=int(entry.get("publishedAtMs") or entry["createdAtMs"]),
                created_at_ms=int(entry["createdAtMs"]),
            )
            for bid, entry in published_recaps.items()
        )
        self._index.put(IndexedConversation(
            conversation_id=conversation_id,
            org=org,
            version_fingerprint=_version_fingerprint(head, doc_version, org),
            blocks=block_refs,
        ))
        view = _ConversationView(
            conversation_id=conversation_id,
            kind="group" if is_group else "direct",
            title=title,
            org=org,
            member_names=member_names,
            member_kinds=member_kinds,
            entries=tuple(entries),
            published_recaps=published_recaps,
        )
        return view, can_manage

    def _canonical_id(self, principal: str) -> str:
        from mobe.core.app.application.messaging.inbox_surface.blocks import principal_for_address

        return principal_for_address(self._app, principal) or principal

    def _party_for(self, indexed: _ConversationView, principal: str) -> dict[str, str]:
        canonical = self._canonical_id(principal)
        names = indexed.member_names
        if canonical not in names and getattr(self._app, "agents", None) is not None:
            for agent in self._app.agents.list():
                if getattr(agent, "agent_id", None) == canonical:
                    names = {**names, canonical: str(getattr(agent, "name", canonical))}
                    break
        return _party(canonical, names=names, kinds=indexed.member_kinds)

    def _project_item(
        self,
        indexed: _ConversationView,
        entry: dict[str, Any],
        *,
        viewer: str,
        can_manage: bool,
        block_map: BlockMap,
        personal_map: BlockMap,
    ) -> dict[str, Any]:
        cid, bid = indexed.conversation_id, _block_id_of(entry)
        author_id = self._canonical_id(_author_of(entry))
        publisher_id = self._canonical_id(str(entry.get("publishedBy") or author_id))
        created_at = int(entry["createdAtMs"])
        published_at = int(entry.get("publishedAtMs") or created_at)
        edited_at = entry.get("editedAtMs")
        likers = decode_block_likes(block_map, bid)
        replies = _reply_chain(indexed.entries, bid)
        return {
            "conversationId": cid,
            "blockId": bid,
            "ref": format_feed_ref(cid, bid),
            "conversationKind": indexed.kind,
            "conversationTitle": indexed.title,
            "org": indexed.org,
            "canReply": True,
            "author": self._party_for(indexed, author_id),
            "message": str(entry.get("message") or ""),
            "tags": list(entry.get("tags") or ()),
            "createdAtMs": created_at,
            "editedAtMs": int(edited_at) if isinstance(edited_at, int) else None,
            "publishedBy": self._party_for(indexed, publisher_id),
            "publishedAtMs": published_at,
            "canUnpublish": bool(can_manage or viewer in (author_id, publisher_id)),
            "likeCount": len(likers),
            "liked": viewer in likers,
            "saved": is_saved(personal_map, viewer, cid, bid),
            "replyCount": len(replies),
            "unread": not is_read(personal_map, viewer, cid, bid, created_at_ms=created_at),
        }

    def _collect_readable(
        self,
        *,
        viewer: str,
        identity: dict[str, Any],
        trusted_origin: str | None,
        org: str | None = None,
        conversation_id: str | None = None,
    ) -> list[tuple[_ConversationView, bool]]:
        if org is not None:
            self._require_org_joined(org)
        if conversation_id is not None:
            view, can_manage = self._load_conversation(
                conversation_id, viewer=viewer, identity=identity, trusted_origin=trusted_origin,
            )
            return [] if org is not None and view.org != org else [(view, can_manage)]
        results: list[tuple[_ConversationView, bool]] = []
        seen_cids: set[str] = set()
        for head in self._list_readable_heads(identity, trusted_origin):
            cid = str(head["conversationId"])
            if cid in seen_cids:
                continue
            seen_cids.add(cid)
            conv_org = self._conversation_org(cid)
            if org is not None and conv_org != org:
                continue
            doc_version = self._blocks.doc_version(cid)
            if doc_version is not None:
                cached = self._index.get(cid)
                if (
                    cached is not None
                    and not cached.blocks
                    and cached.version_fingerprint == _version_fingerprint(head, doc_version, conv_org)
                ):
                    continue
            try:
                view, can_manage = self._load_conversation(
                    cid, viewer=viewer, identity=identity, trusted_origin=trusted_origin, head=head,
                )
            except DaemonRequestError as error:
                if error.code in (ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER):
                    self._index.invalidate(cid)
                    continue
                raise
            if org is None or view.org == org:
                results.append((view, can_manage))
        return results

    def _require_published_block(
        self,
        conversation_id: str,
        block_id: str,
        *,
        viewer: str,
        identity: dict[str, Any],
        trusted_origin: str | None,
        org: str | None = None,
    ) -> tuple[_ConversationView, dict[str, Any], bool]:
        if org is not None:
            self._require_org_joined(org)
        indexed, can_manage = self._load_conversation(
            conversation_id, viewer=viewer, identity=identity, trusted_origin=trusted_origin,
        )
        entry = None if (org is not None and indexed.org != org) else indexed.published_recaps.get(block_id)
        if entry is None:
            raise _block_not_found(conversation_id, block_id)
        return indexed, entry, can_manage

    def list_feed(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.list",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        org = params.get("org")
        list_mode = str(params.get("list") or "all")
        tag = params.get("tag")
        conversation_id = params.get("conversationId")
        if tag is not None and conversation_id is not None:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "tag and conversationId are exclusive",
                {"field": "conversationId", "reason": "exclusive with tag"},
            )
        limit = _limit(params.get("limit"), _DEFAULT_LIST_LIMIT)
        scope = {
            "v": 1, "m": "feed.blocks.list", "viewer": viewer,
            "org": org, "list": list_mode, "tag": tag, "filterConversationId": conversation_id,
        }
        after: tuple[int, str, str] | None = None
        if params.get("cursor") is not None:
            decoded = decode_cursor(str(params["cursor"]), scope=scope)
            after = (-int(decoded["publishedAtMs"]), str(decoded["lastConversationId"]), str(decoded["lastBlockId"]))
        personal_map = self._personal.read_map(viewer)
        readable = self._collect_readable(
            viewer=viewer, identity=identity, trusted_origin=trusted_origin, org=org, conversation_id=conversation_id,
        )
        items: list[dict[str, Any]] = []
        for indexed, can_manage in readable:
            if not indexed.published_recaps:
                continue
            block_map = self._blocks.read_map(indexed.conversation_id)
            for entry in indexed.published_recaps.values():
                item = self._project_item(
                    indexed, entry, viewer=viewer, can_manage=can_manage,
                    block_map=block_map, personal_map=personal_map,
                )
                if tag is not None and tag not in item["tags"]:
                    continue
                if (list_mode == "liked" and not item["liked"]) or (list_mode == "saved" and not item["saved"]):
                    continue
                items.append(item)
        sort_key = lambda it: (-int(it["publishedAtMs"]), str(it["conversationId"]), str(it["blockId"]))  # noqa: E731
        items.sort(key=sort_key)
        total = len(items)
        if after is not None:
            items = [it for it in items if sort_key(it) > after]
        page = items[:limit]
        next_cursor = None
        if len(items) > limit and page:
            last = page[-1]
            next_cursor = encode_cursor({
                **scope,
                "publishedAtMs": int(last["publishedAtMs"]),
                "lastConversationId": str(last["conversationId"]),
                "lastBlockId": str(last["blockId"]),
            })
        return {"items": page, "total": total, "nextCursor": next_cursor}

    def get_item(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.get",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        cid, bid = str(params["conversationId"]), str(params["blockId"])
        indexed, entry, can_manage = self._require_published_block(
            cid, bid, viewer=viewer, identity=identity, trusted_origin=trusted_origin, org=params.get("org"),
        )
        return {
            "item": self._project_item(
                indexed, entry, viewer=viewer, can_manage=can_manage,
                block_map=self._blocks.read_map(cid), personal_map=self._personal.read_map(viewer),
            )
        }

    def resolve_ref(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.ref.resolve",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        cid, bid = parse_feed_ref(str(params["ref"]))
        indexed, _entry, _can_manage = self._require_published_block(
            cid, bid, viewer=viewer, identity=identity, trusted_origin=trusted_origin,
        )
        return {"conversationId": cid, "blockId": bid, "org": indexed.org}

    def list_replies(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.replies.list",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        cid, bid = str(params["conversationId"]), str(params["blockId"])
        indexed, _entry, _can_manage = self._require_published_block(
            cid, bid, viewer=viewer, identity=identity, trusted_origin=trusted_origin,
        )
        limit = _limit(params.get("limit"), _DEFAULT_PAGE_LIMIT)
        scope = {"v": 1, "m": "feed.blocks.replies.list", "viewer": viewer, "cid": cid, "bid": bid}
        after: tuple[int, str] | None = None
        if params.get("cursor") is not None:
            decoded = decode_cursor(str(params["cursor"]), scope=scope)
            after = (int(decoded["createdAtMs"]), str(decoded["messageId"]))
        chain = _reply_chain(indexed.entries, bid)
        if after is not None:
            chain = [e for e in chain if (int(e["createdAtMs"]), str(e["messageId"])) > after]
        page = chain[:limit]
        projected = []
        for entry in page:
            raw_reply = entry.get("replyTo")
            reply_to = None
            if isinstance(raw_reply, dict):
                target = self._party_for(indexed, str(raw_reply.get("from") or ""))
                reply_to = {
                    "messageId": str(raw_reply["messageId"]),
                    "authorName": target["displayName"],
                    "excerpt": _excerpt(str(raw_reply.get("excerpt") or "")),
                }
            projected.append({
                "messageId": str(entry["messageId"]),
                "from": self._party_for(indexed, _author_of(entry)),
                "message": str(entry.get("message") or ""),
                "createdAtMs": int(entry["createdAtMs"]),
                "replyTo": reply_to,
            })
        next_cursor = None
        if len(chain) > limit and page:
            last = page[-1]
            next_cursor = encode_cursor({**scope, "createdAtMs": int(last["createdAtMs"]), "messageId": str(last["messageId"])})
        return {"replies": projected, "nextCursor": next_cursor}

    def set_like(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.like.set",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        cid, bid, liked = str(params["conversationId"]), str(params["blockId"]), bool(params["liked"])
        self._require_published_block(cid, bid, viewer=viewer, identity=identity, trusted_origin=trusted_origin)
        now = _now_ms()
        try:
            stored = self._blocks.update_existing_map(
                cid,
                lambda values: apply_block_like(
                    values, conversation_id=cid, block_id=bid, principal=viewer, liked=liked, now_ms=now,
                ),
            )
        except DaemonRequestError as error:
            if error.code == ipc_errors.BLOCK_NOT_FOUND:
                raise _block_not_found(cid, bid) from None
            raise
        likers = decode_block_likes(stored, bid)
        return {"conversationId": cid, "blockId": bid, "liked": viewer in likers, "likeCount": len(likers)}

    def set_save(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.save.set",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        cid, bid, saved = str(params["conversationId"]), str(params["blockId"]), bool(params["saved"])
        now = _now_ms()

        def authorize() -> None:
            self._authenticate(method, params, trusted_origin)
            self._require_published_block(cid, bid, viewer=viewer, identity=identity, trusted_origin=trusted_origin)

        stored = self._personal.update_map(
            viewer,
            lambda values: apply_save(
                values, viewer=viewer, conversation_id=cid, block_id=bid, saved=saved, now_ms=now,
            ),
            authorize=authorize,
        )
        return {"conversationId": cid, "blockId": bid, "saved": is_saved(stored, viewer, cid, bid)}

    def mark_read(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.read",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        eligible: list[tuple[str, str, int | None]] = []

        def collect_eligible() -> None:
            self._authenticate(method, params, trusted_origin)
            eligible.clear()
            by_conv: dict[str, _ConversationView] = {}
            seen_pairs: set[tuple[str, str]] = set()
            for ref in params["items"]:
                cid, bid = str(ref["conversationId"]), str(ref["blockId"])
                if (cid, bid) in seen_pairs:
                    continue
                seen_pairs.add((cid, bid))
                indexed = by_conv.get(cid)
                if indexed is None:
                    try:
                        indexed, _ = self._load_conversation(
                            cid, viewer=viewer, identity=identity, trusted_origin=trusted_origin,
                        )
                    except DaemonRequestError as error:
                        if error.code in (ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER):
                            continue
                        raise
                    by_conv[cid] = indexed
                entry = next((e for e in indexed.entries if _block_id_of(e) == bid), None)
                if entry is not None:
                    eligible.append((cid, bid, int(entry["createdAtMs"])))

        cleared: list[dict[str, str]] = []
        now = _now_ms()

        def mutate(values: BlockMap) -> None:
            cleared.clear()
            for cid, bid, created_at in eligible:
                if apply_read(values, viewer=viewer, conversation_id=cid, block_id=bid, now_ms=now, created_at_ms=created_at):
                    cleared.append({"conversationId": cid, "blockId": bid})

        self._personal.update_map(viewer, mutate, authorize=collect_eligible)
        return {"cleared": cleared}

    def _collect_related_events(
        self, readable: list[tuple[_ConversationView, bool]], *, viewer: str, personal_map: BlockMap,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for indexed, _can_manage in readable:
            cid = indexed.conversation_id
            by_id = {str(e["messageId"]): e for e in indexed.entries}
            for bid, recap in indexed.published_recaps.items():
                recap_excerpt = _excerpt(str(recap.get("message") or ""))
                for reply in _reply_chain(indexed.entries, bid):
                    msg_id, author_id = str(reply["messageId"]), self._canonical_id(_author_of(reply))
                    if author_id == viewer or (cid, msg_id) in seen:
                        continue
                    reply_to = reply.get("replyTo")
                    parent_author = ""
                    if isinstance(reply_to, dict):
                        parent = by_id.get(str(reply_to.get("messageId") or ""))
                        parent_raw = _author_of(parent) if parent is not None else str(reply_to.get("from") or "")
                        parent_author = self._canonical_id(parent_raw)
                    mentions = {self._canonical_id(str(m)) for m in (reply.get("mentions") or ())}
                    kind = "reply" if parent_author == viewer else ("mention" if viewer in mentions else None)
                    if kind is None:
                        continue
                    seen.add((cid, msg_id))
                    at_ms = int(reply["createdAtMs"])
                    events.append({
                        "eventId": f"{cid}:{msg_id}",
                        "kind": kind,
                        "from": self._party_for(indexed, author_id),
                        "conversationId": cid,
                        "blockId": bid,
                        "blockExcerpt": recap_excerpt,
                        "messageId": msg_id,
                        "excerpt": _excerpt(str(reply.get("message") or "")),
                        "atMs": at_ms,
                        "unread": not is_read(personal_map, viewer, cid, msg_id, created_at_ms=at_ms),
                    })
        events.sort(key=lambda it: (-int(it["atMs"]), str(it["conversationId"]), str(it["messageId"])))
        return events

    def list_related(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.related.list",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        org = params.get("org")
        limit = _limit(params.get("limit"), _DEFAULT_PAGE_LIMIT)
        scope = {"v": 1, "m": "feed.blocks.related.list", "viewer": viewer, "org": org}
        after: tuple[int, str, str] | None = None
        if params.get("cursor") is not None:
            decoded = decode_cursor(str(params["cursor"]), scope=scope)
            after = (-int(decoded["atMs"]), str(decoded["conversationId"]), str(decoded["messageId"]))
        personal_map = self._personal.read_map(viewer)
        readable = self._collect_readable(viewer=viewer, identity=identity, trusted_origin=trusted_origin, org=org)
        events = self._collect_related_events(readable, viewer=viewer, personal_map=personal_map)
        if after is not None:
            events = [e for e in events if (-int(e["atMs"]), str(e["conversationId"]), str(e["messageId"])) > after]
        page = events[:limit]
        next_cursor = None
        if len(events) > limit and page:
            last = page[-1]
            next_cursor = encode_cursor({
                **scope, "atMs": int(last["atMs"]),
                "conversationId": str(last["conversationId"]), "messageId": str(last["messageId"]),
            })
        return {"items": page, "nextCursor": next_cursor}

    def status(
        self, params: dict[str, Any], *, trusted_origin: str | None = None, method: str = "feed.blocks.status",
    ) -> dict[str, Any]:
        viewer, identity = self._authenticate(method, params, trusted_origin)
        personal_map = self._personal.read_map(viewer)
        readable = self._collect_readable(viewer=viewer, identity=identity, trusted_origin=trusted_origin, org=params.get("org"))
        events = self._collect_related_events(readable, viewer=viewer, personal_map=personal_map)
        related_unread = sum(1 for event in events if event["unread"])
        has_unread_posts = any(
            not is_read(personal_map, viewer, indexed.conversation_id, bid, created_at_ms=int(entry["createdAtMs"]))
            for indexed, _ in readable
            for bid, entry in indexed.published_recaps.items()
        )
        return {"relatedUnread": related_unread, "hasUnreadPosts": has_unread_posts}


__all__ = ["FeedService"]
