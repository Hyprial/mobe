# Decision record (file header; no inline comments by repository rule):
# - Dedicated PAC public face for cross-domain consumers (such as domain/messaging),
#   keeping mobe.core.domain.pac.__init__ import-light so principal-only importers
#   do not pull graph/reactor modules into AST reachability checks.
"""Public PAC graph, expansion, workflow and view contracts."""

from __future__ import annotations

from .contracts.expansion.document import MAX_EXPANSION_TEXT, expansion_digest
from .graphs.authority.expansion import expansion_preview, prepare_expansion
from .graphs.reactor import PacReactor
from .storage.store import PacGraphStore, default_database_path
from .views.context import node_context
from .workflows.expansion.transactions import expansion_deadline_ms
from .workflows.graphs import input_token
from .workflows.outputs import validate_workflow_output_text
from .workflows.runtime.types import WorkflowServiceError

__all__ = [
    "MAX_EXPANSION_TEXT",
    "PacGraphStore",
    "PacReactor",
    "WorkflowServiceError",
    "default_database_path",
    "expansion_deadline_ms",
    "expansion_digest",
    "expansion_preview",
    "input_token",
    "node_context",
    "prepare_expansion",
    "validate_workflow_output_text",
]
