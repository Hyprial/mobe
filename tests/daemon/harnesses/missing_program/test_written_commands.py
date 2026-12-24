"""The commands the GUI writes are read by the real command line parser as they are meant."""

import re
import shlex
import shutil

import pytest
import typer

from mobe.cli.commands.agent.runtime.start import start
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec


@pytest.mark.parametrize("line,harness,name,member,cwd", [
    ("claude --name worker", "claude", "worker", None, None),
    ("codex --name worker --member review", "codex", "worker", "review", None),
    ("pi --name worker --cwd '/work/my team'", "pi", "worker", None, "/work/my team"),
    ("agy --name 'a b'\\''s'", "agy", "a b's", None, None),
])
def test_the_parser_reads_the_written_command(line, harness, name, member, cwd):
    app = typer.Typer()
    app.command("start", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})(start)
    context = typer.main.get_command(app).make_context("start", shlex.split(line))
    read = context.params
    assert (read["harness_kind"], read["name"], read["member"]) == (harness, name, member)
    assert (None if read["cwd"] is None else str(read["cwd"])) == cwd
    assert not context.args


def _refusal(monkeypatch, harness, member):
    """The refusal of a member whose saved program of another name is gone, as the harness port gives it."""

    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    client = object.__new__(HarnessPortClient)
    client.member_may_run = lambda spec: False
    spec = HarnessLaunchSpec(harness, "worker", True, member=member, command=("/gone/my-wrapper",))
    with pytest.raises(DaemonRequestError) as refused:
        client.start(spec)
    return str(refused.value)

@pytest.mark.parametrize("harness,member,read_member", [
    ("claude", None, None), ("codex", "worker", None), ("pi", "review", "review"), ("agy", "review", "review"),
])
def test_the_parser_reads_the_command_for_a_saved_program_that_is_gone(
    monkeypatch, harness, member, read_member,
):
    text = _refusal(monkeypatch, harness, member)
    assert "mobe agent stop worker" in text, text
    stop, line = re.findall(r"'(mobe agent [^']+)'", text)
    assert stop == "mobe agent stop worker"
    assert line.startswith("mobe agent start ")
    app = typer.Typer()
    app.command("start", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})(start)
    context = typer.main.get_command(app).make_context("start", shlex.split(line)[3:])
    read = context.params
    assert (read["harness_kind"], read["name"], read["member"]) == (harness, "worker", read_member)
    assert not context.args
    assert text.index("stops every member") < text.index("mobe agent stop") and "new conversation" in text
