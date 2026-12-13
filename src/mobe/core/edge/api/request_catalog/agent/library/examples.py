"""Examples for an agent's library (GUI rework C, declared only).

Decision notes (C-methods §2.6, 2026-12-08): worker, alice's release agent,
works from the release notes in the organisation space, a folder in its
workspace and the changelog page on the web; reviewer has nothing yet.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet, ipc_errors

from ...daemon.declared import empty, invalid_case, refused, success

_AT_MS = 1790000600000
NOTES = {"id": "library-notes", "title": "release notes v1.4.0", "kind": "file", "source": "orgfs",
         "locator": "space-mobe-dev/docs/release-notes-v1.4.0.md", "updatedAtMs": _AT_MS}
SCRIPTS = {"id": "library-scripts", "title": "release scripts", "kind": "folder", "source": "workspace",
           "locator": "scripts/release", "updatedAtMs": _AT_MS - 3600000}
CHANGELOG = {"id": "library-changelog", "title": "changelog", "kind": "link", "source": "web",
             "locator": "https://example.com/changelog", "updatedAtMs": _AT_MS - 86400000}

EXAMPLES = (
    MethodExampleSet(
        method="agent.library.list",
        cases=(
            success("three-items", "a file, a folder and a link, newest first",
                    {"name": "worker", "limit": 20},
                    {"items": [NOTES, SCRIPTS, CHANGELOG], "nextCursor": None}),
            success("first-page", "one at a time", {"name": "worker", "limit": 1},
                    {"items": [NOTES], "nextCursor": "library-after-1"}),
            empty("no-items", "reviewer has no library yet", {"name": "reviewer"},
                  {"items": [], "nextCursor": None}, "nothing added to this agent's library"),
            invalid_case("missing-name", "name is required", {}, "name is required"),
            refused("unknown-agent", "no agent has this name", {"name": "release-bot"},
                    ipc_errors.AGENT_NOT_FOUND, "no agent named release-bot"),
        ),
    ),
)

__all__ = ["EXAMPLES"]
