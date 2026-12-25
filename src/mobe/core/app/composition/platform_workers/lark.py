"""Process root of the Lark gateway worker child.

Decision block (boundary slice B2, 2026-12-08): the command constant, the actor host
custody, the daemon alarm types and the inbox summary function live here, outside the
edge adapter, so the Lark worker imports no app-layer or daemon module. The worker is
reached only through the ``interface`` face of the Lark adapter package.
``MOBE_LARK_WORKER_COMMAND`` still overrides this command in the launcher.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from mobe.kernel import Logger

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.platform.lark.interface import run

if TYPE_CHECKING:
    from mobe.core.domain.messaging.interface import Alarm, AlarmEmitter

LARK_WORKER_COMMAND: tuple[str, ...] = (
    sys.executable,
    "-P",
    "-m",
    "mobe.core.app.composition.platform_workers.lark",
)


class _DaemonLarkAlarms:
    """Alarm records and emitters from the daemon's correlation layer."""

    @property
    def record(self) -> type[Alarm]:
        from mobe.core.domain.messaging.interface import Alarm

        return Alarm

    @staticmethod
    def emitter(
        logger: Logger,
        *,
        deliver_human: Callable[[Alarm, str], bool],
        claim: Callable[[str, str, int, int], bool],
        clock_ms: Callable[[], int],
    ) -> AlarmEmitter:
        from mobe.core.domain.messaging.interface import AlarmEmitter

        return AlarmEmitter(
            logger,
            deliver_human=deliver_human,
            claim=claim,
            clock_ms=clock_ms,
        )


LARK_WORKER_ALARMS = _DaemonLarkAlarms()


def main(argv: list[str] | None = None) -> int:
    """Run one Lark gateway worker in this child process."""

    from mobe.core.domain.messaging.interface import summary_from_text

    return run(
        argv,
        hosts=ActorHostCustody(
            None, owner="lark-worker-entry", fallback=standalone_actor_host_registry
        ),
        alarms=LARK_WORKER_ALARMS,
        summarize=summary_from_text,
    )


if __name__ == "__main__":
    raise SystemExit(main())
