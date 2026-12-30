"""A start in a terminal names a Codex that is too old, and never refuses it (#2930).

``codex`` is a real program here: a small script that answers ``--version`` and records the home it was given. The start
itself is a stand-in, as in ``test_claude_wake_notice.py``. The cases need a script that the system runs by its first
line, so they do not run on Windows.
"""

import os
import shutil
import sys
import time

import pytest

from mobe.core.edge.adapters.harness.codex.interface import version
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.app.terminals import members
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _application
from tests.support.members.model_binding import configure_cells, save_agent_model

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a script with an interpreter line")

NOTICE = (
    "Codex 0.159.0 is too old for a terminal Agent: it may not start, or its state may be shown wrong. "
    "Update to Codex 0.164.0 or newer the way you installed it, for example: npm install -g @openai/codex@latest"
)


@pytest.fixture
def codex(tmp_path):
    def install(body):
        program = tmp_path / "codex"
        program.write_text(f'#!/bin/sh\necho "$1 $CODEX_HOME" >> "{tmp_path}/asked"\n{body}\n', encoding="utf-8")
        program.chmod(0o755)
        return program

    install.asked = lambda: (tmp_path / "asked").read_text().split() if (tmp_path / "asked").exists() else []
    return install


@pytest.fixture
def start(tmp_path_factory, monkeypatch, codex):
    real_which = shutil.which
    app = _application(tmp_path_factory.mktemp("hc"))
    assert configure_cells(app, monkeypatch) is not None

    def run(answer, *, error=None, warnings=()):
        program = codex(answer)
        monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: (
            str(program) if name == "codex" else real_which(name, *args, **kwargs)))

        def launch(method, params, **fence):
            run.launches.append(params)
            if error is not None:
                raise error
            return {"warnings": list(warnings)}

        if app.agents.get("worker") is None:
            app.agents.create("worker")
        app._agent_cell_registrar.settle("worker")
        save_agent_model(app, "worker", "codex")
        monkeypatch.setattr(app, "_ipc_lifecycle_start", launch)
        return METHOD_REGISTRY.invoke(app, "agent.start", {"name": "worker", "harness": "codex"})

    run.app, run.launches = app, []
    try:
        yield run
    finally:
        app._close()
        app._close_home_lease()


@pytest.mark.parametrize("found", ["0.156.0", "0.159.0", "0.163.9", "0.164.0-rc.1", "0.164.0-alpha.12"])
def test_an_older_codex_is_named_with_the_version_and_the_command(codex, found):
    assert version.old_codex_notice((str(codex(f"echo codex-cli {found}")),)) == NOTICE.replace("0.159.0", found)


@pytest.mark.parametrize("body", [
    "echo codex-cli 0.164.0", "echo codex-cli 0.164.1-alpha.2", "echo codex-cli 0.1000.0", "echo codex-cli 1.0.0",
    "echo codex-cli 0.164.0+build.1", "echo unknown", "echo 0.159.0", "true", "echo codex-cli 0.159.0; exit 3",
])
def test_a_new_enough_or_unreadable_version_says_nothing(codex, body):
    assert version.old_codex_notice((str(codex(body)),)) is None


def test_a_missing_or_slow_program_says_nothing(codex, monkeypatch, tmp_path):
    assert version.old_codex_notice((str(tmp_path / "missing"),)) is None
    monkeypatch.setattr(version, "_ANSWER_SECONDS", 0.2)
    assert version.old_codex_notice((str(codex("exec sleep 5")),)) is None


def _ends(pid):
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("body", ["sleep 60", "while :; do echo codex-cli 0.159.0; done"])
def test_a_slow_or_endless_answer_ends_the_child_of_the_program_too(codex, monkeypatch, tmp_path, body):
    monkeypatch.setattr(version, "_ANSWER_SECONDS", 1)
    program = codex(f'sh -c \'echo $$ > "{tmp_path}/child"; {body}\' &\nwait')
    assert version.old_codex_notice((str(program),)) is None
    assert _ends(int((tmp_path / "child").read_text()))


@pytest.mark.parametrize("error", [PermissionError, ProcessLookupError, OSError])
def test_a_start_goes_on_when_the_slow_program_cannot_be_ended(start, monkeypatch, error):
    ended = []

    def refuse(process, group, **timeouts):
        process.kill()
        process.wait()
        ended.append(group)
        raise error("cannot end it")

    monkeypatch.setattr(version, "_ANSWER_SECONDS", 0.2)
    monkeypatch.setattr(version, "terminate_process_tree", refuse)
    result = start("exec sleep 5")
    assert result["ok"] and "warnings" not in result and len(ended) == 1


def test_the_question_does_not_use_the_home_of_the_user(codex, monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "own"))
    version.old_codex_notice((str(codex("echo codex-cli 0.159.0")),))
    argument, home = codex.asked()
    assert argument == "--version" and home != str(tmp_path / "own") and not os.path.exists(home)


def test_a_start_goes_on_and_names_the_old_codex_after_other_warnings(start):
    result = start("echo codex-cli 0.159.0", warnings=("another warning",))
    assert result["ok"] and result["warnings"] == ["another warning", NOTICE]


def test_a_failed_start_keeps_its_error_and_names_the_old_codex(start):
    with pytest.raises(DaemonRequestError) as caught:
        start("echo codex-cli 0.159.0", error=DaemonRequestError("DOMAIN_COMMAND_TIMEOUT", "did not complete", {"lastError": "x"}))
    assert (caught.value.code, str(caught.value), caught.value.data) == (
        "DOMAIN_COMMAND_TIMEOUT", f"did not complete {NOTICE}", {"lastError": "x"})


def test_a_member_with_its_own_program_is_asked_about_that_one(start, tmp_path):
    own = tmp_path / "own-codex"
    own.write_text("#!/bin/sh\necho codex-cli 0.159.0\n", encoding="utf-8")
    own.chmod(0o755)
    start.app.desired_state.upsert_harness(HarnessLaunchSpec(
        "codex", start.app.agents.create("worker").actor, False, cwd=str(tmp_path), command=(str(own),), status="stopped"))
    assert start("echo codex-cli 0.178.0")["warnings"] == [NOTICE]
    assert start.launches[0]["command"] == [str(own)]


@pytest.mark.parametrize("failed", [False, True])
def test_a_start_that_brings_a_member_back_names_the_old_codex(start, codex, monkeypatch, failed):
    row = HarnessLaunchSpec("codex", "worker", False, command=(str(codex("echo codex-cli 0.159.0")),))
    monkeypatch.setattr(members, "restore_by_hand", lambda *args: (row, None))
    monkeypatch.setattr(members, "start_failed", lambda *args: failed)
    monkeypatch.setattr(members, "started_member_refs", lambda *args: {})
    monkeypatch.setattr(start.app, "_observe_start_readiness", lambda *args, **kwargs: not failed)
    if failed:
        with pytest.raises(DaemonRequestError, match="ended at once") as caught:
            start("echo codex-cli 0.159.0")
        assert str(caught.value).endswith(NOTICE)
    else:
        assert start("echo codex-cli 0.159.0")["warnings"] == [NOTICE]
    assert start.launches == []


def test_a_new_enough_codex_adds_nothing(start):
    assert "warnings" not in start("echo codex-cli 0.164.0")
