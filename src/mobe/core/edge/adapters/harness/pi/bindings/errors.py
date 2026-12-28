"""Closed launch diagnostics across the existing text-only lifecycle bridge.

Only an exact adapter-owned code/phase/reason sentence is decoded. Unknown
stderr and lifecycle diagnostics never become structured model failure data.

A refusal that names a Magpie problem (#2994) crosses the same bridge and is
decoded here too, by its exact sentence, for every harness.
"""

from mobe.error import codes
from mobe.core.runtime.ports.interface import MODEL_BINDING_FAILURES

MODEL_START_FAILURES = {
    **MODEL_BINDING_FAILURES,
    codes.MODEL_RESUME_MISMATCH: ("resume", ("binding-changed", "model-changed", "provenance-missing")),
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
    for problem, sentence in codes.MAGPIE_PROBLEMS.items():
        expected_code, reason = (
            (codes.TARGET_NOT_FOUND, "model-not-found")
            if problem == "no-models"
            else (codes.SERVICE_UNAVAILABLE, "gateway-unavailable")
        )
        if code != expected_code:
            continue
        sentences = (sentence, *codes.MAGPIE_EXTRA_PROBLEM_GUIDANCE.get(problem, ()))
        if any(detail == f"{code}: admission/{reason}. {text}" for text in sentences):
            return {"phase": "admission", "reason": reason, "problem": problem}
    phase, reasons = MODEL_START_FAILURES.get(code, ("", ()))
    return next(({"phase": phase, "reason": reason} for reason in reasons
                 if detail == f"{code}: {phase}/{reason}"), {})
