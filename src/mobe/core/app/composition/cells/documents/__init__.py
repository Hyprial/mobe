"""The path owner's care for its cell documents in OrgFS."""

from mobe.core.app.composition.cells.documents.authority import sole_authority
from mobe.core.app.composition.cells.documents.repair import CellDocuments

__all__ = ["CellDocuments", "sole_authority"]
