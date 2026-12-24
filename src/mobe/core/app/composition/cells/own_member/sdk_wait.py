"""Cell members whose start waits for the Claude SDK (#2237).

The harness actor starts such a member itself when the download has ended.
Reconcile only sees a start that did not become ready, and a failed member
admits no work until it is planned again. So the wait is followed here, and
its end, good or bad, plans the member once more.
"""

from __future__ import annotations

import threading
from typing import Any

from mobe.core.runtime.ports.interface import SdkDownloadPending, sdk_not_downloaded_reason

_LOOK_SECONDS = 1.0


class SdkWaits:
    """The waits that reconcile has recorded as failures."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._followed: set[str] = set()

    def answer(self, harnesses: Any, harness_id: str, cell_id: str, member: str) -> str | None:
        """What the member waits for or lacks, else ``None``; a wait is followed to its end."""

        row = harnesses.actor.read_harness(harness_id)
        if row is None or row.running or row.starting:
            return None
        text = sdk_not_downloaded_reason(str(row.error or ""))
        if text is not None and text.startswith(SdkDownloadPending.MARK):
            with self._lock:
                if self._closed.is_set() or harness_id in self._followed:
                    return text
                self._followed.add(harness_id)
            threading.Thread(
                target=self._follow, args=(harnesses, harness_id, cell_id, member),
                name="mobe-sdk-wait", daemon=True,
            ).start()
        return text

    def close(self) -> None:
        self._closed.set()

    def _follow(self, harnesses: Any, harness_id: str, cell_id: str, member: str) -> None:
        row = None
        try:
            while not self._closed.wait(_LOOK_SECONDS):
                row = harnesses.actor.read_harness(harness_id)
                if row is None or row.running or not (
                    row.starting or row.state == "retrying" or str(row.error).startswith(SdkDownloadPending.MARK)
                ):
                    break
        finally:
            with self._lock:
                self._followed.discard(harness_id)
        runtime = getattr(self._app, "_cell_runtime", None)
        coordinator = getattr(self._app, "_cell_reconcile_coordinator", None)
        if self._closed.is_set() or row is None or runtime is None or coordinator is None:
            return
        cell = runtime.lookup(cell_id)
        if cell is not None:
            coordinator.on_index((cell,), recheck=(member,))
