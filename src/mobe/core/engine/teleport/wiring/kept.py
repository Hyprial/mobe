# Decision record (file header; no inline comments by repository rule):
# - #2673 point 16: the key store and ``secrets/tools`` do not travel, and the
#   source home is deleted after a confirmed move, so ``keep`` first renames
#   them into ``<mobe home>/state/teleport/kept/<agent>-<operation id>``.
#   Nothing empties or deletes that folder.  It lies below the mobe home, like
#   the agent homes, so a rename suffices and no second copy arises.
# - The SQLite sidecars move before the database: whatever is still in the home
#   after an interruption is then never a database without its journal.
# - Every home has an empty key store, so only a stored value, an unreadable
#   store or a tool file counts as something to keep.
"""Keep the stored keys and tool logins of a moved agent on the source machine."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from mobe.core.domain.cells.kinds.agent.secret_store import AgentSecretStore
from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.transfer.archive.bundle import EXCLUDED_ROOT_FILE_NAMES
from mobe.kernel import secure_private_directory

STORE = "secrets.sqlite"
TOOLS = "secrets/tools"


def _listed(names):
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return ", ".join(names[:5]) + more


def _keys(home):
    if not os.path.lexists(home / STORE):
        return ""
    try:
        names = [f"{item.service}/{item.field}" for item in AgentSecretStore(home, read_only=True).list()]
    except (OSError, ValueError, sqlite3.Error):
        return "a key store that cannot be read"
    return f"stored keys ({_listed(names)})" if names else ""


def _tools(home):
    root, unreadable = home / TOOLS, []
    held = root.is_symlink() or any(
        files or any(Path(current, name).is_symlink() for name in folders)
        for current, folders, files in os.walk(root, onerror=unreadable.append)
    )
    return f"tool logins ({TOOLS})" if held or os.path.lexists(root) and unreadable else ""


def kept_folder(mobe_home, name, operation_id):
    return Path(mobe_home) / "state/teleport/kept" / f"{name}-{operation_id}"


def notices(home, folder, borrowers):
    """What the user must know; service and field names only, never a value."""

    lines = []
    if held := [text for text in (_keys(home), _tools(home)) if text]:
        lines.append(f"{' and '.join(held)} of this agent do not travel. The move keeps them on this machine in "
                     f"{folder} and never deletes them. Set them again on the new machine")
    if borrowers:
        lines.append(f"these agents on this machine use a key of the moved agent and lose it: {_listed(borrowers)}")
    return lines


def keep(home, folder):
    """Rename the key store and the tool logins into ``folder``, which must be new."""

    parts = []
    if _keys(home):
        parts = [name for name in sorted(EXCLUDED_ROOT_FILE_NAMES, reverse=True) if os.path.lexists(home / name)]
    if _tools(home):
        parts.append(TOOLS)
    if not parts:
        return
    try:
        for parent in (folder.parents[2], folder.parents[1], folder.parent):
            secure_private_directory(parent, create=True)
        folder.mkdir(mode=0o700)
        for part in parts:
            if part == TOOLS:
                (folder / TOOLS).parent.mkdir(mode=0o700)
            os.rename(home / part, folder / part)
    except (OSError, ValueError) as error:
        raise TeleportError("TELEPORT_SOURCE_CLEANUP_FAILED", (
            "The stored keys and tool logins could not be kept, so the agent stays stopped here and nothing was "
            f"deleted. They are in {home} and, as far as already moved, in {folder}. Copy what is still in the "
            "agent's folder before you destroy the agent")) from error
