"""Decisions for one Agent cell in one organization.

The caller resolves pending local retirement into membership before deciding.
Written and edit describe flush events for a cell shared across spaces.
"""

from enum import Enum

from .wait import ConflictWait


class Action(Enum):
    A1_DEFER = 1
    A2_EMPTY = 2
    A3_READ = 3
    A4_MERGE = 4
    A5_CREATE = 5
    A6_ADOPT = 6
    A7_REBUILD = 7
    A8_RETIRED = 8
    A9_MATCH = 9
    A10_CORRECT = 10
    A11_WAIT = 11
    A12_WRITTEN = 12
    A13_KEEP_EDIT = 13
    A14_RETRY = 14
    A15_REPAIR = 15
    A16_IGNORE = 16
    A17_MIGRATE = 17


def decide(held: bool | None, local: str, copy: str, waiting: bool) -> Action:
    """Choose the single applicable row without consulting storage or time."""
    if held is None:
        return Action.A1_DEFER
    if copy == "old":
        return Action.A17_MIGRATE
    if not held:
        if copy == "unverified":
            return Action.A16_IGNORE
        if local != "none":
            return Action.A4_MERGE
        if copy in ("none", "unreadable"):
            return Action.A2_EMPTY
        return Action.A3_READ
    if copy == "unreadable":
        return Action.A14_RETRY
    if copy == "unverified":
        return Action.A15_REPAIR
    if local == "none":
        if copy in ("none", "retired"):
            return Action.A5_CREATE
        return Action.A6_ADOPT
    if copy == "none":
        if local.startswith("retired"):
            return Action.A8_RETIRED
        return Action.A7_REBUILD
    if copy == "written":
        return Action.A12_WRITTEN
    if copy == "edit" and waiting:
        return Action.A13_KEEP_EDIT
    if copy in ("live", "same", "time"):
        return Action.A9_MATCH
    if copy in ("diff", "retired"):
        if waiting:
            return Action.A11_WAIT
        return Action.A10_CORRECT
    raise ValueError(f"unknown Agent copy state {copy!r}")


__all__ = ["Action", "ConflictWait", "decide"]
