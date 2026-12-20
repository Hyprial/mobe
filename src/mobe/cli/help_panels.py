"""Top-level ``mobe --help``: three groups and one plain sentence per command.

Decision d-cli-first-run (#1461, owner 2026-12-20, option A for #1454 F7): the
root help groups commands into "Getting started", "Everyday" and "Advanced",
and each listing line is one user-facing sentence.  Only the listing changes:
the line is Click's ``short_help``, so a command's own ``--help`` keeps its full
docstring, and no command is added, removed or renamed.  Every visible
top-level command must appear here exactly once; the presentation test fails
when a new one is registered without a group.
"""

from __future__ import annotations

from typing import Final

import typer

GETTING_STARTED: Final = "Getting started"
EVERYDAY: Final = "Everyday"
ADVANCED: Final = "Advanced"

TOP_LEVEL_HELP: Final[dict[str, tuple[str, str]]] = {
    "init": (GETTING_STARTED, "Set up mobe on this machine and start its daemon."),
    "login": (GETTING_STARTED, "Sign in to your mobe account on this machine."),
    "gui": (GETTING_STARTED, "Open mobe in your browser (keep this terminal open)."),
    "doctor": (GETTING_STARTED, "Check that mobe is healthy and show how to fix problems."),
    "version": (GETTING_STARTED, "Show the installed version and update track."),
    "message": (EVERYDAY, "Send, read and follow messages."),
    "agent": (EVERYDAY, "Create and manage the agents on this machine."),
    "provider": (EVERYDAY, "Manage model service accounts and keys."),
    "adapter": (EVERYDAY, "Connect external platforms such as Lark."),
    "config": (EVERYDAY, "Read and change mobe settings."),
    "log": (EVERYDAY, "Search the daemon, adapter and worker logs."),
    "daemon": (EVERYDAY, "Start, stop, upgrade and inspect the mobe daemon."),
    "org": (ADVANCED, "Manage organizations and their members."),
    "profile": (ADVANCED, "Switch between separate mobe homes."),
    "host": (ADVANCED, "Find other machines on your network."),
    "workflow": (ADVANCED, "Plan and run multi-step work with managed workers."),
    "routine": (ADVANCED, "Run work on a schedule."),
    "user": (ADVANCED, "Keep the local list of people: members and guests."),
    "mobile": (ADVANCED, "Pair phones and manage mobile devices."),
    "socialware": (ADVANCED, "Install and manage socialware apps (coming soon)."),
    "logout": (ADVANCED, "Sign out on this machine; machine and agent keys stay."),
    "help": (ADVANCED, "List every command, including internal ones."),
}


def _name(info: object) -> str | None:
    name = getattr(info, "name", None)
    if isinstance(name, str):
        return name
    callback = getattr(info, "callback", None)
    if isinstance(info, typer.models.CommandInfo) and callback is not None:
        return callback.__name__.replace("_", "-")
    return None


def _order(info: object) -> int:
    order = list(TOP_LEVEL_HELP)
    name = _name(info)
    return order.index(name) if name in TOP_LEVEL_HELP else len(order)


def apply_top_level_help(app: typer.Typer) -> None:
    """Set each top-level command's group and listing sentence, in table order.

    Rich lists groups in the order their first command appears, and Typer
    lists plain commands before command groups, so both lists are sorted by
    this table (a stable sort keeps unlisted entries in registration order).
    """

    app.registered_commands.sort(key=_order)
    app.registered_groups.sort(key=_order)
    for info in (*app.registered_commands, *app.registered_groups):
        name = _name(info)
        if name in TOP_LEVEL_HELP:
            panel, sentence = TOP_LEVEL_HELP[name]
            info.rich_help_panel = panel
            info.short_help = sentence
