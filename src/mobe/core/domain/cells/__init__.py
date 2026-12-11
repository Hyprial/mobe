"""Generic cell runtime: the OrgFS-layer connection structure (design §2, §9.3).

The package entry stays import-light on purpose: harness and turn code import
``cells.observability`` and must not load OrgFS or the runtime through it.
The public faces are ``cells.model``, ``cells.permissions``, ``cells.codec``
and ``cells.ports``; the runtime lives in ``cells.runtime`` and is composed by
``composition.cells``.
"""

__all__ = ["new_run_ledger", "refuse_legacy_agent_method"]


def refuse_legacy_agent_method(*args, **kwargs):
    from .user_agent.admin import refuse_legacy_agent_method as refuse

    return refuse(*args, **kwargs)


def new_run_ledger():
    from .observability.projection import RunLedger

    return RunLedger()
