"""Build a fresh feed view from authorized conversation history on each request.

Only a matching per-request fingerprint can skip an empty conversation.
The messaging domain owns reactions, saves and conversation read positions.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mobe.core.app.application.messaging.inbox_surface.history import conversation_subject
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

if TYPE_CHECKING:
    from mobe.core.domain.messaging.interface import ConversationReactions, PersonalState, ViewerState

_DEFAULT_LIST_LIMIT = 20
_DEFAULT_PAGE_LIMIT = 50
_MAX_LIMIT = 100
_EXCERPT_MAX = 280
_GroupDetail = tuple[dict[str, Any], str | None, frozenset[str] | None]


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _identity_subset(params: dict[str, Any]) -> dict[str, Any]:
    return {
        k: params[k]
        for k in ("from", "actor", "sessionRef")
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
class _Reader:
    viewer: str
    identity: dict
    origin: str | None
    joined: set[str]
    orgs: dict[str, str]


@dataclass(frozen=True, slots=True)
class _ConversationView:
    """Ephemeral per-request conversation projection — never retained in FeedIndex."""

    conversation_id: str
    kind: str
    title: str | None
    org: str | None
    member_names: dict[str, str]
    member_kinds: dict[str, str]
    can_reply: bool
    entries: tuple[dict[str, Any], ...]
    published_recaps: dict[str, dict[str, Any]]
    remote_group: bool
    publication_version: str | None

    @property
    def incomplete(self) -> bool:
        return self.remote_group and self.publication_version is None


def _admissions(readable: list[tuple[_ConversationView, bool]]) -> str | None:
    groups = sorted((view.conversation_id, view.publication_version) for view, _ in readable if view.remote_group)
    if not groups:
        return None
    return hashlib.sha256(json.dumps(groups).encode()).hexdigest()


def _version_fingerprint(
    head: dict[str, Any] | None, doc_version: str | None, org: str | None,
) -> str:
    fields = ("lastMessageAtMs", "lastMessageId", "messages", "memberCount", "title")
    head_key = None if head is None else [head.get(k) for k in fields]
    payload = json.dumps(
        {"head": head_key, "docVersion": doc_version, "org": org},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _reply_chain(entries: tuple[dict[str, Any], ...], root_block_id: str) -> list[dict[str, Any]]:
    children: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if entry.get("kind") != "message" or entry.get("messageClass") == "system":
            continue
        reply_to = entry.get("replyTo")
        parent = reply_to.get("messageId") if isinstance(reply_to, dict) else None
        if isinstance(parent, str):
            children.setdefault(parent, []).append(entry)
    replies = []
    seen = {root_block_id}
    pending = [root_block_id]
    while pending:
        for reply in children.get(pending.pop(), ()):
            mid = str(reply["messageId"])
            if mid not in seen:
                replies.append(reply)
                seen.add(mid)
                pending.append(mid)
    return sorted(replies, key=lambda item: (int(item["createdAtMs"]), str(item["messageId"])))


def _limit(raw: Any, default: int) -> int:
    return default if raw is None else max(1, min(int(raw), _MAX_LIMIT))


class FeedService:
    """In-memory indexed feed queries and block interactions over conversation projections."""

    def __init__(
        self,
        app: Any,
        *,
        blocks_port: ConversationReactions,
        personal_port: PersonalState,
        index: FeedIndex | None = None,
    ) -> None:
        self._app = app
        self._blocks = blocks_port
        self._personal = personal_port
        self._index = index if index is not None else FeedIndex()

    @property
    def index(self) -> FeedIndex:
        return self._index

    def _authenticate(
        self, method: str, params: dict[str, Any], trusted_origin: str | None,
    ) -> _Reader:
        from mobe.core.domain.messaging.interface import conversation_orgs

        subject = conversation_subject(self._app, method, params, trusted_origin)
        identity = _identity_subset(params) or {"from": subject}
        orgs = conversation_orgs(getattr(self._app, "_conversation_placement", None))
        return _Reader(self._canonical_id(subject), identity, trusted_origin, *orgs)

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
            page = self._app.list_conversations(
                "conversations.list", req, _trusted_message_origin=trusted_origin,
            )
            if page.get("recordAvailable") is False:
                raise ipc_errors.DaemonUnavailableError("conversation list is incomplete")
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
        entries: dict[str, dict[str, Any]] = {}
        member_names: dict[str, str] = {}
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            req: dict[str, Any] = {**identity, "conversationId": conversation_id, "limit": 200}
            if cursor is not None:
                req["cursor"] = cursor
            page = self._app.read_conversation_history(
                "conversations.history", req, _trusted_message_origin=trusted_origin,
            )
            if page.get("recordAvailable") is False or page.get("pageCompleteness", "complete") != "complete":
                raise ipc_errors.DaemonUnavailableError("conversation history is incomplete")
            names = page.get("memberNames")
            if isinstance(names, dict):
                member_names.update({str(k): str(v) for k, v in names.items()})
            for row in page["entries"]:
                entries.setdefault(row["messageId"], row)
            nxt = page.get("nextCursor")
            if not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = str(nxt)
        return sorted(entries.values(), key=lambda row: (row["createdAtMs"], row["messageId"])), member_names

    def _read_group_detail(
        self, conversation_id: str, reader: _Reader,
    ) -> _GroupDetail:
        document_org = reader.orgs.get(conversation_id)
        hook = getattr(self._app, "_feed_get_group", None)
        if callable(hook):
            return hook(conversation_id, reader.identity, reader.origin), document_org, None
        from mobe.core.app.application.messaging.inbox_surface.groups import published_group

        return published_group(
            self._app, {**reader.identity, "conversationId": conversation_id},
            trusted_origin=reader.origin, document_org=document_org,
        )

    def _load_conversation(
        self,
        conversation_id: str,
        *,
        reader: _Reader,
        head: dict[str, Any] | None = None,
        group: _GroupDetail | None = None,
    ) -> tuple[_ConversationView, bool]:
        viewer, identity, trusted_origin = reader.viewer, reader.identity, reader.origin
        is_group = is_group_id_segment(conversation_id)
        title: str | None = None
        can_manage = False
        member_names: dict[str, str] = {}
        member_kinds: dict[str, str] = {}
        org = reader.orgs.get(conversation_id)
        eligible = None
        remote_group = False
        publication_version = None
        if is_group:
            detail, org, eligible = group or self._read_group_detail(conversation_id, reader)
            remote_group = detail.get("remoteSource") == "group"
            publication_version = detail.get("publicationVersion")
            title = str(detail.get("title") or "") or None
            can_manage = bool(detail.get("canManageMembers"))
            for member in detail.get("members") or ():
                mid = str(member["memberId"])
                member_names[mid] = str(member.get("displayName") or mid)
                member_kinds[mid] = str(member.get("kind") or "agent")
        if remote_group:
            doc_version = None
            entries = detail.get("entries", ())
        else:
            doc_version = self._blocks.doc_version(conversation_id)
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
        published_recaps = {
            _block_id_of(e): e for e in entries if _is_published_recap(e) and _block_id_of(e)
            and (eligible is None or _block_id_of(e) in eligible)
        }
        refs = tuple(
            IndexedBlockRef(conversation_id, bid, int(e.get("publishedAtMs") or e["createdAtMs"]), int(e["createdAtMs"]))
            for bid, e in published_recaps.items()
        )
        cache_version = doc_version if eligible is None else None
        self._index.put(IndexedConversation(conversation_id, org, _version_fingerprint(head, cache_version, org), refs))
        from mobe.core.app.application.messaging.inbox_surface import can_send_message

        peer = None
        if not is_group and entries:
            row = entries[-1]
            peer = row["to"] if self._canonical_id(row["from"]) == viewer else row["from"]
        can_reply = not remote_group and bool(published_recaps) and can_send_message(
            self._app, identity, trusted_origin, conversation_id, member_kinds, peer,
        )
        return _ConversationView(
            conversation_id, "group" if is_group else "direct", title, org, member_names, member_kinds,
            can_reply, tuple(entries), published_recaps, remote_group, publication_version,
        ), can_manage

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
        likes: dict[str, set[str]],
        personal: ViewerState,
    ) -> dict[str, Any]:
        cid, bid = indexed.conversation_id, _block_id_of(entry)
        author_id = self._canonical_id(_author_of(entry))
        publisher_id = self._canonical_id(str(entry.get("publishedBy") or author_id))
        created_at = int(entry["createdAtMs"])
        published_at = int(entry.get("publishedAtMs") or created_at)
        edited_at = entry.get("editedAtMs")
        likers = likes.get(bid, ())
        replies = _reply_chain(indexed.entries, bid)
        return {
            "conversationId": cid,
            "blockId": bid,
            "ref": format_feed_ref(cid, bid),
            "conversationKind": indexed.kind,
            "conversationTitle": indexed.title,
            "org": indexed.org,
            "canReply": indexed.can_reply,
            "author": self._party_for(indexed, author_id),
            "message": str(entry.get("message") or ""),
            "tags": list(entry.get("tags") or ()),
            "createdAtMs": created_at,
            "editedAtMs": int(edited_at) if isinstance(edited_at, int) else None,
            "publishedBy": self._party_for(indexed, publisher_id),
            "publishedAtMs": published_at,
            "canUnpublish": not indexed.remote_group and (can_manage or viewer in (author_id, publisher_id)),
            **({"remoteOnly": True, "remoteSource": "group"} if indexed.remote_group else {}),
            "likeCount": len(likers),
            "liked": viewer in likers,
            "saved": personal.saved(cid, bid),
            "replyCount": len(replies),
            "unread": personal.unread(cid, bid, created_at),
        }

    def _collect_readable(
        self,
        *,
        reader: _Reader,
        org: str | None = None,
        conversation_id: str | None = None,
    ) -> list[tuple[_ConversationView, bool]]:
        if org is not None and org not in reader.joined:
            raise _org_not_joined(org)
        if conversation_id is not None:
            view, can_manage = self._load_conversation(
                conversation_id, reader=reader,
            )
            if org is not None and view.org != org and not view.incomplete:
                return []
            return [(view, can_manage)]
        results: list[tuple[_ConversationView, bool]] = []
        seen_cids: set[str] = set()
        for head in self._list_readable_heads(reader.identity, reader.origin):
            cid = str(head["conversationId"])
            if cid in seen_cids:
                continue
            seen_cids.add(cid)
            conv_org = reader.orgs.get(cid)
            try:
                group = None
                if is_group_id_segment(cid):
                    group = self._read_group_detail(cid, reader)
                    conv_org = group[1]
                uncertain = group and group[0].get("remoteSource") == "group" and conv_org is None
                if org is not None and conv_org != org and not uncertain:
                    continue
                if group is None or group[2] is None:
                    doc_version = self._blocks.doc_version(cid)
                    cached = self._index.get(cid)
                    if (doc_version is not None and cached is not None and not cached.blocks
                            and cached.version_fingerprint == _version_fingerprint(head, doc_version, conv_org)):
                        continue
                view, can_manage = self._load_conversation(
                    cid, reader=reader, head=head, group=group,
                )
            except DaemonRequestError as error:
                if error.code in (ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER):
                    continue
                raise
            if org is None or view.org == org or view.incomplete:
                results.append((view, can_manage))
        return results

    def _require_published_block(
        self,
        conversation_id: str,
        block_id: str,
        *,
        reader: _Reader,
        org: str | None = None,
    ) -> tuple[_ConversationView, dict[str, Any], bool]:
        if org is not None and org not in reader.joined:
            raise _org_not_joined(org)
        indexed, can_manage = self._load_conversation(
            conversation_id, reader=reader,
        )
        if indexed.incomplete:
            raise ipc_errors.DaemonUnavailableError("group publication confirmation is pending")
        entry = None if (org is not None and indexed.org != org) else indexed.published_recaps.get(block_id)
        if entry is None:
            raise _block_not_found(conversation_id, block_id)
        return indexed, entry, can_manage

    def list_feed(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        result, _ = self.list_with_admissions(params, trusted_origin=trusted_origin, method=method)
        return result

    def list_with_admissions(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> tuple[dict[str, Any], str | None]:
        reader = self._authenticate(method, params, trusted_origin)
        viewer = reader.viewer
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
        readable = self._collect_readable(
            reader=reader, org=org, conversation_id=conversation_id,
        )
        scope["admissions"] = _admissions(readable)
        after: tuple[int, str, str] | None = None
        if params.get("cursor") is not None:
            decoded = decode_cursor(str(params["cursor"]), scope=scope)
            after = (-int(decoded["publishedAtMs"]), str(decoded["lastConversationId"]), str(decoded["lastBlockId"]))
        personal = self._personal.read(viewer)
        items: list[dict[str, Any]] = []
        for indexed, can_manage in readable:
            if not indexed.published_recaps:
                continue
            likes = {} if indexed.remote_group else self._blocks.likes(indexed.conversation_id)
            for entry in indexed.published_recaps.values():
                item = self._project_item(
                    indexed, entry, viewer=viewer, can_manage=can_manage,
                    likes=likes, personal=personal,
                )
                if tag is not None and tag not in item["tags"]:
                    continue
                if (list_mode == "liked" and not item["liked"]) or (list_mode == "saved" and not item["saved"]):
                    continue
                items.append(item)
        def sort_key(it):
            return -it["publishedAtMs"], it["conversationId"], it["blockId"]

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
        result = {"items": page, "total": total, "nextCursor": next_cursor}
        if any(view.incomplete for view, _ in readable):
            result["partial"] = True
        return result, scope["admissions"]

    def get_item(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        reader = self._authenticate(method, params, trusted_origin)
        viewer = reader.viewer
        cid, bid = str(params["conversationId"]), str(params["blockId"])
        indexed, entry, can_manage = self._require_published_block(
            cid, bid, reader=reader, org=params.get("org"),
        )
        return {
            "item": self._project_item(
                indexed, entry, viewer=viewer, can_manage=can_manage,
                likes={} if indexed.remote_group else self._blocks.likes(cid), personal=self._personal.read(viewer),
            )
        }

    def resolve_ref(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        reader = self._authenticate(method, params, trusted_origin)
        cid, bid = parse_feed_ref(str(params["ref"]))
        indexed, _entry, _can_manage = self._require_published_block(
            cid, bid, reader=reader,
        )
        return {"conversationId": cid, "blockId": bid, "org": indexed.org}

    def list_replies(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        reader = self._authenticate(method, params, trusted_origin)
        viewer = reader.viewer
        cid, bid = str(params["conversationId"]), str(params["blockId"])
        indexed, _entry, _can_manage = self._require_published_block(
            cid, bid, reader=reader,
        )
        limit = _limit(params.get("limit"), _DEFAULT_PAGE_LIMIT)
        scope = {"v": 1, "m": "feed.blocks.replies.list", "viewer": viewer, "cid": cid, "bid": bid}
        scope["admission"] = indexed.publication_version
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
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        cid, bid, liked = str(params["conversationId"]), str(params["blockId"]), bool(params["liked"])

        for attempt in range(2):
            reader = self._authenticate(method, params, trusted_origin)
            viewer = reader.viewer
            version = self._blocks.doc_version(cid)
            indexed, _, _ = self._require_published_block(cid, bid, reader=reader)
            if indexed.remote_group:
                raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "projected group posts are read-only")
            if version is None:
                raise _block_not_found(cid, bid)
            try:
                likers = self._blocks.set_like(cid, bid, viewer, liked, _now_ms(), expected_version=version)
                break
            except StorageError as error:
                if error.code != "stale-write" or attempt:
                    raise
        if likers is None:
            raise _block_not_found(cid, bid)
        return {"conversationId": cid, "blockId": bid, "liked": viewer in likers, "likeCount": len(likers)}

    def set_save(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        viewer = self._authenticate(method, params, trusted_origin).viewer
        cid, bid, saved = str(params["conversationId"]), str(params["blockId"]), bool(params["saved"])
        now = _now_ms()

        def authorize() -> None:
            reader = self._authenticate(method, params, trusted_origin)
            self._require_published_block(cid, bid, reader=reader)

        active = self._personal.set_saved(viewer, cid, bid, saved, now, authorize=authorize)
        return {"conversationId": cid, "blockId": bid, "saved": active}

    def mark_read(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        viewer = self._authenticate(method, params, trusted_origin).viewer

        def collect_eligible() -> list[tuple[str, str, int]]:
            reader = self._authenticate(method, params, trusted_origin)
            eligible: list[tuple[str, str, int]] = []
            visible: dict[str, dict[str, int]] = {}
            for cid, bid in dict.fromkeys((r["conversationId"], r["blockId"]) for r in params["items"]):
                if cid not in visible:
                    try:
                        view, _ = self._load_conversation(
                            cid, reader=reader,
                        )
                    except DaemonRequestError as error:
                        if error.code not in (ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER):
                            raise
                        visible[cid] = {}
                    else:
                        visible[cid] = {k: int(e["createdAtMs"]) for k, e in view.published_recaps.items()}
                        for event in self._collect_related_events([(view, False)], viewer=viewer):
                            visible[cid][event["messageId"]] = event["atMs"]
                if bid not in visible[cid]:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT, "invalid feed read reference",
                        {"field": "items", "reason": "expected a visible recap or related event"},
                    )
                eligible.append((cid, bid, visible[cid][bid]))
            return eligible

        cleared = self._personal.mark_read(viewer, collect_eligible)
        return {"cleared": [{"conversationId": cid, "blockId": bid} for cid, bid in cleared]}

    def _collect_related_events(
        self, readable: list[tuple[_ConversationView, bool]], *, viewer: str, personal: ViewerState | None = None,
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
                        "unread": personal is not None and personal.unread(cid, msg_id, at_ms),
                    })
        events.sort(key=lambda it: (-int(it["atMs"]), str(it["conversationId"]), str(it["messageId"])))
        return events

    def list_related(
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        reader = self._authenticate(method, params, trusted_origin)
        viewer = reader.viewer
        org = params.get("org")
        limit = _limit(params.get("limit"), _DEFAULT_PAGE_LIMIT)
        readable = self._collect_readable(reader=reader, org=org)
        scope = {"v": 1, "m": "feed.blocks.related.list", "viewer": viewer, "org": org,
                 "admissions": _admissions(readable)}
        after: tuple[int, str, str] | None = None
        if params.get("cursor") is not None:
            decoded = decode_cursor(str(params["cursor"]), scope=scope)
            after = (-int(decoded["atMs"]), str(decoded["conversationId"]), str(decoded["messageId"]))
        personal = self._personal.read(viewer)
        events = self._collect_related_events(readable, viewer=viewer, personal=personal)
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
        self, params: dict[str, Any], *, trusted_origin: str | None, method: str,
    ) -> dict[str, Any]:
        reader = self._authenticate(method, params, trusted_origin)
        viewer = reader.viewer
        personal = self._personal.read(viewer)
        readable = self._collect_readable(reader=reader, org=params.get("org"))
        events = self._collect_related_events(readable, viewer=viewer, personal=personal)
        related_unread = sum(1 for event in events if event["unread"])
        has_unread_posts = any(
            personal.unread(indexed.conversation_id, bid, int(entry["createdAtMs"]))
            for indexed, _ in readable
            for bid, entry in indexed.published_recaps.items()
        )
        return {"relatedUnread": related_unread, "hasUnreadPosts": has_unread_posts}


__all__ = ["FeedService"]
