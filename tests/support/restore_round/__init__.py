"""One restore round, run inline, for tests that call the daemon's restore steps.

A terminal Agent is restored only after the terminal host answered for it.  A
rig with a stand-in launcher has no host; ``empty_terminal_host`` answers that
no program of the Agent is left, which is what a reboot leaves behind.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.runtime.harness.runtime.ports import HarnessRestoreProjection


class BatchRestore:
    """Gives a fake harness runtime the registration calls.

    A subclass states one ``restore(batch)``.  It is called once, with every
    Agent the daemon decided to start, after the last decision, and not at all
    when the daemon decided to start none.
    """

    def register_restore(self, settlement_id: str, desired: tuple[Any, ...]) -> tuple[str, ...]:
        del settlement_id
        keys = tuple(f"{spec.harness}:{spec.member or spec.name}" for spec in desired)
        self._undecided = set(keys)
        self._decided: list[Any] = []
        self._summary: Any = None
        return keys

    def decide_restore(
        self, settlement_id: str, harness_id: str, spec: Any | None, *, error: str | None = None
    ) -> bool:
        del settlement_id, error
        if harness_id not in self._undecided:
            return False
        self._undecided.remove(harness_id)
        if spec is not None:
            self._decided.append(spec)
        if not self._undecided:
            self._summary = (
                self.restore(tuple(self._decided))
                if self._decided
                else HarnessRestoreProjection(0, 0, 0, 0)
            )
        return True

    def restore_result(self, settlement_id: str) -> Any:
        del settlement_id
        return self._summary


@contextmanager
def empty_terminal_host() -> Iterator[None]:
    host = SimpleNamespace(member_snapshot=lambda _key: (), member_roles_snapshot=lambda _keys: ())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("mobe.core.app.terminals.members.member_supervisor", lambda _app: host)
        yield


def restore_harnesses(app: Any) -> None:
    """Register, decide and settle, in the order the daemon's restore thread does."""

    app._register_restore_targets()
    app._restore_harnesses()
    app._settle_harness_restore()
