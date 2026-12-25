"""The harness port passes a completion on under the event's own attempt token.

The port stamps every completion with the generation and version it read when
it took the request, so neither says which start the event belongs to.  The
event's own token does: it names operation, direction and step.

The port, the event journal and the router are real; the actor's events are
published by hand.  The waiter accepts exactly the version the port stamps, so
nothing but the token can keep the foreign event out.  With the request's token
in place of the event's own, both cases fail at the first receipt: COMMITTED.
"""

from __future__ import annotations

import pytest

from mobe.core.app.composition import CorrelatedDomainEvents
from mobe.core.app.correlation.correlation import CompletionReceipt
from mobe.core.app.lifecycle.atomic_lifecycle_ports import HarnessLifecycleDomainPort
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessMutationCompleted
from mobe.kernel import LifecycleMutationCompleted, LifecycleMutationRequest, MutationProvenance
from mobe.kernel.impl.contracts.ports import PortAdmission

from ..support import _settles, _spec
from .support import _RecordingRouter

GENERATION = 2
OWN = "new:forward:3"
CORRELATION = f"lifecycle:{OWN}"


def _completed(attempt_token: str) -> LifecycleMutationCompleted:
    return LifecycleMutationCompleted(
        CORRELATION,
        attempt_token,
        GENERATION,
        0,
        "harness",
        MutationProvenance(True, True, "resource"),
        HarnessMutationCompleted(CORRELATION, GENERATION, 0, "codex:worker", True),
    )


def _unused(*_args: object) -> object:
    raise AssertionError("not part of these cases")


@pytest.mark.parametrize("token", ["old:forward:3", ""], ids=["another-start", "empty"])
def test_a_completion_without_the_right_token_does_not_finish_the_start(token: str) -> None:
    events = CorrelatedDomainEvents()
    router = _RecordingRouter()
    port = HarnessLifecycleDomainPort(
        failure_control=_unused,  # type: ignore[arg-type]
        domain="harness",
        router=router,
        generation=lambda: GENERATION,
        version=lambda: 0,
        submit_domain=lambda _request: PortAdmission.ACCEPTED,
        wait_domain=lambda correlation, expected: events.wait(
            correlation, expected, timeout=5.0  # type: ignore[arg-type]
        ),
        retire_receipt=_unused,  # type: ignore[arg-type]
        confirm_receipt_retired=_unused,  # type: ignore[arg-type]
    )
    request = LifecycleMutationRequest(
        CORRELATION, OWN, "new", None, EnsureHarnessCommand(CORRELATION, _spec().harness)
    )
    waiter = router.register(
        CORRELATION, attempt_token=OWN, generation=GENERATION, versions=frozenset({0, 1})
    )
    try:
        events.publish(_completed(token))
        assert port.submit(request) is PortAdmission.ACCEPTED
        assert _settles(lambda: len(router.published) == 1 and not port._pending)
        assert router.published[0].receipt is CompletionReceipt.STALE
        assert router.pending() == 1

        events.publish(_completed(OWN))
        assert port.submit(request) is PortAdmission.ACCEPTED
        assert waiter.wait(5.0).attempt_token == OWN  # type: ignore[attr-defined]
    finally:
        port.drain(5.0)
        events.close()
