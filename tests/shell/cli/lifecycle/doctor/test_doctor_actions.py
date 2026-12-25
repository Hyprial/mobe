"""Every non-ok ``mobe doctor`` row names the next step.

Decision (KP-285, t1rd 2026-12-07): the sealed doctor schema requires a
non-empty ``command`` and ``description`` on every row that is not ``ok``,
``unknown`` included. The wording is produced by the module that produces the
row; nothing in ``commands.py`` fills a default. A whole-report pass over
the reachable non-ok rows guards against a new row regressing.
"""

from __future__ import annotations

import ast
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.cli.commands.common import support
from mobe.cli.commands.common.support import CliError
from mobe.cli.commands.doctor import model_catalog, route_session, upgrade_steps, zenoh
from mobe.cli.commands.doctor.checks import names
from mobe.cli.commands.doctor.commands import (
    _lark_inbound_doctor_check,
    _maintenance_doctor_check,
    _pac_gc_doctor_check,
)
from mobe.kernel import ipc_errors
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)
from tests.shell.cli.lifecycle.doctor.doctor_support import doctor, running_ps


def _needs_action(check: dict[str, object] | None) -> dict[str, object]:
    assert check is not None, "the check must produce a row"
    assert check["status"] in {"warn", "fail", "unknown"}, check
    action = check.get("action")
    assert isinstance(action, dict), f"{check['name']} ({check['status']}) has no action: {check}"
    command = action.get("command")
    description = action.get("description")
    assert isinstance(command, str) and command.strip(), f"{check['name']}: empty command"
    assert isinstance(description, str) and description.strip(), f"{check['name']}: empty description"
    return check


def _action(check: dict[str, object] | None) -> tuple[str, str]:
    checked = _needs_action(check)
    return checked["action"]["command"], checked["action"]["description"]


@pytest.mark.parametrize(("code", "reason"), [
    ("UPGRADE_CHECK_FAILED", "could not check or download the update"),
    ("UPGRADE_FAILED", "could not install the update"),
    ("UPGRADE_INTERRUPTED", "the upgrade was interrupted"),
    ("unknown-raw-marker", "the upgrade failed"),
])
def test_doctor_renders_a_sanitized_auto_upgrade_warning(monkeypatch, tmp_path, code, reason):
    from mobe.cli.commands.doctor.commands import _doctor_result

    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    running = True
    status = {
        "running": True,
        "autoUpgradeEnabled": True,
        "retryAt": "2026-12-22T03:32:00",
        "nextRunAt": "2026-12-22T03:32:00",
        "lastRun": {
            "ok": False, "code": code, "at": "2026-12-22T03:17:00",
            "error": "https://fixture:raw-marker@dl.hyprial.com/", "data": {"path": "/raw-marker"},
        },
    }
    autoupdate_queries = []

    def request(method, *_args, **_kwargs):
        if method == "autoupdate.status":
            autoupdate_queries.append(method)
            return status
        if method == "ps":
            return {"daemon": {"running": running}}
        return {"agents": [], "adapters": [], "steps": [], "pending": []}

    monkeypatch.setattr(support, "_daemon_request", request)

    def check():
        return next((row for row in _doctor_result()["checks"] if row["name"] == "auto-upgrade"), None)

    row = _needs_action(check())
    assert row["status"] == "warn"
    assert row["action"]["command"] == "mobe daemon upgrade"
    assert all(text in row["detail"] for text in (reason, "03:17", "Next retry at 2026-12-22 03:32"))
    assert "regular run" not in row["detail"]
    assert "raw-marker" not in json.dumps(row)

    status["lastRun"]["at"] = status["retryAt"] = "/raw-marker"
    assert "raw-marker" not in json.dumps(check())

    status.update(retryAt=None, autoUpgradeEnabled=True, nextRunAt="2026-12-22T15:17:00")
    assert "No retry is scheduled. Next regular run at 2026-12-22 15:17." in check()["detail"]
    status["autoUpgradeEnabled"] = False
    assert "15:17" not in check()["detail"]

    status["lastRun"] = {"ok": True}
    assert check() is None
    assert len(autoupdate_queries) == 5

    running = False
    assert check() is None
    assert len(autoupdate_queries) == 5


def test_maintenance_tick_stall_names_the_log_event_and_the_restart() -> None:
    command, description = _action(
        _maintenance_doctor_check({"maintenance": {"stalled": True, "stalledSeconds": 40, "phase": "pac.gc"}})
    )
    assert "daemon.maintenance.stalled" in description


def test_pac_gc_without_a_pass_offers_the_backlog_command() -> None:
    command, description = _action(_pac_gc_doctor_check({"pacGc": {"lastPassAtMs": None, "lastRemovedCount": 0, "removableBacklog": 3}}))
    assert command == "mobe workflow gc --dry-run"
    assert "has not completed a pass" in description


@pytest.mark.parametrize(
    "adapters",
    [
        [{"provider": "lark", "desired": True, "name": "fe", "online": True, "status": "online", "streamHealth": None}],
        [{"provider": "lark", "desired": True, "name": "fe", "online": True, "status": "checking", "streamHealth": "healthy"}],
    ],
    ids=["telemetry-missing", "starting"],
)
def test_lark_inbound_warn_rows_name_the_adapter_to_inspect(adapters) -> None:
    command, description = _action(_lark_inbound_doctor_check({"adapters": adapters}))
    assert command == "mobe adapter status fe --json"
    assert description


@pytest.mark.parametrize(
    "report",
    [
        None,
        {"catalog": "available", "members": [{"reason": "bogus"}]},
        {"catalog": "unavailable", "members": []},
        {"catalog": "available", "members": [{"reason": "unbound"}]},
        {"catalog": "available", "members": [{"reason": "model-not-found"}]},
        {"catalog": "available", "members": [{"reason": "catalog-unavailable"}]},
    ],
    ids=["no-report", "bad-reason", "catalog-unavailable", "unbound", "model-not-found", "member-catalog-unavailable"],
)
def test_model_catalog_non_ok_rows_name_the_next_step(report) -> None:
    _needs_action(model_catalog.model_catalog_check(report))


def _member(*reasons: str) -> dict[str, list[dict[str, str]]]:
    return {"members": [
        {"agentId": f"a{index}", "member": "worker", "reason": reason}
        for index, reason in enumerate(reasons)
    ]}


@pytest.mark.parametrize(
    ("catalog", "reasons", "status"),
    [
        ("available", (), "ok"),
        ("available", ("available",), "ok"),
        ("available", ("available", "available"), "ok"),
        ("available", ("unbound",), "warn"),
        ("available", ("available", "unbound"), "warn"),
        ("unavailable", (), "warn"),
        ("unavailable", ("unbound",), "warn"),
        ("unavailable", ("available",), "warn"),
        ("unavailable", ("available", "unbound"), "warn"),
        ("available", ("model-not-found",), "fail"),
        ("available", ("catalog-unavailable",), "fail"),
        ("available", ("unbound", "model-not-found"), "fail"),
        ("available", ("unbound", "catalog-unavailable"), "fail"),
        ("available", ("available", "model-not-found", "catalog-unavailable"), "fail"),
        ("unavailable", ("model-not-found",), "fail"),
        ("unavailable", ("unbound", "model-not-found"), "fail"),
        ("unavailable", ("unbound", "catalog-unavailable"), "fail"),
    ],
    ids=[
        "empty", "available", "all-available",
        "unbound", "available+unbound",
        "gateway-down-empty", "gateway-down+unbound", "gateway-down+available",
        "gateway-down+available+unbound",
        "stale", "member-catalog-unavailable", "unbound+stale", "unbound+member-unavailable",
        "available+stale+member-unavailable",
        "gateway-down+stale", "gateway-down+unbound+stale", "gateway-down+unbound+member-unavailable",
    ],
)
def test_model_catalog_status_rules_are_unchanged_by_actions(catalog, reasons, status) -> None:
    """KP-285 adds actions only. The status rules are the ones the check had before.

    A gateway that does not answer is a fail only when a bound member could
    not be checked; with no bound member, or only unbound ones, it is a warn.
    The first version of the action change promoted ``catalog unavailable``
    to a fail and turned this row red over HTTP (PR #423, shard 1).
    """

    check = model_catalog.model_catalog_check({"catalog": catalog, **_member(*reasons)})

    assert check["status"] == status
    if status != "ok":
        _needs_action(check)
    else:
        assert "action" not in check


def test_model_catalog_gateway_down_with_unbound_member_points_at_the_gateway_first(monkeypatch) -> None:
    """With the gateway down, a model cannot be configured: the gateway comes first."""

    monkeypatch.setattr(model_catalog, "user_service_manager", lambda: "systemd")
    command, description = _action(
        model_catalog.model_catalog_check({"catalog": "unavailable", **_member("unbound")})
    )

    assert command == "magpie daemon status"
    assert "did not answer" in description


def test_model_catalog_without_a_service_manager_asks_to_open_the_gateway(monkeypatch) -> None:
    monkeypatch.setattr(model_catalog, "user_service_manager", lambda: None)
    for reasons in ((), ("catalog-unavailable",)):
        command, description = _action(
            model_catalog.model_catalog_check({"catalog": "unavailable", **_member(*reasons)})
        )
        assert command == "magpie serve"
        assert "magpie autostart on" in description
        assert "magpie daemon" not in description


def test_model_catalog_unbound_with_gateway_up_points_at_the_member() -> None:
    command, description = _action(
        model_catalog.model_catalog_check({"catalog": "available", **_member("available", "unbound")})
    )

    assert command == "mobe agent model status a1 --member worker --json"
    assert "no saved model selection" in description


_SLOT = {"peer": "dev-a", "dialAttempts": 4, "dialFailures": 4, "splicesEstablished": 0}
_NEVER_CONNECTED = {"connectionTelemetry": {"slots": [_SLOT]}}


def _zenoh_row(payload: object, *, forwarding: dict | None = None) -> dict[str, object]:
    report = {"zenoh": payload, "forwarding": forwarding}
    return _needs_action(zenoh._zenoh_doctor_check(report))


@pytest.mark.parametrize(
    ("zenoh_payload", "forwarding"),
    [
        (None, None),
        ({"session": {"state": "rebuilding", "rebuildingSinceMs": None}}, None),
        ({"session": {"state": "rebuilding", "rebuildingSinceMs": int(time.time() * 1000) - 70_000}}, None),
        ({"session": {"state": "rebuilding", "rebuildingSinceMs": int(time.time() * 1000)}}, _NEVER_CONNECTED),
        ({"listen": [], "connect": []}, None),
        ({"listen": [], "connect": ["tcp/127.0.0.1:41001"]}, _NEVER_CONNECTED),
        ({"session": {"state": "closed"}}, None),
    ],
    ids=[
        "not-reported",
        "rebuild-untimed",
        "rebuild-stuck",
        "rebuilding-peer-never-connected",
        "no-endpoints",
        "peer-never-connected",
        "session-closed",
    ],
)
def test_zenoh_non_ok_rows_name_the_next_step(zenoh_payload, forwarding) -> None:
    _zenoh_row(zenoh_payload, forwarding=forwarding)


@pytest.mark.parametrize(
    ("zenoh_payload", "events"),
    [
        ({"session": {"state": "rebuilding", "rebuildingSinceMs": None}}, ("zenoh.session.rebuilt", "zenoh.session.reopened")),
        (
            {"session": {"state": "rebuilding", "rebuildingSinceMs": int(time.time() * 1000) - 70_000}},
            ("zenoh.session.rebuilt", "zenoh.session.reopened", "zenoh.session.replay_failed"),
        ),
    ],
    ids=["rebuild-untimed", "rebuild-stuck"],
)
def test_zenoh_log_actions_use_only_the_log_commands_own_filters(zenoh_payload, events) -> None:
    """The log command prints one block per entry once a row is wide, so a
    ``| grep`` after it keeps one field line and loses the timestamps; the
    action narrows with ``mobe log``'s own options and names the events."""

    command, description = _action(zenoh._zenoh_doctor_check({"zenoh": zenoh_payload}))

    assert command == "mobe log --component daemon --event zenoh.session"
    assert all(event in description for event in events)
    assert "--level" not in command


def test_zenoh_log_actions_omit_the_level_filter() -> None:
    """The session events are selected by their event name; a level in the
    command would be a second, redundant narrowing."""

    states = [
        {"session": {"state": "closed"}},
        {"session": {"state": "degraded"}},
        {"session": {"state": "rebuilding", "rebuildingSinceMs": None}},
        {"session": {"state": "rebuilding", "rebuildingSinceMs": int(time.time() * 1000) - 70_000}},
    ]
    commands = {_action(zenoh._zenoh_doctor_check({"zenoh": state}))[0] for state in states}

    assert commands == {"mobe log --component daemon --event zenoh.session"}


def test_route_session_healed_row_names_the_log_to_read(monkeypatch, tmp_path: Path) -> None:
    """The healed row reads the same log as the fail row, through ``mobe log``.

    The command used to be ``grep 'ROUTE_IO_FAILED' <file>``, a text pipe over
    the file the check happened to read: it does not follow the state
    directory the log command reads, and a grep keeps a matching field line
    instead of the whole entry. KP-294, KP-289.

    The default layout, where ``<home>/state`` is the state directory, is the
    one layout in which the old command and the old check agreed, so this test
    is red on the command text alone.
    """

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.delenv("HARNESS_STATE_DIR", raising=False)
    logs = home / "state" / "logs"
    logs.mkdir(parents=True)
    when = time.time()
    rows = [
        {"ts": _ts(when), "level": "error", "component": "daemon", "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED"},
        {"ts": _ts(when + 1), "level": "info", "component": "daemon", "event": "daemon.lifecycle.operation.settled", "kind": "create"},
    ]
    (logs / "daemon.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    command, description = _action(route_session._route_session_doctor_check())

    assert command == "mobe log --component daemon --level error"
    assert "ROUTE_IO_FAILED" in description


_DOCTOR_SOURCE = Path(__file__).parents[5] / "src" / "mobe" / "cli" / "commands" / "doctor"
_MIN_ACTION_COMMANDS = 48


def _action_commands() -> list[tuple[str, str]]:
    """Literal text of every ``command`` of every action dict in the doctor modules.

    Three forms can be read without running the module: a string constant, a
    name bound to a string constant at module level, and an f-string (its
    placeholder becomes ``<expr>``). Anything else is skipped; three commands
    are built by a call or a variable and are not covered.
    """

    found: list[tuple[str, str]] = []
    for path in sorted(_DOCTOR_SOURCE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = {
            node.targets[0].id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = [key.value if isinstance(key, ast.Constant) else None for key in node.keys]
            if "command" not in keys or "description" not in keys:
                continue
            value = node.values[keys.index("command")]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                found.append((path.name, value.value))
            elif isinstance(value, ast.Name) and value.id in constants:
                found.append((path.name, constants[value.id]))
            elif isinstance(value, ast.JoinedStr):
                found.append((path.name, "".join(
                    part.value if isinstance(part, ast.Constant) else "<expr>" for part in value.values
                )))
    return found


def test_no_doctor_action_command_hardcodes_the_default_home() -> None:
    """A command that names ``~/.mobe`` reads another home's log, or no file.

    doctor reads the log of the home it was pointed at. A non-default
    ``MOBE_HOME`` (the E2E runner, a contract runner, a second account) gets a
    command that cannot show the events the row is about. KP-289.
    """

    commands = _action_commands()

    assert len(commands) >= _MIN_ACTION_COMMANDS
    assert [item for item in commands if "~/.mobe" in item[1]] == []


def test_lark_lifecycle_over_deadline_action_uses_the_structured_log_filter() -> None:
    adapters = [{
        "provider": "lark", "desired": True, "name": "fe", "online": None, "status": "starting",
        "lifecycleCorrelationId": "corr-77", "lifecycleAgeSeconds": 10 ** 6,
    }]

    command, description = _action(_lark_inbound_doctor_check({"adapters": adapters}))

    assert command == "mobe log --component daemon --correlation-id corr-77"
    assert description


def test_route_session_fail_action_reads_the_log_command(monkeypatch, tmp_path: Path) -> None:
    """The failure is logged at error level, so the level is the filter."""

    state = tmp_path / "state"
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    logs = state / "logs"
    logs.mkdir(parents=True)
    rows = [{"ts": _ts(time.time()), "event": "daemon.lifecycle.operation.failed", "errorCode": "ROUTE_IO_FAILED", "level": "error", "component": "daemon"}]
    (logs / "daemon.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    command, description = _action(route_session._route_session_doctor_check())

    assert command == "mobe log --component daemon --level error"
    assert "ROUTE_IO_FAILED" in description


@pytest.mark.parametrize("state", ["closed", "degraded"])
def test_zenoh_closed_session_action_reads_the_log_command(state: str) -> None:
    """The action selects the session events by name and the description
    names the entry to find."""

    row = _zenoh_row({"session": {"state": state}}, forwarding=None)

    assert row["action"]["command"] == "mobe log --component daemon --event zenoh.session"
    assert "zenoh.session.closed" in row["action"]["description"]


def _step_services(answer: object) -> SimpleNamespace:
    def request(method, params=None, **kwargs):
        del params, kwargs
        if isinstance(answer, Exception):
            raise answer
        return answer

    return SimpleNamespace(runtime=SimpleNamespace(request=request), CliError=RuntimeError)


def test_upgrade_steps_unavailable_row_names_the_next_step(monkeypatch) -> None:
    services = _step_services(ipc_errors.DaemonUnavailableError("daemon is not running"))
    monkeypatch.setattr(upgrade_steps, "get_services", lambda: services)

    command, description = _action(upgrade_steps._upgrade_steps_doctor_check(fix=False))

    assert "mobe " in command
    assert "no local migration was run" in description


def test_upgrade_steps_malformed_status_row_names_the_next_step(monkeypatch) -> None:
    services = _step_services({"running": True})
    monkeypatch.setattr(upgrade_steps, "get_services", lambda: services)

    command, description = _action(upgrade_steps._upgrade_steps_doctor_check(fix=False))

    assert "mobe " in command
    assert description


@pytest.mark.parametrize(
    "answer",
    [
        {"steps": [], "pending": ["mcp-entry-v1"]},
        {"steps": [], "pending": [], "legacyArgvFiles": ["/x/argv.json"]},
        {"steps": [], "pending": [], "legacyProcesses": [{"pid": 7}]},
    ],
    ids=["pending", "legacy-files", "legacy-processes"],
)
def test_upgrade_steps_pending_and_legacy_rows_keep_their_action(monkeypatch, answer) -> None:
    services = _step_services(answer)
    monkeypatch.setattr(upgrade_steps, "get_services", lambda: services)

    command, _description = _action(upgrade_steps._upgrade_steps_doctor_check(fix=False))

    assert command == "mobe doctor --fix"


def _name_services(runtime, probe=None) -> SimpleNamespace:
    def _daemon_probe(timeout=None):
        del timeout
        if isinstance(probe, Exception):
            raise probe
        if probe is None:
            raise AssertionError("an unexpected phase probe")
        return probe

    return SimpleNamespace(
        runtime=runtime,
        CliError=CliError,
        _daemon_probe=staticmethod(_daemon_probe),
    )


class _Runtime:
    def __init__(self, answers: dict) -> None:
        self.answers = answers

    def request(self, method, params=None, **kwargs):
        del params, kwargs
        answer = self.answers[method]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.mark.parametrize("code", ["CALLER_NOT_AUTHORIZED", "ACCOUNT_REQUIRED", "METHOD_NOT_FOUND"])
def test_name_collision_not_evaluable_rows_name_the_next_step(monkeypatch, code) -> None:
    runtime = _Runtime({"agent.list": CliError(code, "refused"), "adapter.list": {"adapters": []}})
    services = _name_services(runtime, {"running": True, "phase": "bootstrap", "pid": 7})
    monkeypatch.setattr(names, "get_services", lambda: services)
    monkeypatch.setattr(
        names,
        "_offline_names",
        lambda _services: (_ for _ in ()).throw(AssertionError("a refusal must not trigger the offline read")),
    )

    command, description = _action(names.name_collision_check())

    assert "mobe " in command
    assert description


def _offline_services(monkeypatch, tmp_path: Path) -> None:
    services = _name_services(
        _Runtime(
            {
                "agent.list": ipc_errors.DaemonUnavailableError("daemon is not running"),
                "adapter.list": {"adapters": []},
            }
        )
    )
    services._mobe_home = lambda: tmp_path
    services._state_dir = lambda: tmp_path / "state"
    monkeypatch.setattr(names, "get_services", lambda: services)
    (tmp_path / "channels.json").write_text(
        json.dumps(
            {
                "version": 1,
                "gateways": [
                    {"provider": "lark", "name": "fe", "appId": "test", "credentialRef": "lark-fe", "routes": []}
                ],
            }
        ),
        encoding="utf-8",
    )
    return services


def test_name_collision_offline_read_error_names_the_next_step(monkeypatch, tmp_path: Path) -> None:
    import sqlite3

    _offline_services(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "mobe.identity.AgentRegistry.local_names",
        lambda _path: (_ for _ in ()).throw(sqlite3.DatabaseError("file is not a database")),
    )

    check = _needs_action(names.name_collision_check())

    assert "DatabaseError" in check["detail"]


def test_name_collision_offline_collision_names_the_rename(monkeypatch, tmp_path: Path) -> None:
    _offline_services(monkeypatch, tmp_path)
    monkeypatch.setattr("mobe.identity.AgentRegistry.local_names", lambda _path: {"fe"})

    command, description = _action(names.name_collision_check())

    steps = [step.strip() for step in command.split(";")]
    assert steps[0].startswith("mobe adapter add fe-feishu ")
    assert steps[1] == "mobe adapter remove fe --force"
    assert "fe" in description
    assert command.index("mobe adapter add fe-feishu") < command.index("mobe adapter remove fe")


def _ts(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + ".000Z"


@pytest.fixture(autouse=True)
def _unrelated_rows_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    import mobe.cli.commands.daemon.service as service_module
    from mobe.cli.commands.doctor import commands as doctor_module

    monkeypatch.setattr(
        doctor_module,
        "_tailcat_sidecar_doctor_check",
        lambda: {"name": "tailcat-sidecar", "status": "ok", "detail": "stubbed"},
    )
    monkeypatch.setattr(
        doctor_module,
        "_device_key_doctor_check",
        lambda: {"name": "device-key", "status": "ok", "detail": "stubbed"},
    )
    monkeypatch.setattr(service_module, "daemon_service_doctor_check", lambda **_kwargs: None)


def test_whole_report_non_ok_rows_all_carry_an_action(monkeypatch) -> None:
    ps = running_ps({"listen": [], "connect": []})
    ps["pacGc"] = {"lastPassAtMs": None, "lastRemovedCount": 0, "removableBacklog": 3}
    ps["adapters"] = [{"provider": "lark", "desired": True, "name": "fe", "online": True, "status": "checking"}]
    ps["maintenance"] = {"stalled": True, "stalledSeconds": 5, "phase": "x"}

    result = doctor(monkeypatch, ps)

    non_ok = [item for item in result["checks"] if item["status"] != "ok"]
    assert {"pac-gc", "maintenance-tick", "zenoh", "lark-inbound"} <= {item["name"] for item in non_ok}
    for item in non_ok:
        _needs_action(item)


_HUMAN_REPORT = {
    "ok": False,
    "schemaVersion": 1,
    "checks": [
        {"name": "upgrade-steps", "status": "ok", "detail": "no pending steps",
         "metrics": {"stepIds": ["a", "b"], "digest": "f" * 64}},
        {"name": "zenoh", "status": "warn", "detail": "session rebuilt recently",
         "action": {"command": "mobe daemon status", "description": "Watch the session."}},
        {"name": "daemon-service", "status": "fail",
         "detail": "the installed service file is not attributable to mobe",
         "action": {"command": "mobe doctor --fix", "description": "Rewrite the service file."}},
        {"name": "daemon", "status": "ok", "detail": "daemon IPC is available"},
    ],
    "summary": {"ok": 2, "warn": 1, "fail": 1, "unknown": 0},
    "exitCode": 1,
}


def test_human_doctor_leads_with_the_verdict_and_lists_only_rows_to_act_on() -> None:
    from mobe.cli.commands.doctor.render import render_doctor

    assert render_doctor(_HUMAN_REPORT).splitlines() == [
        "mobe doctor: 1 failed, 1 warning, 2 ok.",
        "FAIL    daemon-service: the installed service file is not attributable to mobe",
        "        next: mobe doctor --fix  (Rewrite the service file.)",
        "WARN    zenoh: session rebuilt recently",
        "        next: mobe daemon status  (Watch the session.)",
        "Details: mobe doctor --json",
    ]


def test_human_doctor_on_a_healthy_machine_is_one_line_plus_the_pointer() -> None:
    from mobe.cli.commands.doctor.render import render_doctor

    healthy = {
        "ok": True,
        "checks": [{"name": "daemon", "status": "ok", "detail": "fine"}] * 3,
        "summary": {"ok": 3, "warn": 0, "fail": 0, "unknown": 0},
    }

    assert render_doctor(healthy).splitlines() == [
        "mobe doctor: all 3 checks passed.",
        "Details: mobe doctor --json",
    ]


def test_human_doctor_command_uses_the_summary_view_and_json_keeps_every_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    from mobe.cli.commands.common.root import app as root_app
    import mobe.cli.commands.doctor.commands as doctor_commands

    monkeypatch.setattr(doctor_commands, "_doctor_result", lambda fix=False: dict(_HUMAN_REPORT))

    human = CliRunner().invoke(root_app, ["doctor"])
    machine = CliRunner().invoke(root_app, ["doctor", "--json"])

    assert human.exit_code == 1
    assert human.stdout.splitlines()[0] == "mobe doctor: 1 failed, 1 warning, 2 ok."
    assert "digest" not in human.stdout
    assert "daemon IPC is available" not in human.stdout
    assert machine.exit_code == 1
    assert json.loads(machine.stdout)["checks"] == _HUMAN_REPORT["checks"]


def test_human_doctor_fix_lists_the_rows_it_left_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from mobe.cli.commands.common.root import app as root_app
    import mobe.cli.commands.doctor.commands as doctor_commands

    fixed = {
        "ok": True,
        "checks": [
            {"name": "daemon-service", "status": "ok", "detail": "rewrote the service file"},
            {"name": "daemon", "status": "ok", "detail": "daemon IPC is available"},
        ],
        "summary": {"ok": 2, "warn": 0, "fail": 0, "unknown": 0},
    }
    monkeypatch.setattr(doctor_commands, "_doctor_result", lambda fix=False: dict(fixed))

    plain = CliRunner().invoke(root_app, ["doctor"])
    repaired = CliRunner().invoke(root_app, ["doctor", "--fix"])

    assert plain.exit_code == 0 and "rewrote" not in plain.stdout
    assert repaired.exit_code == 0
    assert "ok      daemon-service: rewrote the service file" in repaired.stdout.splitlines()
