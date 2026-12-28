"""Tests for Tailcat sidecar launch-environment projection via DaemonProxy."""

from __future__ import annotations

from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
import ipaddress
import json
import os
from pathlib import Path
from typing import Any

import pytest

import mobe.core.app.application.netendpoints.forwarding as forwarding_ops
from mobe.core.app.configuration.daemon_proxy import DaemonProxy
from mobe.core.edge.services.forwarding import (
    ForwardingSidecarError,
    ForwardingSidecarSupervisor,
)
from mobe.core.edge.services.forwarding.membership.maintenance import TailnetMaintenance
from mobe.core.edge.services.forwarding.policy import _child_environment
from mobe.core.engine.policies import DEFAULT_POLICIES, PROCESS_LIFECYCLE
from mobe.core.engine.scheduler import GenerationScheduler
from mobe.kernel import (
    FORWARDING_COMMAND_ENV,
    FORWARDING_UP_ENV,
    manysys,
    secure_private_directory,
)

_POLICY = DEFAULT_POLICIES[PROCESS_LIFECYCLE]
_LOOPBACK_V4 = str(ipaddress.IPv4Address((127 << 24) | 1))
_LOOPBACK_V4_NET = str(ipaddress.IPv4Network((127 << 24, 8)))
_LOOPBACK_V6 = str(ipaddress.IPv6Address(1))
_MAPPED_LOOPBACK_V6_NET = str(ipaddress.IPv6Network(((0xFFFF << 32) | (127 << 24), 104)))
_MANDATORY_BYPASS = (
    "localhost",
    ".localhost",
    _LOOPBACK_V4,
    _LOOPBACK_V4_NET,
    _LOOPBACK_V6,
    _MAPPED_LOOPBACK_V6_NET,
)
_PROXY_SCHEME_KEYS = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy")
_SCRUBBED_PROXY_KEYS = (
    "ALL_PROXY",
    "all_proxy",
    "FTP_PROXY",
    "ftp_proxy",
    "SOCKS_PROXY",
    "socks_proxy",
    "SOCKS5_PROXY",
    "socks5_proxy",
)


class _RecordedTimer:
    daemon = True

    def __init__(
        self,
        delay: float,
        function: Any,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.delay = delay
        self._function = function
        self._args = args
        self.fired = False
        self.cancelled = False

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        self.fired = True
        self._function(*self._args)


class _TimerRecorder:
    def __init__(self) -> None:
        self.timers: list[_RecordedTimer] = []

    def __call__(
        self,
        delay: float,
        function: Any,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
    ) -> _RecordedTimer:
        timer = _RecordedTimer(delay, function, args)
        self.timers.append(timer)
        return timer


class _StubController:
    def __init__(self) -> None:
        self.closed = False

    def status(self) -> tuple[tuple[str, ...], dict[str, str]]:
        return (), {}

    def close(self) -> None:
        self.closed = True


class _CapturingFactory:
    def __init__(self) -> None:
        self.environments: list[dict[str, str]] = []
        self.controllers: list[_StubController] = []
        self.exit_callbacks: list[Any] = []

    def __call__(self, environ: dict[str, str], on_exit: Any) -> _StubController:
        self.environments.append(dict(environ))
        self.exit_callbacks.append(on_exit)
        controller = _StubController()
        self.controllers.append(controller)
        return controller


def _private_home(tmp_path: Path, name: str = "home") -> Path:
    return secure_private_directory(tmp_path / name, create=True, mode=0o700)


def _base_launch_environ(slots: list[str], extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        FORWARDING_COMMAND_ENV: json.dumps(["/synthetic/tailcat", "forward"]),
        FORWARDING_UP_ENV: json.dumps({"v": 8, "op": "up", "slots": list(slots)}),
        "MOBE_LAUNCH_MARKER": "synthetic-launch-value",
        "TS_AUTHKEY": "synthetic-ts-secret",
        "TS_DEBUG": "1",
    }
    if extra:
        env.update(extra)
    return env


def _app_launch_projector(
    home: Path,
    *,
    monkeypatch: pytest.MonkeyPatch,
    base_environ: dict[str, str],
) -> tuple[dict[str, Any], list[tuple[str, str, str, dict[str, Any]]]]:
    captured: dict[str, Any] = {}
    logs: list[tuple[str, str, str, dict[str, Any]]] = []

    class _FakeSupervisor:
        def __init__(self, environ: Any, **kwargs: Any) -> None:
            captured["environ"] = dict(environ)
            captured["kwargs"] = kwargs
            captured["started"] = False

        def ensure_started(self) -> None:
            captured["started"] = True

    class _ExposureStore:
        def list(self) -> list[dict[str, object]]:
            return []

        def rejected(self) -> list[dict[str, object]]:
            return []

    class _ActorHosts:
        def host_for(self, _name: str) -> object:
            return object()

    class _SlotStore:
        def endpoints(self) -> tuple[str, ...]:
            return ()

        def specs(self) -> tuple[str, ...]:
            return ()

    class _AppHarness(forwarding_ops._ForwardingOpsMixin):
        def __init__(self) -> None:
            self.mobe_home = home
            self._forwarding_environment = dict(base_environ)
            self._forwarding_discovery = None
            self._forwarding_supervisor = None
            self._forwarding_start_attempted = False
            self._maintenance_scheduler = object()
            self._actor_hosts = _ActorHosts()
            self._exposure_store = _ExposureStore()

        def _ensure_tailcat_machine_binding(self) -> None:
            pass

        def _log(self, level: str, component: str, event: str, **fields: Any) -> None:
            logs.append((level, component, event, fields))

    monkeypatch.setattr(forwarding_ops, "ForwardingSidecarSupervisor", _FakeSupervisor)
    monkeypatch.setattr(forwarding_ops, "slot_transport", lambda: "tcp")
    monkeypatch.setattr(forwarding_ops, "slot_store_for_app", lambda _app: _SlotStore())
    harness = _AppHarness()
    harness._start_forwarding_supervisor()
    captured["app"] = harness
    return captured, logs


def test_app_wiring_projects_latest_selected_home_without_mutating_env_or_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    home_a = _private_home(tmp_path, "home-a")
    home_b = _private_home(tmp_path, "home-b")
    DaemonProxy.for_home(home_a, environ={}).set(
        expected_revision=0,
        mode="custom",
        endpoint="http://proxy-a.example:3128",
        no_proxy=[".alpha.example"],
    )
    DaemonProxy.for_home(home_b, environ={}).set(
        expected_revision=0,
        mode="off",
        no_proxy=[".beta.example"],
    )
    before_env = dict(os.environ)
    slots = [f"tcp:{_LOOPBACK_V4}:0"]
    base = _base_launch_environ(
        slots,
        {
            "HTTPS_PROXY": "http://ambient.example:8443",
            "ALL_PROXY": "http://all-ambient.example:1080",
            "NO_PROXY": "*",
        },
    )
    captured, logs = _app_launch_projector(home_a, monkeypatch=monkeypatch, base_environ=base)
    projector = captured["kwargs"]["launch_environ"]
    assert callable(projector)

    first = projector(base)
    assert first["MOBE_PROXY"] == "http://proxy-a.example:3128"
    for key in _PROXY_SCHEME_KEYS:
        assert first[key] == "http://proxy-a.example:3128"
    for key in _SCRUBBED_PROXY_KEYS:
        assert key not in first
    assert first["NO_PROXY"] == first["no_proxy"]
    entries_a = first["NO_PROXY"].split(",")
    assert all(item in entries_a for item in _MANDATORY_BYPASS)
    assert ".alpha.example" in entries_a
    assert "*" not in entries_a
    assert first["MOBE_LAUNCH_MARKER"] == "synthetic-launch-value"
    assert first[FORWARDING_COMMAND_ENV] == base[FORWARDING_COMMAND_ENV]
    assert first[FORWARDING_UP_ENV] == base[FORWARDING_UP_ENV]

    filtered = _child_environment(first)
    assert "TS_AUTHKEY" not in filtered
    assert "TS_DEBUG" not in filtered
    assert "ALL_PROXY" not in filtered
    assert filtered["MOBE_PROXY"] == "http://proxy-a.example:3128"
    assert filtered["HTTPS_PROXY"] == "http://proxy-a.example:3128"

    captured["app"].mobe_home = home_b
    second = projector(base)
    assert second["MOBE_PROXY"] == "direct"
    for key in (*_PROXY_SCHEME_KEYS, *_SCRUBBED_PROXY_KEYS):
        assert key not in second
    assert second["NO_PROXY"] == second["no_proxy"]
    entries_b = second["NO_PROXY"].split(",")
    assert all(item in entries_b for item in _MANDATORY_BYPASS)
    assert ".beta.example" in entries_b
    assert "*" not in entries_b

    assert dict(os.environ) == before_env
    assert logs == []


def test_only_the_signed_roster_switch_changes_the_up_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    base = _base_launch_environ([])
    captured, _ = _app_launch_projector(_private_home(tmp_path), monkeypatch=monkeypatch, base_environ=base)
    projector = captured["kwargs"]["launch_environ"]
    assert projector(base)[FORWARDING_UP_ENV] == base[FORWARDING_UP_ENV]
    captured["app"]._signed_roster = object()
    up = json.loads(projector(base)[FORWARDING_UP_ENV])
    assert up == json.loads(base[FORWARDING_UP_ENV]) | {"signedRoster": True}


def test_supervisor_initial_launch_and_reload_across_auto_custom_off_and_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    home = _private_home(tmp_path)
    captured, _logs = _app_launch_projector(home, monkeypatch=monkeypatch, base_environ={"MOBE_X": "1"})
    projector = captured["kwargs"]["launch_environ"]

    slots_state = [[f"tcp:{_LOOPBACK_V4}:0", f"tcp:{_LOOPBACK_V4}:0"]]
    base = _base_launch_environ(
        slots_state[0],
        {
            "HTTPS_PROXY": "http://ambient.example:8443",
            "ALL_PROXY": "http://all-ambient.example:1080",
            "FTP_PROXY": "http://ftp-ambient.example:2121",
            "NO_PROXY": ".ambient.example,*",
            "MOBE_PROXY": "http://stale-inherited.example:9000",
        },
    )
    factory = _CapturingFactory()
    recorder = _TimerRecorder()
    events: list[tuple[str, str, dict[str, Any]]] = []
    before_env = dict(os.environ)

    supervisor = ForwardingSidecarSupervisor(
        base,
        event_log=lambda level, event, **fields: events.append((level, event, fields)),
        controller_factory=factory,
        scheduler=GenerationScheduler(timer_factory=recorder),
        jitter_source=lambda: 0.5,
        slots=lambda: (),
        slot_transport="tcp",
        up_slots=lambda: tuple(slots_state[0]),
        launch_environ=projector,
    endpoints_factory=ForwardingEndpoints)
    try:
        supervisor.ensure_started()
        assert supervisor.state == "running"
        assert len(factory.environments) == 1
        auto_env = factory.environments[0]
        assert auto_env["MOBE_PROXY"] == "http://ambient.example:8443"
        for key in _PROXY_SCHEME_KEYS:
            assert auto_env[key] == "http://ambient.example:8443"
        for key in _SCRUBBED_PROXY_KEYS:
            assert key not in auto_env
        assert ".ambient.example" in auto_env["NO_PROXY"].split(",")
        assert "*" in auto_env["NO_PROXY"].split(",")
        assert json.loads(auto_env[FORWARDING_UP_ENV])["slots"] == slots_state[0]

        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=0,
            mode="custom",
            endpoint="http://custom.example:3128",
            no_proxy=[".custom-bypass.example"],
        )
        assert supervisor.state == "running"
        assert len(factory.controllers) == 1 and not factory.controllers[0].closed
        assert auto_env["MOBE_PROXY"] == "http://ambient.example:8443"
        slots_state[0] = [f"tcp:{_LOOPBACK_V4}:51230", f"tcp:{_LOOPBACK_V4}:51231"]
        supervisor.restart(reason="proxy-edited")
        assert supervisor.state == "running"
        assert factory.controllers[0].closed is True
        assert len(factory.environments) == 2
        custom_env = factory.environments[1]
        assert custom_env["MOBE_PROXY"] == "http://custom.example:3128"
        for key in _PROXY_SCHEME_KEYS:
            assert custom_env[key] == "http://custom.example:3128"
        for key in _SCRUBBED_PROXY_KEYS:
            assert key not in custom_env
        custom_no_proxy = custom_env["NO_PROXY"].split(",")
        assert custom_env["NO_PROXY"] == custom_env["no_proxy"]
        assert all(item in custom_no_proxy for item in _MANDATORY_BYPASS)
        assert ".custom-bypass.example" in custom_no_proxy
        assert ".ambient.example" not in custom_no_proxy
        assert "*" not in custom_no_proxy
        assert json.loads(custom_env[FORWARDING_UP_ENV])["slots"] == slots_state[0]
        assert custom_env["MOBE_LAUNCH_MARKER"] == "synthetic-launch-value"

        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=1,
            mode="off",
            no_proxy=[".off-bypass.example"],
        )
        slots_state[0] = [f"tcp:{_LOOPBACK_V4}:51240", f"tcp:{_LOOPBACK_V4}:51241"]
        factory.exit_callbacks[1](17)
        assert supervisor.state == "restarting"
        assert len(recorder.timers) == 1
        recorder.timers[0].fire()
        assert supervisor.state == "running"
        assert len(factory.environments) == 3
        off_env = factory.environments[2]
        assert off_env["MOBE_PROXY"] == "direct"
        for key in (*_PROXY_SCHEME_KEYS, *_SCRUBBED_PROXY_KEYS):
            assert key not in off_env
        off_no_proxy = off_env["NO_PROXY"].split(",")
        assert off_env["NO_PROXY"] == off_env["no_proxy"]
        assert all(item in off_no_proxy for item in _MANDATORY_BYPASS)
        assert ".off-bypass.example" in off_no_proxy
        assert ".ambient.example" not in off_no_proxy
        assert json.loads(off_env[FORWARDING_UP_ENV])["slots"] == slots_state[0]

        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=2,
            mode="auto",
            no_proxy=[],
        )
        supervisor.restart(reason="proxy-reset")
        assert len(factory.environments) == 4
        reset_env = factory.environments[3]
        assert reset_env["MOBE_PROXY"] == "http://ambient.example:8443"
        assert reset_env["HTTPS_PROXY"] == "http://ambient.example:8443"
        assert dict(os.environ) == before_env
        event_text = json.dumps(events)
        assert "ambient.example" not in event_text
        assert "custom.example" not in event_text
        assert "custom-bypass.example" not in event_text
    finally:
        supervisor.close()


def test_supervisor_auto_mode_uses_system_proxy_and_ignores_it_in_off_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        manysys,
        "system_proxy_settings",
        lambda: {"https": "http://system.example:8080", "no": ".sys.example"},
    )
    home = _private_home(tmp_path)
    captured, _logs = _app_launch_projector(home, monkeypatch=monkeypatch, base_environ={"MOBE_X": "1"})
    projector = captured["kwargs"]["launch_environ"]
    factory = _CapturingFactory()
    recorder = _TimerRecorder()

    supervisor = ForwardingSidecarSupervisor(
        _base_launch_environ([f"tcp:{_LOOPBACK_V4}:0"]),
        event_log=lambda *_args, **_fields: None,
        controller_factory=factory,
        scheduler=GenerationScheduler(timer_factory=recorder),
        launch_environ=projector,
    endpoints_factory=ForwardingEndpoints)
    try:
        supervisor.ensure_started()
        first = factory.environments[0]
        assert first["MOBE_PROXY"] == "http://system.example:8080"
        for key in _PROXY_SCHEME_KEYS:
            assert first[key] == "http://system.example:8080"
        assert ".sys.example" in first["NO_PROXY"].split(",")

        DaemonProxy.for_home(home, environ={}).set(expected_revision=0, mode="off", no_proxy=[])
        supervisor.restart(reason="proxy-off")
        second = factory.environments[1]
        assert second["MOBE_PROXY"] == "direct"
        for key in _PROXY_SCHEME_KEYS:
            assert key not in second
        assert ".sys.example" not in second["NO_PROXY"].split(",")
    finally:
        supervisor.close()


def test_unavailable_settings_fail_closed_without_controller_or_leak_and_recover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    home = _private_home(tmp_path)
    sentinel = "http://secret-token-value@corrupt-proxy.example:9443"
    settings_path = home / "daemon-proxy.json"
    settings_path.write_text(f'{{"broken": "{sentinel}"}}', encoding="utf-8")
    os.chmod(settings_path, 0o600)

    captured, _logs = _app_launch_projector(home, monkeypatch=monkeypatch, base_environ={"MOBE_X": "1"})
    projector = captured["kwargs"]["launch_environ"]
    factory = _CapturingFactory()
    recorder = _TimerRecorder()
    events: list[tuple[str, str, dict[str, Any]]] = []

    supervisor = ForwardingSidecarSupervisor(
        _base_launch_environ([f"tcp:{_LOOPBACK_V4}:0"]),
        event_log=lambda level, event, **fields: events.append((level, event, fields)),
        controller_factory=factory,
        scheduler=GenerationScheduler(timer_factory=recorder),
        jitter_source=lambda: 0.5,
        launch_environ=projector,
    endpoints_factory=ForwardingEndpoints)
    try:
        supervisor.ensure_started()
        assert factory.environments == []
        assert supervisor.state == "restarting"
        assert supervisor.endpoints() is None
        assert len(recorder.timers) == 1
        assert recorder.timers[0].delay == 0.5
        start_failed = [fields for _lvl, name, fields in events if name == "zenoh.forwarding.start_failed"]
        assert len(start_failed) == 1
        event_blob = json.dumps(events)
        assert "secret-token-value" not in event_blob
        assert "corrupt-proxy.example" not in event_blob
        assert str(home) not in event_blob

        settings_path.unlink()
        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=0,
            mode="custom",
            endpoint="http://recovered.example:3128",
            no_proxy=[],
        )
        recorder.timers[0].fire()
        assert supervisor.state == "running"
        assert len(factory.environments) == 1
        assert factory.environments[0]["MOBE_PROXY"] == "http://recovered.example:3128"
    finally:
        supervisor.close()


def test_unavailable_auto_policy_exhausts_budget_and_never_creates_controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manysys, "system_proxy_settings", lambda: {})
    home = _private_home(tmp_path)
    captured, _logs = _app_launch_projector(home, monkeypatch=monkeypatch, base_environ={"MOBE_X": "1"})
    projector = captured["kwargs"]["launch_environ"]
    factory = _CapturingFactory()
    recorder = _TimerRecorder()
    events: list[tuple[str, str, dict[str, Any]]] = []

    supervisor = ForwardingSidecarSupervisor(
        _base_launch_environ(
            [f"tcp:{_LOOPBACK_V4}:0"],
            {"ALL_PROXY": "socks5://hidden-user:hidden-pass@unsupported.example:1080"},
        ),
        event_log=lambda level, event, **fields: events.append((level, event, fields)),
        controller_factory=factory,
        scheduler=GenerationScheduler(timer_factory=recorder),
        jitter_source=lambda: 0.5,
        launch_environ=projector,
    endpoints_factory=ForwardingEndpoints)
    try:
        supervisor.ensure_started()
        while recorder.timers and not recorder.timers[-1].fired:
            recorder.timers[-1].fire()

        assert factory.environments == []
        assert supervisor.state == "failed"
        assert supervisor.failures == 1 + _POLICY.max_restarts
        assert supervisor.endpoints() is None
        assert [timer.delay for timer in recorder.timers] == [0.5, 1.0]
        assert [name for _lvl, name, _fields in events] == [
            "zenoh.forwarding.start_failed",
            "zenoh.forwarding.restarting",
            "zenoh.forwarding.start_failed",
            "zenoh.forwarding.restarting",
            "zenoh.forwarding.start_failed",
            "zenoh.forwarding.failed",
        ]
        event_blob = json.dumps(events)
        assert "hidden-user" not in event_blob
        assert "hidden-pass" not in event_blob
        assert "unsupported.example" not in event_blob
        assert "1080" not in event_blob
    finally:
        supervisor.close()


def test_replacement_with_raw_projector_error_sanitizes_and_detaches_old_controller(
    tmp_path: Path,
) -> None:
    factory = _CapturingFactory()
    recorder = _TimerRecorder()
    events: list[tuple[str, str, dict[str, Any]]] = []
    fail_next = [False]

    def projector(source: dict[str, str]) -> dict[str, str]:
        if fail_next[0]:
            raise RuntimeError("http://leak-user:leak-pass@leak.example:8888")
        return dict(source)

    supervisor = ForwardingSidecarSupervisor(
        _base_launch_environ([f"tcp:{_LOOPBACK_V4}:0"]),
        event_log=lambda level, event, **fields: events.append((level, event, fields)),
        controller_factory=factory,
        scheduler=GenerationScheduler(timer_factory=recorder),
        jitter_source=lambda: 0.5,
        launch_environ=projector,
    endpoints_factory=ForwardingEndpoints)
    try:
        supervisor.ensure_started()
        assert supervisor.state == "running"
        assert len(factory.controllers) == 1

        fail_next[0] = True
        with pytest.raises(ForwardingSidecarError) as rejected:
            supervisor._launch_environ()
        assert rejected.value.__context__ is None and rejected.value.__cause__ is None
        supervisor.restart(reason="proxy-invalid")
        assert factory.controllers[0].closed is True
        assert len(factory.controllers) == 1
        assert supervisor.state == "restarting"
        assert supervisor.endpoints() is None
        failed = [fields for _lvl, name, fields in events if name == "zenoh.forwarding.start_failed"]
        assert len(failed) == 1
        assert failed[0]["errorType"] == ForwardingSidecarError.__name__
        blob = json.dumps(events)
        assert "leak-user" not in blob
        assert "leak-pass" not in blob
        assert "leak.example" not in blob
    finally:
        supervisor.close()


def test_offline_maintenance_retains_its_own_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mobe.core.edge.services.forwarding.membership.maintenance as maintenance_mod

    home = _private_home(tmp_path)
    DaemonProxy.for_home(home, environ={}).set(
        expected_revision=0,
        mode="custom",
        endpoint="http://daemon-only.example:3128",
        no_proxy=[".daemon-only.example"],
    )
    seen: list[dict[str, str]] = []

    class _Record:
        device_id = "dev-1"

    monkeypatch.setattr(maintenance_mod, "read_device_record", lambda _home: _Record())
    monkeypatch.setattr(
        maintenance_mod,
        "daemon_forwarding_environment",
        lambda _home, _env, *, node_id, locate_sidecar, sidecar_error: {
            FORWARDING_COMMAND_ENV: json.dumps(["/synthetic/tailcat", "forward"]),
            FORWARDING_UP_ENV: json.dumps({"v": 8, "op": "up", "slots": []}),
        },
    )
    monkeypatch.setattr(
        maintenance_mod.ForwardingSidecarController,
        "from_environment",
        classmethod(lambda cls, env, **_kwargs: seen.append(dict(env)) or _StubController()),
    )

    maintenance = TailnetMaintenance(
        home,
        tmp_path / "state",
        environ={"HTTPS_PROXY": "http://offline-env.example:8443", "MOBE_PROXY": "direct"},
    )
    try:
        maintenance._start_controller()
        assert len(seen) == 1
        assert seen[0]["HTTPS_PROXY"] == "http://offline-env.example:8443"
        assert "MOBE_PROXY" not in seen[0]
        assert maintenance.environ["MOBE_PROXY"] == "direct"
        assert "daemon-only.example" not in json.dumps(seen[0])
    finally:
        if maintenance._temporary is not None:
            maintenance._temporary.cleanup()
