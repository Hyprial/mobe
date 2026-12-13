"""Per-call time budget for ``org.request``: one deadline, a cap per external step.

Decision (2026-12-10, org.request time budget): the requester handed every
mailbox call a hard-coded 5 s that had to cover discovery, the token POST and
the mailbox request together.  A staging run measured before this change
reported 2.6 to 3.9 s per issuer request and nine failures out of nine, which
is consistent with the budget running out before the mailbox POST was sent
(reproduced here with a stub issuer that delays 3 s per request, not measured
against the real issuer).  A timeout that is written down cannot follow the
issuer or the method, so the budget is derived at runtime:

* Total = the method's declared ``call_timeout_seconds`` minus
  ``CALL_MARGIN_SECONDS``.  The margin is ``(sidecar calls + 1) *
  MEMBERSHIP_REPLY_MARGIN_SECONDS``: every sidecar call outlives its own
  timeout by one reply margin, and one margin is left for the daemon to
  answer before the caller's transport deadline.  ``org.request`` makes at
  most two sidecar calls (derive key, open reply), so the margin is 3 s and
  the steps share 57 s of the declared 60 s.
* Each external step has a cap.  A step covers its own discovery, token
  refresh and HTTP request, so the three slow requests of the defect share
  the cap of the step that needs them, not three separate caps.  A step is
  given ``min(cap, remaining)``.
* The caps are runtime data: ``DEFAULT_STEP_CAPS_SECONDS`` is their only
  definition, and ``step_caps`` overlays ``MOBE_ORG_REQUEST_*_SECONDS`` from
  the environment, so a slow issuer or a profile can raise one step without a
  release.  An unusable override is refused before anything is sent.
* The caps do not divide the total and no step can have the total.  A step
  never gets more than its own cap, whatever is left; the total only bounds
  the sum.  With the default caps the slowest possible call spends 5 + 20 +
  20 + 5 = 50 s on external steps, inside 57 s, and a step that used its whole
  cap leaves the later steps that much less time.
* Time is counted from the moment the request enters the daemon (``started``
  is taken by the caller that first receives it), not from the first external
  step, so local work before the first step spends the same budget.  Each
  step receives its allowance as a number of seconds and keeps its own
  deadline from it; the next step's allowance is computed against the same
  clock, so a step that used its whole cap leaves the call that much poorer.
* ``step_allowance`` raises the step's own ``SERVICE_UNAVAILABLE`` data when
  nothing is left, so a step that starts too late is reported as the step that
  ran out and never receives a timeout the transport would refuse.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import math
import os
import time
from types import MappingProxyType

from mobe.kernel import (
    MEMBERSHIP_REPLY_MARGIN_SECONDS,
    DaemonRequestError,
    ipc_errors,
)

SIDECAR_STEPS = frozenset({"derive-key", "open-reply"})
MAILBOX_STEPS = frozenset({"mailbox-post", "mailbox-read"})
SIDECAR_TIMEOUT = "SIDECAR_TIMEOUT"
DEFAULT_STEP_CAPS_SECONDS: Mapping[str, float] = MappingProxyType({
    "derive-key": 5.0,
    "mailbox-post": 20.0,
    "mailbox-read": 20.0,
    "open-reply": 5.0,
})
CALL_MARGIN_SECONDS = (len(SIDECAR_STEPS) + 1) * MEMBERSHIP_REPLY_MARGIN_SECONDS
_ENV_PREFIX = "MOBE_ORG_REQUEST_"
_ENV_SUFFIX = "_SECONDS"


def call_budget_seconds(declared: int) -> float:
    """Seconds the steps of one call may spend: the declared deadline minus the margin."""

    return float(declared) - CALL_MARGIN_SECONDS


def phase_data(phase: str, reason: str) -> dict[str, str]:
    """The caller-visible cause of a failed step."""

    return {"phase": phase, "reason": reason}


def step_caps(environ: Mapping[str, str] | None = None) -> dict[str, float]:
    """The step caps with the environment's overrides applied."""

    source = os.environ if environ is None else environ
    caps: dict[str, float] = {}
    for step, default in DEFAULT_STEP_CAPS_SECONDS.items():
        raw = source.get(_ENV_PREFIX + step.upper().replace("-", "_") + _ENV_SUFFIX)
        caps[step] = default if raw is None else _override_seconds(raw)
    return caps


def _override_seconds(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise _step_error("budget", "invalid") from None
    if not math.isfinite(value) or value <= 0:
        raise _step_error("budget", "invalid")
    return value


def _step_error(phase: str, reason: str) -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.SERVICE_UNAVAILABLE,
        "organization membership request could not complete",
        phase_data(phase, reason),
    )


@dataclass(frozen=True, slots=True)
class CallBudget:
    """What is left of one ``org.request`` call, for each step in turn."""

    total: float
    started: float
    clock: Callable[[], float] = time.monotonic
    caps: Mapping[str, float] = DEFAULT_STEP_CAPS_SECONDS

    def allowance(self, step: str) -> float:
        """The seconds this step may take now: the smaller of its cap and what remains."""

        return min(self.caps[step], self.total - (self.clock() - self.started))


def step_allowance(step: str, budget: CallBudget | None) -> float:
    """Seconds to hand one external step, or the step's own error when nothing is left.

    The mailbox and the sidecar each keep their own deadline from the number
    they are given, so the step cannot outlive it and the budget does not
    need a countdown of its own.  ``budget`` None gives the step its cap.
    """

    left = DEFAULT_STEP_CAPS_SECONDS[step] if budget is None else budget.allowance(step)
    if left <= 0:
        raise _step_error(step, "timeout")
    return left


__all__ = [
    "CALL_MARGIN_SECONDS",
    "DEFAULT_STEP_CAPS_SECONDS",
    "MAILBOX_STEPS",
    "SIDECAR_STEPS",
    "SIDECAR_TIMEOUT",
    "CallBudget",
    "call_budget_seconds",
    "phase_data",
    "step_allowance",
    "step_caps",
]
