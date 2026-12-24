"""The commands the GUI writes are read by the real command line parser as they are meant."""

import re
import shlex
import shutil
from types import SimpleNamespace

import pytest
import typer

from mobe.cli.commands.agent.runtime.start import _request_start, start
from mobe.cli.commands.agent.model import configure
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.app.terminals.connector.agy import prepare_agy_member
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


class _Refused(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.data = code, data


def _cli_refusal(member, status):
    """What `mobe agent start` answers when the daemon refuses another model than the saved one."""

    def request(method, params, **_):
        if method == "agent.model.status":
            return status()
        raise _Refused("MODEL_COMBINATION_UNSUPPORTED", "Saved model differs.",
                       {"phase": "admission", "reason": "model-mismatch"})

    services = SimpleNamespace(CliError=_Refused, runtime=SimpleNamespace(request=request))
    params = {"name": "worker", "harness": "pi", "model": "other/model", **({"member": member} if member else {})}
    with pytest.raises(_Refused) as refused:
        _request_start(services, "agent.start", params, ignore_stored_args=False)
    return str(refused.value)


@pytest.mark.parametrize("member", [None, "review"])
def test_the_parser_reads_the_command_that_changes_the_saved_model(member):
    text = _cli_refusal(member, lambda: {
        "binding": {"bindingRevision": 3, "configuration": {"harness": "pi", "model": "group/work"}},
        "cell": {"revision": 7},
    })

    assert text.startswith("Saved model differs. Leave out --model to use the saved model. "), text
    line, = re.findall(r"'(mobe agent [^']+)'", text)
    command = typer.Typer()
    command.command("configure")(configure)
    read = typer.main.get_command(command).make_context("configure", shlex.split(line)[4:]).params
    assert (read["name"], read["harness"], read["model"], read["member"]) == ("worker", "pi", "other/model", member)
    assert (read["binding_revision"], read["cell_revision"]) == (3, 7)
    assert read["operation_id"] and read["connection"] is None


def test_an_unreadable_saved_state_still_says_what_to_do():
    def unreadable():
        raise RuntimeError("no answer")

    text = _cli_refusal("review", unreadable)

    assert "Leave out --model" in text and "'mobe agent model status worker --member review'" in text


@pytest.mark.parametrize("member", [None, "review"])
def test_the_parser_reads_the_commands_for_agy_arguments(monkeypatch, tmp_path, member):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: name)
    spec = HarnessLaunchSpec("agy", "worker", True, member=member, command=("/opt/agy", "--extra"))

    with pytest.raises(ValueError) as refused:
        prepare_agy_member(spec, member=member or "worker", channel=None, context=None,
                           environment={"MOBE_AGENT_DIR": str(tmp_path)}, cwd=tmp_path, session_ref="s",
                           directory=tmp_path / "launch")

    text = str(refused.value)
    assert "install" not in text
    stop, line = re.findall(r"'(mobe agent [^']+)'", text)
    assert stop == "mobe agent stop worker"
    app = typer.Typer()
    app.command("start", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})(start)
    read = typer.main.get_command(app).make_context("start", shlex.split(line)[3:]).params
    assert (read["harness_kind"], read["name"], read["member"]) == ("agy", "worker", member)
    assert text.index("stops every member") < text.index("mobe agent stop") and "new conversation" in text
