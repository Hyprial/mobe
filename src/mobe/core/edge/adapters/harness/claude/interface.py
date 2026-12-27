"""Public launch contract for the Claude terminal adapter."""

from .terminal import PreparedClaudeTerminal, prepare_claude_terminal

from .gateway import answer_first_run, gateway_environment

__all__ = ["answer_first_run", "gateway_environment", "PreparedClaudeTerminal", "prepare_claude_terminal"]
