"""Closed launch diagnostics across the existing text-only lifecycle bridge.

Only an exact adapter-owned code/phase/reason sentence is decoded. Unknown
stderr and lifecycle diagnostics never become structured model failure data.

``PROVEN_PI_VERSIONS`` is the one list of Pi versions that accept a bound model.
``PI_VERSION_TEXT`` is what the CLI prints; the GUI reads the versions and the
install command out of it, so change its form together with ``pi-version.ts``.
Member failures keep 300 characters of a diagnostic, so it must stay short.
Failures saved by an earlier daemon hold ``OLD_PI_VERSION_TEXT`` and still decode.

A refusal that names a Magpie problem (#2994) crosses the same bridge and is
decoded here too, by its exact sentence, for every harness.
"""

from mobe.error import codes
from mobe.core.runtime.ports.interface import MODEL_BINDING_FAILURES

MODEL_START_FAILURES = {
    **MODEL_BINDING_FAILURES,
    codes.MODEL_SESSION_BUSY: ("admission", ("session-reserved",)),
    codes.MODEL_RESUME_MISMATCH: ("resume", ("binding-changed", "model-changed", "provenance-missing")),
    codes.MODEL_COMBINATION_UNSUPPORTED: ("admission", ("mode", "sdk-version", "runtime-option", "session-storage")),
    codes.MODEL_AUTH_UNAVAILABLE: ("authorize", ("missing", "revoked", "ambiguous", "unreadable")),
}

PROVEN_PI_VERSIONS = ("0.85.1", "1.2.0", "1.3.0", "1.11.0")
PI_VERSION_TEXT = (
    "Unsupported Pi version. A Pi Agent with a bound model needs Pi "
    f"{', '.join(PROVEN_PI_VERSIONS[:-1])} or {PROVEN_PI_VERSIONS[-1]}. "
    f"Run: npm install -g @earendil-works/pi-coding-agent@{PROVEN_PI_VERSIONS[-1]}"
)
OLD_PI_VERSION_TEXT = "MODEL_COMBINATION_UNSUPPORTED: admission/sdk-version"


def _sentence(code: str, phase: str, reason: str) -> str:
    return PI_VERSION_TEXT if reason == "sdk-version" else f"{code}: {phase}/{reason}"


class PiModelBindingError(ValueError):
    permanent_start_failure = True
    start_precondition_failure = True

    def __init__(self, code: str, phase: str, reason: str):
        expected, reasons = MODEL_START_FAILURES[code]
        if phase != expected or reason not in reasons:
            raise ValueError("invalid model launch diagnostic")
        self.code = code
        self.data = {"phase": phase, "reason": reason}
        super().__init__(_sentence(code, phase, reason))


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
                 if detail in (_sentence(code, phase, reason), f"{code}: {phase}/{reason}")), {})


def start_failure(stderr: bytes) -> ValueError | None:
    lines = stderr.splitlines()
    if b"MOBE_PI_START_FAILURE:MODEL_UNAVAILABLE" in lines:
        from ..loader import PiStartPreconditionError
        return PiStartPreconditionError("configured Pi model is unavailable; check the selected provider and model")
    for code, (phase, reasons) in MODEL_START_FAILURES.items():
        if f"MOBE_PI_START_FAILURE:{code}".encode() not in lines:
            continue
        for reason in reasons:
            if f"{phase}/{reason}".encode() in lines:
                return PiModelBindingError(code, phase, reason)
    return None
