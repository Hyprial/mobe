"""Conversation block reaction map and viewer-owned personal state ports (slice 4c).

Decision notes (feed/recap slice 4c, #746 §4, 2026-12-13):

- Shared likes live in the source conversation's CRDT block map
  (``conversations/<conversationId>.blocks``) as independent map keys
  ``reaction:like:<blockId>:<principal>`` via the real messaging domain face
  (``mobe.core.domain.messaging.interface``: ``block_path``, ``read_blocks``,
  ``update_blocks``).  A reaction write checks that the source conversation
  document and target block already exist and NEVER creates a conversation file
  for an interaction.
- Storage errors catch ``mobe.core.runtime.ports.StorageError`` directly.
- Edit and publish overlays are projected by the authorized conversation
  history/get APIs (``mobe.core.domain.messaging.interface`` ``BlockOverlays``);
  this module holds no duplicate overlay parser.
- Viewer-private save and read marks live in the viewer's own owner-home space
  under ``personal/block-state.blocks`` using the same sorted-JSON
  ``blocks=True`` CRDT map primitive (reconciling per-message ``read:`` keys
  and conversation ``read_through:`` watermarks).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any, Protocol

from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, ipc_errors

PERSONAL_ROOT = "personal"
PERSONAL_STATE_PATH = f"{PERSONAL_ROOT}/block-state.blocks"
REACTION_LIKE_PREFIX = "reaction:like:"
SAVE_PREFIX = "save:"
READ_PREFIX = "read:"
READ_THROUGH_PREFIX = "read_through:"

_LOCK = threading.RLock()
type BlockMap = dict[str, str]


def _encode_map(values: BlockMap) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _decode_map(content: str) -> BlockMap:
    try:
        parsed = json.loads(content)
    except ValueError as error:
        raise ipc_errors.DaemonUnavailableError("invalid block map document") from error
    if not isinstance(parsed, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()
    ):
        raise ipc_errors.DaemonUnavailableError("invalid block map document")
    return parsed


def _parse_json_obj(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def reaction_like_key(block_id: str, principal: str) -> str:
    return f"{REACTION_LIKE_PREFIX}{block_id}:{principal}"


def decode_block_likes(block_map: BlockMap, block_id: str) -> set[str]:
    prefix = f"{REACTION_LIKE_PREFIX}{block_id}:"
    likers: set[str] = set()
    for key, raw in block_map.items():
        if not key.startswith(prefix):
            continue
        payload = _parse_json_obj(raw)
        if payload is None or payload.get("kind") != "like" or payload.get("blockId") != block_id:
            continue
        principal = payload.get("principal")
        if payload.get("active") is True and isinstance(principal, str) and principal:
            likers.add(principal)
    return likers


def apply_block_like(
    block_map: BlockMap,
    *,
    conversation_id: str,
    block_id: str,
    principal: str,
    liked: bool,
    now_ms: int,
) -> None:
    if not principal:
        raise DaemonRequestError(
            ipc_errors.SENDER_NOT_AUTHENTICATED, "authenticated principal required",
        )
    if block_id not in block_map:
        raise DaemonRequestError(
            ipc_errors.BLOCK_NOT_FOUND,
            "this conversation has no block with this id",
            {"conversationId": conversation_id, "blockId": block_id},
        )
    key = reaction_like_key(block_id, principal)
    parsed = _parse_json_obj(block_map.get(key))
    if parsed is not None and parsed.get("active") is liked:
        return
    block_map[key] = _encode_map({
        "kind": "like",
        "blockId": block_id,
        "principal": principal,
        "active": liked,
        "updatedAtMs": now_ms,
    })


def save_key(viewer: str, conversation_id: str, block_id: str) -> str:
    return f"{SAVE_PREFIX}{viewer}:{conversation_id}:{block_id}"


def read_key(viewer: str, conversation_id: str, block_id: str) -> str:
    return f"{READ_PREFIX}{viewer}:{conversation_id}:{block_id}"


def read_through_key(viewer: str, conversation_id: str) -> str:
    return f"{READ_THROUGH_PREFIX}{viewer}:{conversation_id}"


def is_saved(state_map: BlockMap, viewer: str, conversation_id: str, block_id: str) -> bool:
    payload = _parse_json_obj(state_map.get(save_key(viewer, conversation_id, block_id)))
    return payload is not None and payload.get("active") is True


def apply_save(
    state_map: BlockMap,
    *,
    viewer: str,
    conversation_id: str,
    block_id: str,
    saved: bool,
    now_ms: int,
) -> None:
    key = save_key(viewer, conversation_id, block_id)
    existing = _parse_json_obj(state_map.get(key))
    if existing is not None:
        existing_at = existing.get("updatedAtMs")
        if isinstance(existing_at, int) and existing_at > now_ms:
            return
        if existing.get("active") is saved:
            return
    state_map[key] = _encode_map({"active": saved, "updatedAtMs": now_ms})


def is_read(
    state_map: BlockMap,
    viewer: str,
    conversation_id: str,
    block_id: str,
    *,
    created_at_ms: int | None = None,
) -> bool:
    if read_key(viewer, conversation_id, block_id) in state_map:
        return True
    if created_at_ms is not None:
        payload = _parse_json_obj(state_map.get(read_through_key(viewer, conversation_id)))
        through_at = None if payload is None else payload.get("throughAtMs")
        if isinstance(through_at, int) and through_at >= created_at_ms:
            return True
    return False


def apply_read(
    state_map: BlockMap,
    *,
    viewer: str,
    conversation_id: str,
    block_id: str,
    now_ms: int,
    created_at_ms: int | None = None,
) -> bool:
    if is_read(state_map, viewer, conversation_id, block_id, created_at_ms=created_at_ms):
        return False
    state_map[read_key(viewer, conversation_id, block_id)] = _encode_map({"readAtMs": now_ms})
    return True


class ConversationBlocksPort(Protocol):
    def doc_version(self, conversation_id: str) -> str | None: ...

    def read_map(self, conversation_id: str) -> BlockMap: ...

    def update_existing_map(
        self, conversation_id: str, change: Callable[[BlockMap], None],
    ) -> BlockMap: ...


class PersonalStatePort(Protocol):
    def read_map(self, viewer: str) -> BlockMap: ...

    def update_map(
        self,
        viewer: str,
        change: Callable[[BlockMap], None],
        *,
        authorize: Callable[[], None] | None = None,
    ) -> BlockMap: ...


def _resolve_orgfs(
    fs_fn: Callable[[], Any], space_fn: Callable[[str], str | None], key: str, label: str,
) -> tuple[Any, str]:
    try:
        fs, space = fs_fn(), space_fn(key)
    except Exception as error:  # noqa: BLE001
        raise ipc_errors.DaemonUnavailableError(f"{label} storage is unavailable") from error
    if fs is None or not space:
        raise ipc_errors.DaemonUnavailableError(f"{label} storage is unavailable")
    return fs, space


class OrgFsBlockMapPort:
    """Reads and updates conversation ``.blocks`` maps via messaging.interface without creating files."""

    def __init__(
        self, *, fs_fn: Callable[[], Any], space_fn: Callable[[str], str | None],
    ) -> None:
        self._fs_fn = fs_fn
        self._space_fn = space_fn

    def doc_version(self, conversation_id: str) -> str | None:
        from mobe.core.domain.messaging.interface import block_path

        try:
            fs, space = _resolve_orgfs(self._fs_fn, self._space_fn, conversation_id, "conversation block")
            return str(fs.stat(space, block_path(conversation_id)).version)
        except (DaemonRequestError, StorageError, ValueError):
            return None

    def read_map(self, conversation_id: str) -> BlockMap:
        from mobe.core.domain.messaging.interface import read_blocks

        try:
            fs, space = _resolve_orgfs(self._fs_fn, self._space_fn, conversation_id, "conversation block")
            return dict(read_blocks(fs, space, conversation_id))
        except (DaemonRequestError, StorageError, ValueError):
            return {}

    def update_existing_map(
        self, conversation_id: str, change: Callable[[BlockMap], None],
    ) -> BlockMap:
        from mobe.core.domain.messaging.interface import block_path, update_blocks

        fs, space = _resolve_orgfs(self._fs_fn, self._space_fn, conversation_id, "conversation block")
        path = block_path(conversation_id)
        with _LOCK:
            try:
                fs.read_text_snapshot(space, path)
            except StorageError as error:
                if error.code == "unknown-doc":
                    raise DaemonRequestError(
                        ipc_errors.BLOCK_NOT_FOUND,
                        "conversation block document does not exist",
                        {"conversationId": conversation_id, "blockId": ""},
                    ) from None
                raise ipc_errors.DaemonUnavailableError("conversation block document cannot be read") from error
            try:
                return dict(update_blocks(fs, space, conversation_id, change))
            except StorageError as error:
                raise ipc_errors.DaemonUnavailableError("conversation block document cannot be updated") from error


class OrgFsPersonalStatePort:
    """Viewer-owned personal block-state CRDT map in the viewer's owner-home space."""

    def __init__(
        self,
        *,
        fs_fn: Callable[[], Any],
        space_fn: Callable[[str], str | None],
        path: str = PERSONAL_STATE_PATH,
    ) -> None:
        self._fs_fn = fs_fn
        self._space_fn = space_fn
        self._path = path

    def read_map(self, viewer: str) -> BlockMap:
        try:
            fs, space = _resolve_orgfs(self._fs_fn, self._space_fn, viewer, "personal state")
            content, _ = fs.read_text(space, self._path)
        except (DaemonRequestError, StorageError):
            return {}
        return _decode_map(content)

    def update_map(
        self,
        viewer: str,
        change: Callable[[BlockMap], None],
        *,
        authorize: Callable[[], None] | None = None,
    ) -> BlockMap:
        with _LOCK:
            for attempt in range(3):
                if authorize is not None:
                    authorize()
                fs, space = _resolve_orgfs(self._fs_fn, self._space_fn, viewer, "personal state")
                try:
                    snapshot = fs.read_text_snapshot(space, self._path)
                except StorageError as error:
                    if error.code != "unknown-doc":
                        raise ipc_errors.DaemonUnavailableError(
                            "personal state document cannot be read"
                        ) from error
                    before: BlockMap = {}
                    version = None
                else:
                    before = _decode_map(snapshot.content)
                    version = snapshot.version
                values = before.copy()
                change(values)
                if values == before:
                    return before
                if version is None and "/" in self._path:
                    try:
                        fs.mkdir(space, self._path.rsplit("/", 1)[0])
                    except StorageError as error:
                        if error.code != "invalid-argument":
                            raise ipc_errors.DaemonUnavailableError(
                                "personal state directory creation failed"
                            ) from error
                try:
                    fs.write_text(
                        space, self._path, _encode_map(values),
                        blocks=True, expect_version=version, create_only=version is None,
                    )
                    content, _ = fs.read_text(space, self._path)
                except StorageError as error:
                    if error.code == "stale-write" and attempt < 2:
                        continue
                    raise ipc_errors.DaemonUnavailableError("personal state write failed") from error
                stored = _decode_map(content)
                if any(stored.get(k) != v for k, v in values.items() if before.get(k) != v):
                    raise ipc_errors.DaemonUnavailableError("personal state read-back mismatch")
                return stored
            raise ipc_errors.DaemonUnavailableError("personal state write conflict")


__all__ = [
    "BlockMap",
    "ConversationBlocksPort",
    "OrgFsBlockMapPort",
    "OrgFsPersonalStatePort",
    "PERSONAL_STATE_PATH",
    "PersonalStatePort",
    "REACTION_LIKE_PREFIX",
    "READ_PREFIX",
    "READ_THROUGH_PREFIX",
    "SAVE_PREFIX",
    "apply_block_like",
    "apply_read",
    "apply_save",
    "decode_block_likes",
    "is_read",
    "is_saved",
    "reaction_like_key",
    "read_key",
    "read_through_key",
    "save_key",
]
