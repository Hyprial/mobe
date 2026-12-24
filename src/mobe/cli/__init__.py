"""The ``mobe`` command-line shell: commands/ (Typer command families),
runtime/ (the composition root that wires them and binds CliServices) and
inventory.py (the registered command inventory behind ``mobe help``).

Before anything else, the import repairs the Python of a macOS app install.
"""

from .macos_python import ensure_loadable_libraries

__all__ = ["main"]

ensure_loadable_libraries()


def __getattr__(name: str):
    if name != "main":
        raise AttributeError(name)
    from .runtime.entry import main

    return main
