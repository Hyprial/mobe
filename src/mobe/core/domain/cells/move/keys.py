"""Carry the entries of the key store without a file that holds a key.

The entries are one block of the encrypted transfer. Landing puts them into a new
store in the new home and never writes the block itself. No message here repeats an
error of the store or of the decoder, and none is raised while such an error is
handled: it can hold the text it failed on.

The store has no way to take over its event history or the key of its fingerprints,
so the new store starts its own. ``check`` says so if there is a history.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Collection
from pathlib import Path

from mobe.core.runtime.ports.interface import MoveError, MoveFile, made_entry

from ..kinds.agent.interface import AgentSecretStore, StoredSecret, secret_environment_name_is_allowed
from .files import ARRIVED, KEY_STORE

KEYS = f"{ARRIVED}/keys.json"


def stored(home: Path) -> dict[str, StoredSecret]:
    """The entries by the name under which a harness declares its logins."""
    return {f"{item.service}/{item.field}": item for item in _read(home, AgentSecretStore.list)}


def has_history(home: Path) -> bool:
    return bool(_read(home, AgentSecretStore.history))


def _read(home: Path, rows: Callable[[AgentSecretStore], tuple]) -> tuple:
    if not os.path.lexists(home / KEY_STORE):
        return ()
    try:
        return rows(AgentSecretStore(home, read_only=True))
    except (OSError, ValueError, sqlite3.Error):
        raise MoveError("The key store of the agent cannot be read") from None


def not_storable(entries: dict[str, StoredSecret], logins: Collection[str]) -> list[str]:
    """Names an older version accepted and the store of the new device refuses."""
    return [name for name, item in entries.items() if name not in logins and not secret_environment_name_is_allowed(item.field)]


def exported(home: Path, logins: Collection[str]) -> MoveFile | None:
    entries = [[item.service, item.field, item.value, item.updated_at_ms]
               for name, item in stored(home).items() if name not in logins]
    return made_entry(KEYS, json.dumps(entries).encode()) if entries else None


def land(home: Path, arrived: MoveFile) -> None:
    if os.path.lexists(home / KEY_STORE):
        raise MoveError("The new home already has a key store")
    body = b"".join(arrived.blocks())
    if (len(body), hashlib.sha256(body).hexdigest()) != (arrived.size, arrived.sha256):
        raise MoveError("The keys did not arrive as they were sent")
    failed = False
    try:
        store = AgentSecretStore(home)
        for service, field, value, at_ms in json.loads(body):
            store.set(service=service, field=field, value=value, actor="agent-move", via="daemon", at_ms=at_ms)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        failed = True
    if failed:
        raise MoveError("The key store cannot be set up in the new home")
