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
"""Local HTTP request entry: one explicit config, one daemon, safe unary reads."""

from __future__ import annotations

import signal
import threading
from pathlib import Path

from .catalog import CatalogProblem, build_view
from .config import ConfigFailure, RequestHttpConfig, load_config
from .server import Rebound, RequestHttpServer, StartupRefusal

__all__ = [
    "CatalogProblem",
    "ConfigFailure",
    "Rebound",
    "RequestHttpConfig",
    "RequestHttpServer",
    "StartupRefusal",
    "build_view",
    "load_config",
    "serve",
]


def serve(config_path: Path) -> int:
    """Run the foreground transport until stopped, then drain and clean.

    Only a ``local-operator`` config is served here, with the daemon-backed
    request path.  A ``local-gui`` config is refused (``CONFIG_INVALID``, exit 2):
    the GUI host serves that principal in its own process, so no child process
    of this entry carries it.

    The lifecycle is signal-only: SIGTERM or SIGINT drains and cleans.
    """

    try:
        config = load_config(config_path)
        if config.principal_kind == "local-gui":
            raise ConfigFailure(
                "CONFIG_INVALID",
                "a local-gui config is served by the GUI host, not by this entry",
            )
        return _serve_server(RequestHttpServer(config))
    except ConfigFailure as failure:
        _report(failure.code, failure.message)
        return failure.exit_code
    except StartupRefusal as refusal:
        _report(refusal.code, refusal.message)
        return refusal.exit_code


def _serve_server(server: RequestHttpServer) -> int:
    stop = threading.Event()

    def _request_stop(signum: int, frame: object) -> None:
        stop.set()

    previous: dict[int, object] = {}
    for signum in (signal.SIGTERM, signal.SIGINT):
        previous[signum] = signal.signal(signum, _request_stop)
    try:
        server.start()
        while not stop.wait(0.25):
            pass
    except ConfigFailure as failure:
        _report(failure.code, failure.message)
        return failure.exit_code
    except StartupRefusal as refusal:
        _report(refusal.code, refusal.message)
        return refusal.exit_code
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)  # type: ignore[arg-type]
        server.shutdown()
    return 0


def _report(code: str, message: str) -> None:
    import json
    import sys

    print(json.dumps({"ok": False, "code": code, "message": message}), file=sys.stderr, flush=True)
