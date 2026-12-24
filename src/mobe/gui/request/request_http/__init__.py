# Decision record (file header; no inline comments by repository rule):
# - The GUI session host serves this entry in its own process (owner ruling
#   2026-12-03), so the names it takes from `config`, `server` and `catalog` are on
#   this face. They are plain module-level imports: `server` already imports
#   `catalog`, so importing the package loads the same modules as before.
# - The face has no lazy table (`_EXPORTS` with `__getattr__`). The boundary gate
#   accepts a lazy core face only when its getter calls `import_module` with the
#   table's module name, and the import ratchet refuses that non-literal call; a
#   literal call is accepted only when every row names one module, which the mixed
#   names here do not (coordinator ruling 2026-12-08, report-face-fix.md of the
#   boundary-gui-host line).
# - The `bootstrap.gui` names are not on this face: a module-level import here would
#   load `bootstrap.gui` with every import of the package. The GUI host imports them
#   from `bootstrap.gui` directly.
# - 2026-12-11: this package and `http_contract` moved from `mobe.core.edge.api` to
#   `mobe.gui.request` (owner ruling 2026-12-03 on Q2: into `gui/`, no M1
#   exception). The GUI host now imports `bootstrap.gui` inside the `gui` domain, so
#   the boundary gate no longer asks for those names on a public face.
"""HTTP request dispatch embedded in the GUI host."""

from .catalog import CatalogProblem, build_view
from .config import RequestHttpConfig
from .server import Rebound, RequestHttpServer, StartupRefusal

__all__ = [
    "CatalogProblem",
    "Rebound",
    "RequestHttpConfig",
    "RequestHttpServer",
    "StartupRefusal",
    "build_view",
]
