# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - Closed model-binding failure vocabulary moved from
#   core/runtime/agent/model_routes/errors into core/runtime/ports/model_provider
#   so harness adapters consume it via the runtime.ports public face.
"""Closed model-start diagnostics survive the existing lifecycle text bridge."""

from mobe.error import codes

__all__ = ["MODEL_BINDING_FAILURES"]

MODEL_BINDING_FAILURES = {
    codes.MODEL_CONFIGURATION_INCOMPLETE: (
        "bind",
        ("destroy-cleanup-pending", "model-not-chosen", "operation-in-progress", "state-unreadable"),
    ),
    codes.MODEL_CONFIGURATION_CONFLICT: (
        "bind",
        ("revision-mismatch", "cell-intent-mismatch"),
    ),
    codes.MODEL_CONFIGURATION_INVALID: ("validate", ("invalid-connection",)),
}
