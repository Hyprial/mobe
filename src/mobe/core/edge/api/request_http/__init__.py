# Decision record (file header; no inline comments by repository rule):
# - The GUI session host serves this entry in its own process (owner ruling
#   2026-12-03), so the names it takes are on this face. `Rebound`, `CatalogProblem`,
#   `build_view` and the `bootstrap.gui` names are forwarded lazily through `_EXPORTS`
#   and `__getattr__`: importing the package loads the same modules as before, and
#   `bootstrap.gui` loads only when one of its names is first used.
# - `serve` is defined here and is not in `__all__`. The boundary gate requires every
#   `__all__` name of a core face to be in `_EXPORTS`, and an `_EXPORTS` row that names
#   this module itself does not resolve (the gate reports the export as unresolved). Its
#   callers are this package's `__main__` and tests; both import it by name.
"""Local HTTP request entry: one explicit config, one daemon, safe unary reads."""

from __future__ import annotations

import signal
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .config import ConfigFailure, RequestHttpConfig, load_config
from .server import RequestHttpServer, StartupRefusal

if TYPE_CHECKING:
    from .bootstrap.gui import LiveHost as LiveHost
    from .bootstrap.gui import local_gui_config as local_gui_config
    from .bootstrap.gui import open_gui_host as open_gui_host
    from .bootstrap.gui import watch_principal as watch_principal
    from .catalog import CatalogProblem as CatalogProblem
    from .catalog import build_view as build_view
    from .server import Rebound as Rebound

_EXPORTS = {
    "ConfigFailure": ("mobe.core.edge.api.request_http.config", "ConfigFailure"),
    "RequestHttpConfig": ("mobe.core.edge.api.request_http.config", "RequestHttpConfig"),
    "load_config": ("mobe.core.edge.api.request_http.config", "load_config"),
    "RequestHttpServer": ("mobe.core.edge.api.request_http.server", "RequestHttpServer"),
    "StartupRefusal": ("mobe.core.edge.api.request_http.server", "StartupRefusal"),
    "Rebound": ("mobe.core.edge.api.request_http.server", "Rebound"),
    "CatalogProblem": ("mobe.core.edge.api.request_http.catalog", "CatalogProblem"),
    "build_view": ("mobe.core.edge.api.request_http.catalog", "build_view"),
    "LiveHost": ("mobe.core.edge.api.request_http.bootstrap.gui", "LiveHost"),
    "local_gui_config": ("mobe.core.edge.api.request_http.bootstrap.gui", "local_gui_config"),
    "open_gui_host": ("mobe.core.edge.api.request_http.bootstrap.gui", "open_gui_host"),
    "watch_principal": ("mobe.core.edge.api.request_http.bootstrap.gui", "watch_principal"),
}

__all__ = [
    "CatalogProblem",
    "ConfigFailure",
    "LiveHost",
    "Rebound",
    "RequestHttpConfig",
    "RequestHttpServer",
    "StartupRefusal",
    "build_view",
    "load_config",
    "local_gui_config",
    "open_gui_host",
    "watch_principal",
]


def __getattr__(name: str):
    try:
        module, symbol = _EXPORTS[name]
    except KeyError:
        raise AttributeError(name) from None
    from importlib import import_module

    value = getattr(import_module(module), symbol)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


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
