"""M2 onboarding contract package; declarations and pure state only.

Decision: gui-m2-onboarding-contracts-20261105.  There is no production
handler binding here.  The common line registers these declarations after the
structural packages merge; until then the package is consumed by isolated
contract tests and by the interface notes for the later runtime nodes.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from .examples import (
    AUTH_CANCEL_EXAMPLES,
    AUTH_GET_EXAMPLES,
    DEVICE_EXAMPLES,
    INITIALIZE_EXAMPLES,
    LOGIN_BEGIN_EXAMPLES,
    LOGOUT_EXAMPLES,
    RELOGIN_EXAMPLES,
    STATUS_EXAMPLES,
)
from .specs import (
    AUTH_LOGOUT_SPEC,
    AUTH_OPERATION_CANCEL_SPEC,
    AUTH_OPERATION_GET_SPEC,
    AUTH_RELOGIN_SPEC,
    DEVICE_ENSURE_SPEC,
    INITIALIZE_SPEC,
    LOGIN_BEGIN_SPEC,
    ONBOARDING_SPECS,
    STATUS_SPEC,
)
from .state import (
    AUTH_OPERATION_CONFLICT as AUTH_OPERATION_CONFLICT,
    AUTH_OPERATION_NOT_FOUND as AUTH_OPERATION_NOT_FOUND,
    LOGOUT_STATES,
    CallContext,
    CancelOutcome,
    FirstRunSnapshot,
    OnboardingStateError,
    OperationError,
    OperationRecord,
    OperationStore,
    PromotionClaim,
    StoreSnapshot,
    Surface,
    authorize_call,
    onboarding_status,
    status_snapshot,
)

_EXACT_PAIRS = frozenset(
    {("bootstrap", "local-bootstrap"), ("serving", "local-gui")}
)
_FRAME = threading.local()


def _frame_stack() -> list[CallContext]:
    stack = getattr(_FRAME, "contexts", None)
    if stack is None:
        stack = []
        _FRAME.contexts = stack
    return stack


@contextmanager
def admitted_onboarding_context(context: CallContext) -> Iterator[None]:
    """Attach one already-admitted frame and clear it in ``finally``."""

    if not isinstance(context, CallContext):
        raise TypeError("an admitted CallContext is required")
    if (context.phase, context.caller) not in _EXACT_PAIRS:
        raise ValueError("the onboarding phase/caller pair is not admitted")
    stack = _frame_stack()
    stack.append(context)
    try:
        yield
    finally:
        stack.pop()
        if not stack:
            try:
                del _FRAME.contexts
            except AttributeError:
                pass


def current_onboarding_context() -> CallContext | None:
    """The innermost admitted frame for this thread, if any."""

    stack = getattr(_FRAME, "contexts", None)
    return stack[-1] if stack else None

ONBOARDING_EXAMPLES = (
    STATUS_EXAMPLES,
    LOGIN_BEGIN_EXAMPLES,
    AUTH_GET_EXAMPLES,
    AUTH_CANCEL_EXAMPLES,
    DEVICE_EXAMPLES,
    INITIALIZE_EXAMPLES,
    LOGOUT_EXAMPLES,
    RELOGIN_EXAMPLES,
)

__all__ = [
    "AUTH_LOGOUT_SPEC",
    "AUTH_OPERATION_CANCEL_SPEC",
    "AUTH_OPERATION_GET_SPEC",
    "AUTH_RELOGIN_SPEC",
    "LOGOUT_STATES",
    "CallContext",
    "CancelOutcome",
    "DEVICE_ENSURE_SPEC",
    "FirstRunSnapshot",
    "INITIALIZE_SPEC",
    "LOGIN_BEGIN_SPEC",
    "ONBOARDING_EXAMPLES",
    "ONBOARDING_SPECS",
    "OnboardingStateError",
    "OperationError",
    "OperationRecord",
    "OperationStore",
    "PromotionClaim",
    "STATUS_SPEC",
    "StoreSnapshot",
    "Surface",
    "admitted_onboarding_context",
    "authorize_call",
    "current_onboarding_context",
    "onboarding_status",
    "status_snapshot",
]
