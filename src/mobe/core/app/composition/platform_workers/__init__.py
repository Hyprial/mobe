"""Process roots of the platform worker children: lark and whatsapp.

Decision block (boundary slice B2, 2026-12-08): a worker child used to start at
``python -m <edge entry module>``, and that entry created its own actor host
custody and imported the daemon's alarm types.  Those are app-layer concerns,
so the process roots moved here: each child module assembles what its edge
entry needs and calls that entry's ``run``.  This ``__init__`` imports neither
child, so importing the package loads no worker.
"""

__all__: list[str] = []
