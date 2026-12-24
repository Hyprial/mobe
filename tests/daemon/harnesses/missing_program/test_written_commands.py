"""The commands the GUI writes are read by the real command line parser as they are meant."""

import shlex

import pytest
import typer

from mobe.cli.commands.agent.runtime.start import start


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
