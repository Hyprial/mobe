"""Process root of the whatsapp worker child.

Decision block (boundary slice B2, 2026-12-08): the command constant and the
child command live here, outside the edge adapter, so the tryx driver and the
generic worker entry import no app-layer module.  The driver factory is
imported statically, as the generic worker requires, and only through the
``interface`` faces of the two edge packages.
"""

from __future__ import annotations

import sys

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.platform.whatsapp.interface import create_driver
from mobe.core.edge.adapters.platform.worker.interface import run

WHATSAPP_WORKER_COMMAND: tuple[str, ...] = (
    sys.executable,
    "-P",
    "-m",
    "mobe.core.app.composition.platform_workers.whatsapp",
)


def main(argv: list[str] | None = None) -> int:
    """Run the generic worker around the tryx driver in this child process."""

    return run(
        argv,
        factory=create_driver,
        hosts=ActorHostCustody(
            None, owner="adapter-worker-entry", fallback=standalone_actor_host_registry
        ),
    )


if __name__ == "__main__":
    raise SystemExit(main())
