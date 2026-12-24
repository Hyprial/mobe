"""Pure terminal stop-reason classification; not wired into daemon behavior."""

from .classifier import ReasonResult, classify_reason


__all__ = ["ReasonResult", "classify_reason"]
