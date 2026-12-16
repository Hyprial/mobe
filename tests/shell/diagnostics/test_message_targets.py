"""Public columns of the message targets table."""

from mobe.cli.commands.message.observe.targets import _render_targets


def test_targets_table_shows_only_address_kind_and_status() -> None:
    uri = "agent:alice:node:worker"
    table = _render_targets([{"targetUri": uri, "targetKind": "agent", "status": "online"}])
    _, header, row = table.splitlines()
    assert header.split() == ["TARGET", "KIND", "STATUS"]
    assert row.split() == [uri, "agent", "online"]
