"""Decide publication for one Agent in one organization before applying holder rules.

A finished withdrawal is an event. Cancellation schedules recreation on a later
pass, even if the current pass has not reached its ordinary flush yet.
"""

from enum import Enum


class Row(Enum):
    A1 = 0
    B1 = 1
    B2 = 2
    B3 = 3
    B4 = 4
    B5 = 5
    B6 = 6
    B7 = 7
    B8 = 8
    B9 = 9
    B10 = 10
    B11 = 11
    B12 = 12
    B13 = 13


def choose(
    held: bool | None,
    carried: bool | None,
    excluded: bool | None,
    pending: bool,
    old: bool,
    copy: str,
) -> Row:
    if held is None:
        return Row.A1
    if not held:
        return Row.B2
    if carried is not False:
        return Row.B10
    if excluded is None:
        return Row.B1
    if copy == "unreadable":
        return Row.B13
    if pending:
        return Row.B3
    if copy == "unverified":
        return Row.B12 if excluded else Row.B11
    if copy == "finished" and not excluded:
        return Row.B6
    if copy in ("missing", "finished"):
        return Row.B5 if excluded else Row.B8
    if copy != "present":
        raise ValueError(f"unknown publication event {copy!r}")
    if excluded:
        return Row.B4
    return Row.B9 if old else Row.B7
