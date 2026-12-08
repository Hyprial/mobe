"""The ``mobe mobile`` pairing and device management command family."""

from mobe.cli.commands.common.groups import group

mobile_app = group(
    help="Pair mobile clients and manage mobile device bindings."
)
