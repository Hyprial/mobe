"""Closed launch diagnostics across the existing text-only lifecycle bridge.

Only an exact adapter-owned code/phase/reason sentence is decoded. Unknown
stderr and lifecycle diagnostics never become structured model failure data.

``PI_VERSION_TEXT`` and ``OLD_PI_VERSION_TEXT`` are texts of failures that an earlier
daemon saved; no start writes them any more, and both still show as the first one.
The GUI reads the versions and the install command out of it, so change its form
together with ``pi-version.ts``.
"""

from mobe.error import codes
from mobe.core.runtime.ports.interface import MODEL_BINDING_FAILURES

MODEL_START_FAILURES = {
    **MODEL_BINDING_FAILURES,
    codes.MODEL_RESUME_MISMATCH: ("admission", ("model-mismatch",)),
    codes.MODEL_COMBINATION_UNSUPPORTED: ("admission", ("runtime-option", "model-mismatch")),
    codes.MODEL_AUTH_UNAVAILABLE: ("authorize", ("unreadable",)),
}

PROVEN_PI_VERSIONS = ("0.85.1", "1.2.0", "1.3.0", "1.11.0")
PI_VERSION_TEXT = (
    "Unsupported Pi version. A Pi Agent with a bound model needs Pi "
    f"{', '.join(PROVEN_PI_VERSIONS[:-1])} or {PROVEN_PI_VERSIONS[-1]}. "
    f"Run: npm install -g @earendil-works/pi-coding-agent@{PROVEN_PI_VERSIONS[-1]}"
)
OLD_PI_VERSION_TEXT = "MODEL_COMBINATION_UNSUPPORTED: admission/sdk-version"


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
