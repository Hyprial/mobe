"""Daemon application capabilities used by the runtime."""

from ..terminals import terminal_errors

from ..application.model_binding.diagnostics import model_gateway_report

__all__ = ["model_gateway_report", "terminal_errors"]
