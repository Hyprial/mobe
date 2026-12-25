"""``mobe org fs space join`` shows the commands that open a space of an organization."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common.support import CliError
from mobe.cli.runtime.entry import app
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import org_join_message
from mobe.kernel import ipc_errors



@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("json_output", [True, False])
def test_a_refused_join_names_the_next_commands(monkeypatch, tmp_path: Path, known: bool, json_output: bool) -> None:
    directory, acl = str(uuid4()), str(uuid4())
    message = org_join_message(tmp_path, acl, f"group-{directory if known else 'acme'}-acl")
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))

    def refuse(method, params=None, **_kwargs):
        assert (method, params) == ("orgfs.join", {"spaceId": acl})
        raise CliError(ipc_errors.INVALID_ARGUMENT, message)

    monkeypatch.setattr("mobe.cli.commands.common.support._daemon_request", refuse)

    result = CliRunner().invoke(app, ["org", "fs", "space", "join", acl, *(["--json"] if json_output else [])])

    assert result.exit_code == 1
    shown = json.loads(result.stdout)["error"] if json_output else " ".join(result.output.split())
    assert "mobe org join <invitation link>" in shown and "用邀请链接加入" in shown
    first, second = (f"mobe org fs space join {space}" for space in (directory, acl))
    if known:
        assert 0 <= shown.index(first) < shown.index(second)
    else:
        assert "mobe org fs space join" not in shown
