"""Explicit public bindings for the biz domain."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mobe.core.domain.pac.routine.templates import BUILTIN_TEMPLATES as BUILTIN_TEMPLATES
    from mobe.core.domain.pac.routine.contracts.schema import RoutineSchemaError as RoutineSchemaError
    from mobe.core.domain.pac.workflow.identity import actor_owner as actor_owner
    from mobe.core.domain.pac.workflow.identity import check_actor_claim as check_actor_claim
    from mobe.core.domain.pac.routine.templates import render_template as render_template
    from mobe.core.domain.pac.workflow.identity import state_dir as state_dir
    from mobe.core.domain.pac.routine.templates import template_text as template_text

_FACADE_EXPORTS = {
    'BUILTIN_TEMPLATES': ('mobe.core.domain.pac.routine.templates', 'BUILTIN_TEMPLATES'),
    'RoutineSchemaError': ('mobe.core.domain.pac.routine.contracts.schema', 'RoutineSchemaError'),
    'actor_owner': ('mobe.core.domain.pac.workflow.identity', 'actor_owner'),
    'check_actor_claim': ('mobe.core.domain.pac.workflow.identity', 'check_actor_claim'),
    'render_template': ('mobe.core.domain.pac.routine.templates', 'render_template'),
    'state_dir': ('mobe.core.domain.pac.workflow.identity', 'state_dir'),
    'template_text': ('mobe.core.domain.pac.routine.templates', 'template_text'),
}


def __getattr__(name: str):
    try:
        module_path, symbol_name = _FACADE_EXPORTS[name]
    except KeyError:
        raise AttributeError(name) from None
    from importlib import import_module

    resolved_module = import_module(module_path)
    export = resolved_module if symbol_name is None else getattr(resolved_module, symbol_name)
    globals()[name] = export
    return export


def __dir__() -> list[str]:
    return sorted(__all__)


__all__ = [
    'BUILTIN_TEMPLATES',
    'RoutineSchemaError',
    'actor_owner',
    'check_actor_claim',
    'render_template',
    'state_dir',
    'template_text',
]
