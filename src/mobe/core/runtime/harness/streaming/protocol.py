"""Streaming-turn protocol vocabulary and timeout resolution."""

from dataclasses import dataclass, field, replace

from mobe.core.runtime.harness.turn_delivery.turn.turn_ports import TurnResultProjection
from mobe.core.runtime.ports.interface import (
    TURN_IDLE_TIMEOUT_ENV as TURN_IDLE_TIMEOUT_ENV,
    TURN_TIMEOUT_ENV as TURN_TIMEOUT_ENV,
    HarnessDelivery,
    HarnessResult,
    ProgressObservation as ProgressObservation,
    TurnClient as TurnClient,
    TurnClientFactory as TurnClientFactory,
    TurnCompletedObserver as TurnCompletedObserver,
    TurnFailureSpecObserver as TurnFailureSpecObserver,
    TurnRoute,
    TurnStartedObserver as TurnStartedObserver,
    resolve_turn_timeout_seconds as resolve_turn_timeout_seconds,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class _StreamingCompletion(TurnResultProjection):
    source: HarnessResult = field(repr=False)


def project_completion(result: HarnessResult) -> TurnResultProjection:
    if result.status.value == "completed" and result.route_outcome == "next":
        return _StreamingCompletion(
            delivery_id=result.delivery_id, recipient=result.recipient, status=result.status.value,
            output=result.output, error=result.error, failure_code=result.failure_code, source=result,
        )
    return TurnResultProjection(
        delivery_id=result.delivery_id, recipient=result.recipient, status=result.status.value,
        output=result.output, error=result.error, failure_code=result.failure_code,
    )


def completed_choice(projected: TurnResultProjection) -> HarnessResult | None:
    if (
        isinstance(projected, _StreamingCompletion)
        and len(projected.message_ids) <= 1
        and replace(projected, message_ids=()) == project_completion(projected.source)
    ):
        return replace(projected.source, message_ids=projected.message_ids)
    return None


def routed_turn(
    delivery: HarnessDelivery, result: HarnessResult, choice: TurnRoute | None
) -> HarnessResult:
    if (
        not isinstance(choice, TurnRoute)
        or choice.message_id != delivery.delivery_id
        or choice.label not in ("done", "ask")
        or not isinstance(choice.message, str)
        or not choice.message.strip()
        or len(delivery.message_ids) > 1
        or delivery.workflow
        or delivery.hook_request
        or delivery.notice
    ):
        return result
    return replace(
        result, output=choice.message, route_label=choice.label, route_outcome="next"
    )


def ended_after_loop(process: object) -> bool:
    """Ask the system for the exit that a closed event loop no longer reports.

    This reads private parts of asyncio, so any error only means: not confirmed.
    """

    try:
        return process._loop.is_closed() and process._transport.get_extra_info("subprocess").poll() is not None
    except Exception:
        return False


_STOP = object()
_PROGRESS_QUEUE_MAX = 256
_TURN_DELIVERY_MAX = 128
_TURN_FAILURE_OBSERVER_QUEUE_MAX = 16
_OBSERVER_STOP = object()
_TURN_CONDITION_EVENTS = {
    "turn-stalled": "worker.turn.stalled",
    "turn-resumed": "worker.turn.resumed",
}
