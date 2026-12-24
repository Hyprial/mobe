from __future__ import annotations

from pathlib import Path


from mobe.core.runtime.ports import HarnessDelivery
from mobe.kernel import HarnessLaunchSpec

FAKE_PI = Path(__file__).resolve().parents[6] / 'tests/fixtures/harnesses/fake_pi_rpc.py'


def spec(*, args: tuple[str, ...] = (), session_ref: str | None = None) -> HarnessLaunchSpec:
    return HarnessLaunchSpec(
        harness="pi",
        name="pi-worker",
        headless=True,
        args=args,
        session_ref=session_ref,
    )


def delivery(delivery_id: str, message: str) -> HarnessDelivery:
    return HarnessDelivery(
        delivery_id=delivery_id,
        conversation_id="conversation-1",
        sender="requester",
        recipient="agent:op:node-1:pi-worker",
        message=message,
    )


def _prompt(body: str) -> str:
    """Header plus ``body``: the exact prompt for a ``delivery()``; the fake echoes it + " done"."""
    return f"[Harness Network message from requester to agent:op:node-1:pi-worker]\n{body}"


# --- pi --session-id charset gate (end-to-end shape) -------------------------
#
# Pi >=0.76 validates --session-id against [A-Za-z0-9._-] and exits at launch
# on any other character (colons included).  FAKE_PI_VALIDATE_SESSION_ID=1
# mirrors that gate; a colon-containing ref must therefore fail startup when
# the sanitization is removed (mutation guard) and pass after it.


def _reaped_process_with(stdout_stream, stderr_stream):
    class Reaped:
        returncode = 0
        stdin = None
        stdout = stdout_stream
        stderr = stderr_stream

        async def wait(self) -> int:
            return 0

        def terminate(self) -> None:  # pragma: no cover - already reaped
            raise AssertionError("already reaped")

        def kill(self) -> None:  # pragma: no cover - already reaped
            raise AssertionError("already reaped")

    return Reaped()


# Shared builders/data and fixture registrations used by the focused modules.
__all__ = [
    'FAKE_PI',
    '_prompt',
    '_reaped_process_with',
    'delivery',
    'spec',
]
