# Decisions (slice #1667, design group-share-incremental §2.1, §6.1 "提交账本"):
# - ``Feed`` records every notice of one watch.  It asserts nothing itself;
#   ``take`` returns what arrived since the last ``take``, so a test reads the
#   notices of one operation and nothing before it.
# - Every call of the sink checks that the writer still holds the space lock
#   (``held``), because the counters of the later index rely on it.
"""A recording document watch for the change feed tests."""

from __future__ import annotations

import json
from typing import Any

PREFIX = "conversations/"
CREATE = {"blocks": True, "create_only": True}


class Feed:
    def __init__(self, fs: Any, prefix: str = PREFIX, probe: Any = None) -> None:
        self.notices: list[tuple[str, frozenset[str] | None]] = []
        self.held: list[bool] = []
        self._probe = probe
        self.watch = fs.watch_documents(prefix, self._sink)

    def _sink(self, space_id: str, paths: frozenset[str] | None) -> None:
        if self._probe is not None:
            self.held.append(self._probe.held_here())
        self.notices.append((space_id, paths))

    def take(self) -> list[frozenset[str] | None]:
        taken, self.notices = self.notices, []
        return [paths for _space_id, paths in taken]


def group(name: str) -> str:
    return f"{PREFIX}{name}.jsonl"


def body(**blocks: str) -> str:
    return json.dumps(blocks)


def create(fs: Any, space_id: str, path: str, **blocks: str) -> Any:
    return fs.write_text(space_id, path, body(**blocks), **CREATE)


def update(fs: Any, space_id: str, path: str, **blocks: str) -> Any:
    version = fs.stat(space_id, path).version
    return fs.write_text(space_id, path, body(**blocks), blocks=True, expect_version=version)
