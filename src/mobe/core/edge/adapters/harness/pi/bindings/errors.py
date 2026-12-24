"""Closed launch diagnostics across the existing text-only lifecycle bridge.

Only an exact adapter-owned code/phase/reason sentence is decoded. Unknown
stderr and lifecycle diagnostics never become structured model failure data.
"""

from mobe.error import codes
from mobe.core.runtime.ports.interface import MODEL_BINDING_FAILURES

MODEL_START_FAILURES = {
    **MODEL_BINDING_FAILURES,
    codes.MODEL_RESUME_MISMATCH: ("admission", ("model-mismatch",)),
    codes.MODEL_COMBINATION_UNSUPPORTED: ("admission", ("runtime-option", "model-mismatch")),
    codes.MODEL_AUTH_UNAVAILABLE: ("authorize", ("unreadable",)),
}


class PiStartPreconditionError(ValueError):
    """The configuration or the installed Pi has to change first; another try cannot help."""

    code = codes.HARNESS_START_FAILED
    permanent_start_failure = True
    start_precondition_failure = True


class PiModelBindingError(ValueError):
    permanent_start_failure = True
    start_precondition_failure = True

    def __init__(self, code: str, phase: str, reason: str):
        expected, reasons = MODEL_START_FAILURES[code]
        if phase != expected or reason not in reasons:
            raise ValueError("invalid model launch diagnostic")
        self.code = code
        self.data = {"phase": phase, "reason": reason}
        super().__init__(f"{code}: {phase}/{reason}")


def failure_data(code: str, detail: str) -> dict[str, str]:
    detail = detail.removeprefix(f"harness.ensure failed: {code}: ")
    phase, reasons = MODEL_START_FAILURES.get(code, ("", ()))
    return next(({"phase": phase, "reason": reason} for reason in reasons
                 if detail == f"{code}: {phase}/{reason}"), {})
