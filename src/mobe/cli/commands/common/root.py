"""The root Typer application object for the mobe CLI.

Kept in its own module so command-family modules can decorate against it
without importing the composition root (``mobe.cli``).

A leading ``--version`` or ``-V`` is rewritten to the ``version`` command
before Click parses the root, so ``mobe --version [--json]`` prints exactly
what ``mobe version [--json]`` prints and never starts the daemon (#1452,
owner ruling 2026-12-20).  Only the first token is rewritten: a later
``-V`` still belongs to the subcommand that receives it.
"""
from __future__ import annotations

from mobe.cli.commands.common.groups import group
from mobe.cli.runtime.legacy_paths import MovedPathGroup

VERSION_FLAGS = ("--version", "-V")


class RootGroup(MovedPathGroup):
    """The root group: moved paths fail loud and the version flag is a command."""

    def parse_args(self, ctx, args):  # type: ignore[override]
        if args and args[0] in VERSION_FLAGS:
            args = ["version", *args[1:]]
        return super().parse_args(ctx, args)


app = group(
    add_completion=False,
    cls=RootGroup,
    help="mobe command line interface. `mobe --version` (or -V) is `mobe version`.",
    rich_markup_mode="rich",
)
