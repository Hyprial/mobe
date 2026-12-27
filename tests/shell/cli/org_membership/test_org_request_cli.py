"""CLI contract tests for P2 one-step ``org.request``, ``org.address`` and ``org.request_policy.set``."""

from __future__ import annotations

import json
import sys
import webbrowser
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner, _NamedTextIOWrapper

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
from mobe.cli.commands.common.services import get_services as _cli_get_services
from mobe.cli.commands.org import commands as _org_cli
from mobe.cli.commands.org.member import commands as _member_commands
import mobe.cli.runtime.entry  # noqa: F401
from mobe.error import codes
from mobe.kernel import ipc_errors
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.core.app.configuration.network_profile import NetworkProfile


ADDRESS_V2 = (
    "mobe-org:v2:eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEiLCJpc3N1ZXIiOiJodHRwczovL2lzc3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJhYmNkZWZnaGlqa2xtbm9wcXJzdHV2Iiwib3JnSWQiOiIxMjM0NTY3OC0xMjM0LTQyMzQtODIzNC0xMjM0NTY3ODlhYmMifQ"
)


def _isolated_env(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    return home


def test_org_address_calls_daemon_and_renders_shareable_address(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls: list[tuple[str, object]] = []
    address = ADDRESS_V2

    def request(method, params=None, **_kwargs):
        calls.append((method, params))
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {
            "org": "group-acme",
            "address": address,
            "issuer": "https://issuer.example.invalid",
            "mailboxId": "mailbox-example",
            "authorityServerPublic": "nodekey:" + "ab" * 32,
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    for arg in ("acme", "group-acme"):
        result = CliRunner().invoke(_cli_root_app, ["org", "address", arg, "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        assert payload["org"] == "group-acme"
        assert payload["address"] == address
        assert payload["issuer"] == "https://issuer.example.invalid"
        assert payload["mailboxId"] == "mailbox-example"
        assert payload["authorityServerPublic"] == "nodekey:" + "ab" * 32
    assert calls == [
        ("org.resolve", {"org": "acme"}),
        ("org.address", {"org": "group-acme"}),
        ("org.resolve", {"org": "group-acme"}),
        ("org.address", {"org": "group-acme"}),
    ]

    human = CliRunner().invoke(_cli_root_app, ["org", "address", "acme"])
    assert human.exit_code == 0, human.output
    assert address in human.stdout
    assert human.stdout.strip() == address
    assert "私发，勿贴群" not in human.stdout
    assert address not in (human.stderr or "")


def test_org_address_human_without_command_prints_only_address(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    address = "opaque-daemon-address-without-command"

    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        assert method == "org.address"
        assert params == {"org": "group-acme"}
        return {"org": "group-acme", "address": address}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    human = CliRunner().invoke(_cli_root_app, ["org", "address", "acme"])
    assert human.exit_code == 0, human.output
    assert human.stdout.strip() == address
    assert "私发，勿贴群" not in human.stdout


def test_org_address_preserves_selector_errors_and_rejects_bad_daemon_response(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls: list[str] = []

    def request(method, params=None, **_kwargs):
        calls.append(method)
        if method == "org.resolve":
            if params["org"] == "missing":
                raise _cli_get_services().CliError(
                    "INVALID_ARGUMENT", "organization selector did not match"
                )
            return {"org": "group-acme"}
        return {"org": "group-acme"}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    invalid = CliRunner().invoke(
        _cli_root_app, ["org", "address", "missing", "--json"]
    )
    assert invalid.exit_code == 1
    assert json.loads(invalid.stdout)["code"] == "INVALID_ARGUMENT"
    assert calls == ["org.resolve"]

    calls.clear()
    bad_response = CliRunner().invoke(
        _cli_root_app, ["org", "address", "acme", "--json"]
    )
    assert bad_response.exit_code == 1
    assert json.loads(bad_response.stdout)["code"] == "INVALID_RESPONSE"
    assert calls == ["org.resolve", "org.address"]


def test_org_request_joins_in_one_step_and_reuses_org_join_result(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls: list[dict[str, object]] = []
    join_result = {
        "org": "group-acme",
        "spaceId": "space-1",
        "steps": [{"kind": "join-org", "ok": True, "detail": "joined the organization spaces"}],
    }

    def request(method, params=None, **kwargs):
        assert kwargs["timeout"] == 120.0
        calls.append({"method": method, "params": params})
        return dict(join_result)

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    addresses = [
        ADDRESS_V2,
        "raw-unparsed-address-without-client-routing",
    ]
    for address in addresses:
        result = CliRunner().invoke(
            _cli_root_app, ["org", "request", address, "--json"]
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {"ok": True, **join_result}
        progress_event = json.loads(result.stderr.strip())
        assert progress_event["event"] == "org-request"
        assert "105s" in progress_event["detail"]

    assert calls == [
        {"method": "org.request", "params": {"address": address}}
        for address in addresses
    ]

    join_human = CliRunner().invoke(_cli_root_app, ["org", "join", "v3.payload"])
    req_human = CliRunner().invoke(_cli_root_app, ["org", "request", addresses[0]])
    assert join_human.exit_code == 0, join_human.output
    assert req_human.exit_code == 0, req_human.output
    assert req_human.stdout == join_human.stdout
    for result in (join_human, req_human):
        assert "mobe org list" in result.stderr
        assert "active" in result.stderr
        assert "partial" in result.stderr
    assert [call["method"] for call in calls[2:]] == ["org.join", "org.request"]


def test_org_join_explains_conflict_without_remapping_org_request(monkeypatch, tmp_path: Path) -> None:
    _isolated_env(monkeypatch, tmp_path)
    original = 'Tailnet membership command failed.'
    data = {'detail': 'test'}

    def request(method, params=None, **_kwargs):
        raise _cli_support.CliError('MEMBER_CONFLICT', original, data)

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    for subcommand, link in [('join', 'v3.payload'), ('request', ADDRESS_V2)]:
        result = CliRunner().invoke(_cli_root_app, ['org', subcommand, link, '--json'])
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert (payload['ok'], payload['code'], payload['data']) == (False, 'MEMBER_CONFLICT', data)
        if subcommand == 'join':
            assert 'account or device conflicts with a membership record' in payload['error']
            assert 'Check the original account and contact the organization owner.' in payload['error']
        else:
            assert payload['error'] == original


def test_org_join_asks_for_a_new_invitation_when_withdrawn(monkeypatch, tmp_path: Path) -> None:
    _isolated_env(monkeypatch, tmp_path)

    def request(method, params=None, **_kwargs):
        raise _cli_support.CliError('INVITE_WITHDRAWN', 'Tailnet membership command failed.')

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', 'v3.payload', '--json'])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert (payload['ok'], payload['code']) == (False, 'INVITE_WITHDRAWN')
    assert 'Ask the organization owner for a new link.' in payload['error']


LINK = 'mobe-invite:v4:private-invitation'
JOINED = {'org': 'group-acme', 'spaceId': 'space-1', 'steps': []}
EARLIER = {'requestId': 'earlier-request', 'retryAfterMs': 65_000, 'earlierRequest': True}
WAITING = '这台设备之前的加入申请仍在处理，约一分钟后会自动用新链接继续。'


def _join_answers(monkeypatch, tmp_path, answers, *, during_wait=None, status_after_wait=None):
    """Answer each ``org.join`` from ``answers``; record the waits instead of sleeping."""
    _isolated_env(monkeypatch, tmp_path)
    joins, sleeps, timeouts = [], [], []

    def sleep(seconds):
        sleeps.append(seconds)
        if during_wait is not None:
            during_wait()

    def request(method, params=None, **kwargs):
        if method == 'onboarding.status':
            return {'phase': 'serving', 'authenticated': True, 'owner': 'account-a', 'username': 'Alice',
                    'deviceReady': True, **((status_after_wait or {}) if sleeps else {})}
        assert method == 'org.join', method
        joins.append(params)
        timeouts.append(kwargs['timeout'])
        if len(joins) > len(answers):
            pytest.fail(f'org.join was sent {len(joins)} times, more than the {len(answers)} answered')
        answer = answers[len(joins) - 1]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    monkeypatch.setattr(_member_commands, 'sleep', sleep, raising=False)
    return SimpleNamespace(joins=joins, sleeps=sleeps, timeouts=timeouts)


def _interrupt():
    raise KeyboardInterrupt


def test_org_join_waits_once_for_an_earlier_request_and_joins_with_the_same_link(monkeypatch, tmp_path):
    seen = _join_answers(monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', EARLIER), JOINED])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK])
    assert result.exit_code == 0, result.output
    assert seen.joins == [{'link': LINK}] * 2 and seen.timeouts == pytest.approx([120.0, 120.0], rel=0, abs=1e-9)
    assert seen.sleeps == [65.0]
    assert WAITING in result.stderr and result.stderr.count(WAITING) == 1
    assert LINK not in result.output


def test_org_join_json_waits_once_and_keeps_one_json_object_on_stdout(monkeypatch, tmp_path):
    seen = _join_answers(monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', EARLIER), JOINED])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    assert result.exit_code == 0, (result.stdout, result.stderr)
    assert json.loads(result.stdout) == {'ok': True, **JOINED}
    events = [json.loads(line) for line in result.stderr.strip().splitlines() if line.startswith('{')]
    assert [event['event'] for event in events] == ['org-join', 'org-join', 'org-join']
    assert seen.sleeps == [65.0] and len(seen.joins) == 2


@pytest.mark.parametrize(('changed', 'code'), [
    pytest.param({'owner': 'account-b', 'username': 'Bob'}, 'IDENTITY_CONFLICT', id='other-account'),
    pytest.param({'phase': 'bootstrap', 'authenticated': False, 'owner': None}, 'IDENTITY_CONFLICT', id='signed-out'),
    pytest.param({'authenticated': False}, 'ACCOUNT_REQUIRED', id='session-ended'),
    pytest.param({'deviceReady': False}, 'DEVICE_ENSURE_FAILED', id='device-unready'),
])
def test_org_join_sends_nothing_when_the_confirmed_account_changed_during_the_wait(monkeypatch, tmp_path, changed, code):
    seen = _join_answers(
        monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', EARLIER), JOINED],
        status_after_wait=changed,
    )
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    assert seen.sleeps == [65.0]
    assert seen.joins == [{'link': LINK}]
    payload = json.loads(result.stdout)
    assert result.exit_code == 1 and payload['code'] == code
    assert '未提交加入申请' in payload['error']


def test_org_join_limits_an_unreasonable_wait_for_an_earlier_request(monkeypatch, tmp_path):
    pending = _cli_support.CliError('REQUEST_PENDING', 'pending', {**EARLIER, 'retryAfterMs': 86_400_000})
    seen = _join_answers(monkeypatch, tmp_path, [pending, JOINED])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    assert result.exit_code == 0, result.output
    assert seen.sleeps == [120.0] and len(seen.joins) == 2


@pytest.mark.parametrize('json_output', [False, True])
def test_org_join_ctrl_c_during_the_wait_posts_nothing_more(monkeypatch, tmp_path, json_output):
    seen = _join_answers(
        monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', EARLIER), JOINED], during_wait=_interrupt,
    )
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK] + (['--json'] if json_output else []))
    assert result.exit_code == 1, result.output
    assert seen.joins == [{'link': LINK}] and seen.sleeps == [65.0]
    if json_output:
        assert json.loads(result.stdout) == {'ok': False, 'code': 'INTERRUPTED', 'error': 'operation interrupted'}
    else:
        assert result.stdout == '' and 'INTERRUPTED' not in result.stderr
    assert LINK not in result.output


@pytest.mark.parametrize('data', [
    {'requestId': 'own-request', 'retryAfterMs': 5000},
    {'requestId': 'own-request', 'retryAfterMs': 5000, 'earlierRequest': False},
    {'requestId': 'own-request', 'retryAfterMs': 5000, 'earlierRequest': None},
    {'requestId': 'own-request', 'retryAfterMs': 5000, 'earlierRequest': 'yes'},
])
def test_org_join_does_not_treat_non_earlier_pending_as_earlier_request(monkeypatch, tmp_path, data):
    seen = _join_answers(monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', data), JOINED])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {'ok': True, **JOINED}
    assert seen.joins == [{'link': LINK}] * 2 and seen.sleeps == [5.0]
    assert WAITING not in result.stderr
    assert '正在等组织所有者确认' in result.stderr


@pytest.mark.parametrize('data', [
    None,
    {},
    {'earlierRequest': False},
    {'requestId': 'own-request'},
    {'requestId': 'own-request', 'retryAfterMs': 0},
    {'retryAfterMs': 5000},
])
def test_org_join_does_not_wait_for_malformed_pending_data(monkeypatch, tmp_path, data):
    seen = _join_answers(monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', data)])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    assert result.exit_code == 1
    expected = {'ok': False, 'code': 'REQUEST_PENDING', 'error': 'pending'}
    if data is not None:
        expected['data'] = data
    assert json.loads(result.stdout) == expected
    assert seen.joins == [{'link': LINK}] and seen.sleeps == []
    assert WAITING not in result.stderr


@pytest.mark.parametrize('code', ['INVITE_EXPIRED', 'INVITE_CONSUMED', 'INVITE_WITHDRAWN', 'INVITE_INVALID'])
def test_org_join_says_that_a_new_link_can_be_tried_again(monkeypatch, tmp_path, code):
    seen = _join_answers(monkeypatch, tmp_path, [_cli_support.CliError(code, 'refused')])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    payload = json.loads(result.stdout)
    assert result.exit_code == 1 and payload['code'] == code
    assert payload['error'].endswith('If you just switched to a new link, run the command again with it.')
    assert len(seen.joins) == 1 and seen.sleeps == []


@pytest.mark.parametrize('json_output', [False, True])
def test_superseded_org_join_stops_waiting_and_displays_the_new_link_message(monkeypatch, tmp_path, json_output):
    seen = _join_answers(monkeypatch, tmp_path, [
        _cli_support.CliError('REQUEST_PENDING', 'pending', EARLIER),
        _cli_support.CliError('INVITE_SUPERSEDED', 'superseded'),
    ])
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK] + (['--json'] if json_output else []))
    assert result.exit_code == 1
    if json_output:
        assert json.loads(result.stdout) == {'ok': False, 'code': 'INVITE_SUPERSEDED', 'error': '已改用新的邀请链接'}
    else:
        assert result.stderr.strip().splitlines()[-1].endswith('已改用新的邀请链接')
    assert seen.joins == [{'link': LINK}] * 2 and seen.sleeps == [65.0]


def test_org_join_waits_for_an_earlier_request_only_once(monkeypatch, tmp_path):
    seen = _join_answers(monkeypatch, tmp_path, [_cli_support.CliError('REQUEST_PENDING', 'pending', EARLIER)] * 2)
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', LINK, '--json'])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {'ok': False, 'code': 'REQUEST_PENDING', 'error': 'pending', 'data': EARLIER}
    assert len(seen.joins) == 2 and seen.sleeps == [65.0]


@pytest.mark.parametrize(
    ('stdin_tty', 'stderr_tty', 'json_output', 'answer', 'owners', 'expected_join'),
    [
        (True, True, False, 'y', ('account-a', 'account-a'), True),
        (True, True, False, 'n', ('account-a', 'account-a'), False),
        (True, True, False, 'y', ('account-a', 'account-b'), False),
        (True, True, False, 'y', ('account-a', None), False),
        (False, True, False, '', ('account-a', 'account-a'), True),
        (True, False, False, '', ('account-a', 'account-a'), True),
        (True, True, True, '', ('account-a', 'account-a'), True),
        (False, False, True, '', (None, None), False),
    ],
)
def test_verified_org_join_uses_the_daemon_account_before_dispatch(
    monkeypatch, tmp_path, stdin_tty, stderr_tty, json_output, answer, owners, expected_join,
):
    _isolated_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        _NamedTextIOWrapper, 'isatty',
        lambda stream: stdin_tty if stream.name == '<stdin>' else stderr_tty,
    )
    hidden_prompts = []

    def read_hidden(prompt):
        hidden_prompts.append(prompt)
        return sys.stdin.readline()

    monkeypatch.setattr(_org_cli, 'getpass', read_hidden, raising=False)
    link = 'mobe-invite:v4:private-invitation'
    calls = []
    account_reads = iter(owners)

    def request(method, params=None, **kwargs):
        calls.append(method)
        if method == 'onboarding.status':
            owner = next(account_reads)
            return {'phase': 'serving' if owner else 'bootstrap', 'authenticated': bool(owner),
                    'owner': owner, 'username': 'Alice' if owner else None, 'deviceReady': bool(owner)}
        assert method == 'org.join'
        assert calls == ['onboarding.status', 'onboarding.status', 'org.join']
        assert params == {'link': link}
        assert kwargs['timeout'] == pytest.approx(120.0)
        sys.stderr.flush()
        assert '当前账号 Alice'.encode() in sys.stderr.buffer.getvalue()
        return {'org': 'group-acme', 'spaceId': 'space-1', 'steps': []}

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    args = ['org', 'join', '-'] + (['--json'] if json_output else [])
    result = CliRunner().invoke(_cli_root_app, args, input=f'{link}\n{answer}\n')

    interactive = stdin_tty and stderr_tty and not json_output
    assert result.exit_code == (0 if expected_join else 1), result.output
    assert calls.count('org.join') == int(expected_join)
    assert all(method in {'onboarding.status', 'org.join'} for method in calls)
    assert len(hidden_prompts) == int(stdin_tty)
    assert link not in result.output
    assert ('加入组织？' in result.stderr) is interactive
    if owners[0]:
        assert '当前账号 Alice' in result.stderr
        assert '账号和设备证明' in result.stderr
        if interactive:
            assert result.stderr.index('当前账号 Alice') < result.stderr.index('加入组织？')
    else:
        assert 'mobe login' in result.stdout
        assert json.loads(result.stdout)['code'] == 'ACCOUNT_REQUIRED'
    if interactive and not expected_join:
        assert '未提交加入申请' in result.stderr
    if json_output:
        assert json.loads(result.stdout)['ok'] is expected_join


@pytest.mark.parametrize(('answer', 'status_change'), [
    pytest.param('y\n', {'deviceReady': False}, id='device-unready'),
    pytest.param('y\n', {'phase': 'bootstrap'}, id='phase-changed'),
    pytest.param('', None, id='eof'),
    pytest.param(None, None, id='ctrl-c'),
])
def test_verified_org_join_stops_when_confirmation_or_readiness_is_lost(
    monkeypatch, tmp_path, answer, status_change,
):
    _isolated_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_NamedTextIOWrapper, 'isatty', lambda _: True)
    if answer is None:
        def interrupt(_stream):
            raise KeyboardInterrupt

        monkeypatch.setattr(_NamedTextIOWrapper, '__next__', interrupt)
    calls = []
    statuses = iter([{}, status_change] if status_change else [{}])

    def request(method, _params=None, **_kwargs):
        calls.append(method)
        assert method == 'onboarding.status'
        return {'owner': 'account-a', 'authenticated': True, 'phase': 'serving', 'deviceReady': True,
                **next(statuses)}

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', 'v4.private-invitation'], input=answer or '')

    assert result.exit_code == 1
    assert result.stderr.count('加入组织？') == 1
    assert calls == ['onboarding.status'] * (2 if status_change else 1)
    if status_change:
        assert '设备尚未就绪' in result.stderr


@pytest.mark.parametrize('terminal', [
    'authenticated', 'cancelled', 'unknown', 'declined', 'device-pending', 'status-unavailable', 'receipt-malformed',
    'begin-disconnected', 'receipt-missing',
])
def test_verified_org_join_reuses_first_login_and_requires_completion(
    monkeypatch, tmp_path, terminal,
):
    from mobe.cli.commands.login import first_login

    _isolated_env(monkeypatch, tmp_path)
    monkeypatch.setattr(_NamedTextIOWrapper, 'isatty', lambda _: True)
    monkeypatch.setattr(first_login, '_open', lambda _uri: None)
    monkeypatch.setattr(_cli_get_services(), '_daemon_probe', lambda **_: {'phase': 'bootstrap'})
    calls = []
    link = 'mobe://join#v4.private-invitation'
    approved = terminal in {'authenticated', 'declined', 'device-pending', 'status-unavailable'}
    state = 'authenticated' if approved else terminal
    answer_read = False

    def request(method, params=None, **_kwargs):
        nonlocal answer_read
        calls.append(method)
        if method == 'onboarding.status':
            if answer_read and terminal == 'status-unavailable':
                raise _cli_support.CliError('DAEMON_UNAVAILABLE', 'status unavailable')
            owner = 'account-a' if answer_read else None
            return {'phase': 'serving' if owner else 'bootstrap', 'owner': owner,
                    'authenticated': bool(owner), 'deviceReady': bool(owner) and terminal != 'device-pending'}
        if method == 'auth.login.begin':
            assert params['until'] == 'serving'
            if terminal == 'begin-disconnected':
                raise ipc_errors.DaemonDisconnectedError('connection lost during login begin')
            return {'operationId': 'login-operation'}
        if method == 'auth.operation.get':
            assert params['operationId'] == 'login-operation'
            if terminal == 'receipt-missing':
                raise _cli_support.CliError(codes.AUTH_OPERATION_NOT_FOUND, 'login receipt not found')
            answer_read = True
            if terminal == 'receipt-malformed':
                return {'operation': None}
            return {'operation': {'state': state, 'owner': 'account-a', 'completion': {
                'stage': 'serving' if approved else 'stopped' if state == 'cancelled' else 'bootstrapping',
                'device': {'ready': terminal != 'device-pending'},
            }}}
        if method == 'org.list':
            return {'orgs': []}
        assert method == 'org.join'
        assert params == {'link': link}
        return {'org': 'group-acme', 'spaceId': 'space-1', 'steps': []}

    monkeypatch.setattr(_cli_support, '_daemon_request', request)
    expected_join = terminal == 'authenticated'
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', link], input='n\n' if terminal == 'declined' else 'y\n')

    assert result.exit_code == (0 if expected_join else 1), result.output
    login_calls = ['onboarding.status', 'auth.login.begin']
    if terminal != 'begin-disconnected':
        login_calls.append('auth.operation.get')
    assert calls[:len(login_calls)] == login_calls
    assert calls.count('auth.login.begin') == 1
    assert calls.count('org.join') == int(expected_join)
    assert link not in result.output
    assert '加入时将向组织提供账号和设备证明' in result.stderr
    if expected_join:
        assert calls[-2:] == ['onboarding.status', 'org.join']
        assert '当前账号 account-a' in result.stderr
        assert result.stderr.count('加入组织？') == 1
    else:
        assert '未提交加入申请' in result.stderr
        if terminal != 'declined':
            assert '加入组织？' not in result.stderr
        if terminal != 'device-pending' and terminal != 'declined':
            assert result.stderr.count('请检查登录状态。未提交加入申请。') == 1
        if terminal == 'begin-disconnected':
            assert calls == login_calls
            assert 'connection lost during login begin' in result.stderr
        if terminal == 'receipt-missing':
            assert calls == login_calls
            assert 'login receipt not found' in result.stderr


def test_verified_org_join_with_no_home_and_json_does_not_start_anything(monkeypatch, tmp_path):
    home = _isolated_env(monkeypatch, tmp_path)
    home.rmdir()
    calls = []

    def unexpected_request(*args, **_kwargs):
        calls.append(args[0])
        raise AssertionError('no daemon request should be sent')

    monkeypatch.setattr(_cli_support, '_daemon_request', unexpected_request)
    monkeypatch.setattr(_cli_get_services(), '_launch_daemon_process', unexpected_request)
    result = CliRunner().invoke(_cli_root_app, ['org', 'join', '-', '--json'], input='v4.private-invitation\n')

    assert result.exit_code == 1
    assert json.loads(result.stdout)['code'] == 'ACCOUNT_REQUIRED'
    assert 'mobe login' in result.stdout
    assert not home.exists()
    assert calls == []


def test_org_list_explains_partial_without_retry_or_selection(monkeypatch, tmp_path: Path) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls = []
    org = {"org": "group-acme", "state": "partial", "current": False}

    def request(method, params=None, **kwargs):
        calls.append(method)
        return {"ok": True, "orgs": [org]}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    human = CliRunner().invoke(_cli_root_app, ["org", "list"])
    assert human.exit_code == 0
    assert "partial" in human.stdout
    assert "mobe org use" in human.stderr and "active" in human.stderr
    assert "mobe org list" in human.stderr
    machine = CliRunner().invoke(_cli_root_app, ["org", "list", "--json"])
    assert json.loads(machine.stdout) == {"ok": True, "orgs": [org]}
    assert machine.stderr == ""
    org["state"] = "active"
    ready = CliRunner().invoke(_cli_root_app, ["org", "list"])
    assert ready.exit_code == 0 and not ready.stderr
    assert calls == ["org.list"] * 3


def test_org_list_explains_recovery_without_creating_or_joining(monkeypatch, tmp_path):
    _isolated_env(monkeypatch, tmp_path)
    calls = []
    rows = []

    def request(method, params=None, **kwargs):
        calls.append(method)
        return {"ok": True, "orgs": rows}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    for step in ("mobe login", "waiting-for-sync"):
        human = CliRunner().invoke(_cli_root_app, ["org", "list"])
        assert human.exit_code == 0
        assert "mobe org list" in human.stderr and step in human.stderr
        assert "mobe org create" not in human.stderr
        machine = CliRunner().invoke(_cli_root_app, ["org", "list", "--json"])
        assert json.loads(machine.stdout) == {"ok": True, "orgs": rows}
        assert machine.stderr == ""
        rows.append({"org": "group-acme", "state": "waiting-for-sync"})
    assert calls == ["org.list"] * 4


def test_org_request_reads_stdin_and_rejects_empty_address(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls: list[tuple[str, object]] = []

    def request(method, params=None, **_kwargs):
        calls.append((method, params))
        return {"org": "group-acme", "spaceId": "space-1", "steps": []}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    from_stdin = CliRunner().invoke(
        _cli_root_app,
        ["org", "request", "-", "--json"],
        input=f"{ADDRESS_V2}\n",
    )
    assert from_stdin.exit_code == 0, from_stdin.output
    assert calls == [("org.request", {"address": ADDRESS_V2})]

    calls.clear()
    for argv, stdin in (
        (["org", "request", "", "--json"], None),
        (["org", "request", "   ", "--json"], None),
        (["org", "request", "-", "--json"], "   \n"),
    ):
        empty = CliRunner().invoke(_cli_root_app, argv, input=stdin)
        assert empty.exit_code == 1, (argv, empty.output)
        assert json.loads(empty.stdout)["code"] == "INVALID_ARGUMENT"
    assert calls == []


def test_org_request_propagates_daemon_errors_and_never_touches_oidc(
    monkeypatch, tmp_path: Path
) -> None:
    home = _isolated_env(monkeypatch, tmp_path)
    (home / "settings.json").write_text(
        json.dumps({"owner": "alice", "identityMode": "oidc"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        _cli_get_services(),
        "resolve_profile",
        lambda: (
            NetworkProfile(org="acme", issuer="https://issuer.invalid", client_id="cid"),
            "profile.json",
        ),
    )

    def refuse_external(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("org request must only talk to the local daemon")

    monkeypatch.setattr(OidcClient, "request_json", refuse_external)
    monkeypatch.setattr(webbrowser, "open", refuse_external)

    for code, data in (
        ("ORG_REQUESTS_CLOSED", {"org": "group-acme"}),
        ("RATE_LIMITED", {"retryAfterMs": 15000}),
        ("REQUEST_PENDING", {"requestId": "request-example", "retryAfterMs": 5000}),
        ("ORG_REQUEST_AUTHORITY_CHANGED", {"org": "group-acme"}),
    ):
        def failing_request(method, params=None, **_kwargs):
            assert method == "org.request"
            raise _cli_get_services().CliError(code, f"daemon refused: {code}", data)

        monkeypatch.setattr(_cli_support, "_daemon_request", failing_request)
        result = CliRunner().invoke(
            _cli_root_app, ["org", "request", ADDRESS_V2, "--json"]
        )
        assert result.exit_code == 1
        body = json.loads(result.stdout)
        assert body["ok"] is False
        assert body["code"] == code
        assert body["data"] == data


def test_org_request_policy_set_requires_explicit_mutually_exclusive_flag(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls: list[tuple[str, object]] = []

    def request(method, params=None, **_kwargs):
        calls.append((method, params))
        if method == "org.resolve":
            return {"ok": True, "org": "group-acme", "spaceId": "space-1", "notices": []}
        return {"org": params["org"], "accept": params["accept"]}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    accepted = CliRunner().invoke(
        _cli_root_app, ["org", "request-policy", "set", "acme", "--accept", "--json"]
    )
    assert accepted.exit_code == 0, accepted.output
    assert json.loads(accepted.stdout) == {
        "ok": True,
        "org": "group-acme",
        "accept": True,
    }

    closed = CliRunner().invoke(
        _cli_root_app,
        ["org", "request-policy", "set", "group-acme", "--closed", "--json"],
    )
    assert closed.exit_code == 0, closed.output
    assert json.loads(closed.stdout) == {
        "ok": True,
        "org": "group-acme",
        "accept": False,
    }

    human = CliRunner().invoke(
        _cli_root_app, ["org", "request-policy", "set", "acme", "--accept"]
    )
    assert human.exit_code == 0, human.output
    assert "group-acme" in human.stdout
    assert "true" in human.stdout
    assert calls == [
        ("org.resolve", {"org": "acme"}),
        ("org.request_policy.set", {"org": "group-acme", "accept": True}),
        ("org.resolve", {"org": "group-acme"}),
        ("org.request_policy.set", {"org": "group-acme", "accept": False}),
        ("org.resolve", {"org": "acme"}),
        ("org.request_policy.set", {"org": "group-acme", "accept": True}),
    ]

    calls.clear()
    for bad_argv in (
        ["org", "request-policy", "set", "acme", "--json"],
        ["org", "request-policy", "set", "acme", "--accept", "--closed", "--json"],
    ):
        rejected = CliRunner().invoke(_cli_root_app, bad_argv)
        assert rejected.exit_code == 1, (bad_argv, rejected.output)
        assert json.loads(rejected.stdout)["code"] == "INVALID_ARGUMENT"
    assert calls == []

    bare = CliRunner().invoke(_cli_root_app, ["org", "request-policy"])
    assert bare.exit_code == 2
    assert "set" in bare.output


def test_org_request_policy_set_rejects_non_object_daemon_response(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    def request(method, params=None, **_kwargs):
        if method == "org.resolve":
            return {"org": "group-acme"}
        return "bad"

    monkeypatch.setattr(_cli_support, "_daemon_request", request)

    result = CliRunner().invoke(
        _cli_root_app, ["org", "request-policy", "set", "acme", "--closed", "--json"]
    )
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "INVALID_RESPONSE"


def test_org_cli_surface_has_p2_commands_and_no_legacy_request_options(
    monkeypatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(
        _cli_support, "_daemon_request", lambda method, *_args, **_kwargs: calls.append(method)
    )

    for argv in (
        ["org", "invite", "acme", "--request", "mobe-request:v1:old"],
        ["org", "group", "invite", "acme", "--request", "mobe-request:v1:old"],
    ):
        rejected = CliRunner().invoke(_cli_root_app, argv)
        assert rejected.exit_code == 2, (argv, rejected.output)
    assert calls == []

    invite_help = CliRunner().invoke(_cli_root_app, ["org", "invite", "--help"])
    assert invite_help.exit_code == 0
    assert "--request" not in invite_help.output

    for argv in (
        ["org", "address", "--help"],
        ["org", "request", "--help"],
        ["org", "request-policy", "--help"],
        ["org", "request-policy", "set", "--help"],
    ):
        helped = CliRunner().invoke(_cli_root_app, argv)
        assert helped.exit_code == 0, (argv, helped.output)
        assert "mobe-request:v1" not in helped.output


def test_waiting_authority_can_share_its_canonical_address_before_resolution(monkeypatch, tmp_path):
    _isolated_env(monkeypatch, tmp_path)
    org = "group-12345678-1234-4234-8234-123456789abc"
    calls = []

    def request(method, params=None, **kwargs):
        calls.append((method, params))
        if method == "org.resolve":
            raise _cli_get_services().CliError("INVALID_ARGUMENT", "No synchronized directory yet")
        return {"org": org, "address": ADDRESS_V2}

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    result = CliRunner().invoke(_cli_root_app, ["org", "address", org, "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["address"] == ADDRESS_V2
    assert calls == [("org.address", {"org": org})]
