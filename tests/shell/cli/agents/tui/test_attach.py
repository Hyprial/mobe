"""Exercise the operator command through the installed CLI composition."""

import json
from contextlib import nullcontext

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.services import get_services


@pytest.fixture
def requests(monkeypatch):
    monkeypatch.setattr(get_services(), "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(support, "worker_session_binding", lambda: None)
    calls = []

    def bind(replies):
        results = iter(replies)

        def request(method, params, **kwargs):
            calls.append((method, dict(params), kwargs))
            return next(results)

        monkeypatch.setattr(support, "_daemon_request", request)
        return calls

    return bind


@pytest.mark.parametrize('harness', ['claude', 'pi', 'codex'])
def test_interactive_start_without_terminal_returns_reconnect(requests, tmp_path, harness):
    calls = requests([{"ok": True, "launchId": "launch"}])
    result = CliRunner().invoke(
        app,
        [
            "agent",
            "start",
            harness,
            "--name",
            "worker",
            "--member",
            "reviewer",
            "--cwd",
            str(tmp_path),
            "--resume",
            "session",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert [method for method, _, _ in calls] == ["agent.start"]
    assert calls[0][1] == {
        "name": "worker",
        "member": "reviewer",
        "harness": harness,
        "cwd": str(tmp_path),
        "sessionRef": "session",
    }
    body = json.loads(result.stdout)
    assert (
        body["launchId"] == "launch"
        and body["attachCommand"] == "mobe agent tui attach worker --member reviewer"
    )


def test_redirected_codex_start_prints_reconnect_without_opening_viewer(requests):
    calls = requests([{'launchId': 'x'}])
    result = CliRunner().invoke(app, ['agent', 'start', 'codex', '--name', 'worker', '--member', 'reviewer'])
    assert result.exit_code == 0, result.output
    assert [method for method, _, _ in calls] == ['agent.start']
    assert 'mobe agent tui attach worker --member reviewer' in result.stdout


@pytest.mark.parametrize('extra', [['--detach'], ['--json']])
def test_start_can_stay_out_of_the_screen(requests, extra, monkeypatch):
    from mobe.cli.commands.agent import tui

    calls = requests([{'launchId': 'x'}])
    monkeypatch.setattr(tui, 'operator_tty', lambda quiet: nullcontext(None if quiet else 7))
    monkeypatch.setattr(tui, 'follow_terminal', lambda *args, **kwargs: pytest.fail('the screen was entered'))
    result = CliRunner().invoke(app, ['agent', 'start', 'codex', '--name', 'worker', *extra])
    assert result.exit_code == 0, result.output
    assert [method for method, _, _ in calls] == ['agent.start'] and 'detach' not in calls[0][1]
    assert 'mobe agent tui attach worker' in result.output


@pytest.mark.parametrize('harness', ['jev', 'agy'])
def test_harness_without_a_screen_is_left_to_the_daemon(requests, harness):
    calls = requests([{'ok': True}])
    result = CliRunner().invoke(app, ['agent', 'start', harness, '--name', 'worker', '--json'])
    assert result.exit_code == 0, result.output
    assert [(method, params) for method, params, _ in calls] == [('agent.start', {'name': 'worker', 'harness': harness})]
    assert 'attachCommand' not in json.loads(result.stdout)


@pytest.mark.parametrize('option', ['--headless', '--replace-interactive'])
@pytest.mark.parametrize('argv', [['codex', '{gone}'], ['codex', '--', '{gone}'], ['--tier', 'fast', '{gone}'], ['{gone}']])
def test_removed_option_is_unknown_and_says_what_to_do(requests, argv, option):
    calls = requests([])
    given = [option if item == '{gone}' else item for item in argv]
    result = CliRunner().invoke(app, ['agent', 'start', '--name', 'worker', '--json', *given])
    body = json.loads(result.stdout)
    assert result.exit_code == 1 and body['code'] == 'INVALID_ARGUMENT'
    assert f'Unknown option {option}' in result.stdout and '--detach' in result.stdout
    assert not calls


def test_a_screen_that_cannot_open_still_says_the_agent_started(requests, monkeypatch):
    from mobe.cli.commands.agent import tui

    calls = requests([{'launchId': 'x'}])
    monkeypatch.setattr(tui, 'operator_tty', lambda quiet: nullcontext(None if quiet else 7))

    def broken(*args, **kwargs):
        raise OSError('viewer refused.')

    monkeypatch.setattr(tui, 'follow_terminal', broken)
    result = CliRunner().invoke(app, ['agent', 'start', 'codex', '--name', 'worker'])
    assert result.exit_code == 0, result.output
    assert [method for method, _, _ in calls] == ['agent.start']
    assert 'The Agent has started' in result.stderr and 'viewer refused.' in result.stderr
    assert 'mobe agent tui attach worker' in result.stdout


@pytest.mark.parametrize("args", [["--effort", "high"], ["--permission-mode", "plan"]])
def test_interactive_start_transmits_explicit_harness_args(requests, args):
    calls = requests([{"ok": True}])
    result = CliRunner().invoke(app, ["agent", "start", "claude", "--name", "worker", "--json", "--", *args])
    assert result.exit_code == 0, result.output
    assert calls[0][0] == "agent.start" and calls[0][1]["args"] == args


def test_pi_resume_forwards_approval_and_session_ref_to_daemon(requests):
    calls = requests([{'ok': True, 'sessionRef': 'retained'}])
    result = CliRunner().invoke(app, ['agent', 'start', 'pi', '--name', 'worker', '--resume', 'retained',
                                      '--provider', 'openai', '--model', 'gpt-4o-mini', '--json', '--', '--approve'])
    assert result.exit_code == 0, result.output
    assert [(method, params) for method, params, _ in calls] == [('agent.start', {
        'name': 'worker', 'harness': 'pi', 'sessionRef': 'retained',
        'provider': 'openai', 'model': 'gpt-4o-mini', 'args': ['--approve'],
    })]


def test_codex_start_sends_explicit_selection_and_merge_policy_once(requests):
    calls = requests([{"launchId": "x"}])
    result = CliRunner().invoke(app, [
        "agent", "start", "codex", "--name", "worker", "--member", "reviewer", "--nickname", "Review",
        "--provider", "openai", "--model", "gpt-4o", "--effort", "high", "--ignore-stored-args",
        "--json", "--", "-a", "on-request", "--sandbox", "read-only",
    ])
    assert result.exit_code == 0, result.output
    assert [(method, params) for method, params, _ in calls] == [("agent.start", {
        "name": "worker", "member": "reviewer", "nickname": "Review", "harness": "codex",
        "provider": "openai", "model": "gpt-4o", "effort": "high", "ignoreStoredHarnessArgs": True,
        "args": ["-a", "on-request", "--sandbox", "read-only"],
    })]


@pytest.mark.parametrize("args", [["-a", "never"], ["--ask-for-approval=never"], ["--yolo"],
                                  ["--dangerously-bypass-approvals-and-sandbox"], ["--remote=unix://other"]])
def test_interactive_codex_refuses_unsafe_or_owned_args_before_start(requests, args):
    calls = requests([])
    result = CliRunner().invoke(app, ["agent", "start", "codex", "--name", "worker", "--json", "--", *args])
    assert result.exit_code == 1 and json.loads(result.stdout)["code"] == "INVALID_ARGUMENT"
    assert not calls


@pytest.mark.parametrize('carry_env', [True, False])
def test_codex_plugin_preflight_is_session_scoped(requests, tmp_path, monkeypatch, carry_env):
    from mobe.core.app.plugins import manifest_path

    monkeypatch.setattr(get_services(), '_mobe_home', lambda: tmp_path)
    path = manifest_path(tmp_path)
    path.parent.mkdir()
    skill = tmp_path / 'skill'
    skill.mkdir()
    server = {'command': 'tool', **({'env': {'EXAMPLE': 'private-canary'}} if carry_env else {})}
    path.write_text(json.dumps({'version': 1, 'plugins': [
        {'name': 'tool', 'kind': 'mcp', 'server': server},
        {'name': 'skill', 'kind': 'skill', 'path': str(skill)},
    ]}))
    calls = requests([{'ok': True}])
    result = CliRunner().invoke(app, ['agent', 'start', 'codex', '--name', 'worker', '--json'])
    assert 'private-canary' not in result.output
    payload = json.loads(result.stdout)
    if carry_env:
        assert result.exit_code == 1 and payload['code'] == 'INVALID_ARGUMENT', result.output
        assert not calls
    else:
        assert result.exit_code == 0, result.output
        assert [m for m, _, _ in calls] == ['agent.start']
        assert 'args' not in calls[0][1]
        assert payload['warnings'][0]['data']['plugin'] == 'skill'


def test_explicit_non_tty_reports_query_and_reconnect(requests):
    calls = requests([{"state": "attach", "terminal": "first"}])
    result = CliRunner().invoke(app, ["agent", "tui", "attach", "worker", "--json"])
    assert result.exit_code == 0, result.output
    assert len(calls) == 1 and "tty_fd" not in calls[0][2]
    assert json.loads(result.stdout)["attachCommand"] == "mobe agent tui attach worker"


def test_follow_only_new_terminal_after_pending(requests, monkeypatch):
    from mobe.cli.commands.agent import tui

    monkeypatch.setattr(tui, "operator_tty", lambda json_output: nullcontext(42))
    monkeypatch.setattr("mobe.cli.runtime.terminal._POLL_INTERVAL", 0)
    calls = requests(
        [
            {"state": "pending"},
            {"state": "attach", "terminal": "first"},
            {"state": "attach", "terminal": "second"},
            {"state": "attach", "terminal": "second"},
        ]
    )
    result = CliRunner().invoke(
        app, ["agent", "tui", "attach", "worker", "--member", "m"]
    )
    assert result.exit_code == 0, result.output
    assert [p.get("previousTerminal") for _, p, _ in calls] == [
        None,
        None,
        "first",
        "second",
    ]
    assert all(p["member"] == "m" and kw["tty_fd"] == 42 for _, p, kw in calls)


@pytest.mark.parametrize('harness', ['claude', 'pi', 'codex'])
def test_interactive_start_enters_attach_and_stops_on_ended(
    requests, tmp_path, monkeypatch, harness
):
    from mobe.cli.commands.agent import tui

    monkeypatch.setattr(tui, "operator_tty", lambda json_output: nullcontext(42))
    calls = requests(
        [
            {"launchId": "x"},
            {"state": "attach", "terminal": "first"},
            {"state": "ended"},
        ]
    )
    result = CliRunner().invoke(
        app, ["agent", "start", harness, "--name", "worker", "--cwd", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert [m for m, _, _ in calls] == [
        "agent.start",
        "agent.tui.attach",
        "agent.tui.attach",
    ]
    assert (
        calls[-1][1]["previousTerminal"] == "first"
        and "mobe agent start" in result.stdout
    )


def test_worker_binding_refused_before_request(requests, monkeypatch):
    monkeypatch.setattr(support, "worker_session_binding", lambda: ("agent", "session"))
    calls = requests([])
    result = CliRunner().invoke(app, ["agent", "tui", "attach", "worker", "--json"])
    assert (
        result.exit_code == 1
        and json.loads(result.stdout)["code"] == "CALLER_NOT_AUTHORIZED"
    )
    assert not calls


def test_pending_is_bounded(requests, monkeypatch):
    from mobe.cli.commands.agent import tui

    monkeypatch.setattr(tui, "operator_tty", lambda json_output: nullcontext(42))
    monkeypatch.setattr("mobe.cli.runtime.terminal._POLL_INTERVAL", 0)
    calls = requests([{"state": "pending"}] * 100)
    result = CliRunner().invoke(app, ["agent", "tui", "attach", "worker"])
    assert result.exit_code == 0, result.output
    assert 1 < len(calls) < 100 and "mobe agent tui attach worker" in result.stdout
