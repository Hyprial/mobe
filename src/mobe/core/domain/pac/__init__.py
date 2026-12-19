"""PAC v2: the graph file + flag reactor (concept 2026-09-04, slice 1).

Three layers, each owned by exactly one module here:

- **编写** (edit): :mod:`mobe.core.domain.pac.graphs.edits` + :mod:`mobe.core.domain.pac.storage.store` — the SQLite
  graph file (``pac-graph.sqlite3``, five tables per concept §2) and the
  CAS-versioned edit operations with write-time validation.
- **触发** (react): :mod:`mobe.core.domain.pac.graphs.reactor` — notifications as a pure
  function of ``flag_events``.  It never reads reply bodies; the tripwire
  test (:mod:`tests.test_pac_tripwire`) keeps that a gate, not a hope.
- **监控** (project): :mod:`mobe.core.domain.pac.graphs.projection` — read-only subscribers
  that restate the flow from ``flag_events``.

The workflow CLI compiles into this graph engine. Legacy workflow execution
is retired; its database is a sealed archive/write barrier, not an executor.
"""

from __future__ import annotations

from mobe.core.domain.pac.principal import (
    PRINCIPAL_KIND_AGENT as PRINCIPAL_KIND_AGENT,
    PRINCIPAL_KIND_USER as PRINCIPAL_KIND_USER,
    Principal as Principal,
    parse_principal as parse_principal,
    principal_kind as principal_kind,
    principal_matches_local_actor as principal_matches_local_actor,
)
from mobe.error.pac import PacError

__all__ = [
    "PRINCIPAL_KIND_AGENT",
    "PRINCIPAL_KIND_USER",
    "PacError",
    "Principal",
    "parse_principal",
    "principal_kind",
    "principal_matches_local_actor",
]
