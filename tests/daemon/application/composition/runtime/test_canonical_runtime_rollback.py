"""Composition owners remain reachable until canonical shutdown settles."""

from __future__ import annotations

from tests.support.runtime.cell_delivery import AdmittingCellDelivery

import ast
import importlib.util
import os
import sys
import textwrap
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.kernel.impl.contracts.ports import PortAdmission
from mobe.core.app import application as application_module
from mobe.core.app.application.actors.agents_admin.adapters import _AdapterAdminMixin
from mobe.core.app.shutdown.steps import ShutdownCloseSteps, close_result
from tests.daemon.startup.test_startup_event_reconciliation import _native_application_source


def _candidate_source() -> str:
    explicit = os.environ.get("MOBE_CONSTRUCTOR_SOURCE")
    return Path(explicit).read_text(encoding="utf-8") if explicit else _native_application_source()


def _application_path() -> Path:
    root = Path(
        os.environ.get(
            "MOBE_CONSTRUCTOR_SOURCE_ROOT", Path(__file__).resolve().parents[5]
        )
    )
    return Path(os.environ.get("MOBE_CONSTRUCTOR_SOURCE", root / "src/mobe/core/app/application/__init__.py"))


def _runtime_path() -> Path:
    root = Path(
        os.environ.get(
            "MOBE_CONSTRUCTOR_SOURCE_ROOT", Path(__file__).resolve().parents[5]
        )
    )
    return Path(os.environ.get("MOBE_RUNTIME_SOURCE", root / "src/mobe/core/app/runtime/bridge.py"))


def _method(source: str, name: str):
    tree = ast.parse(source)
    owner = next(
        item for item in tree.body
        if isinstance(item, ast.ClassDef) and item.name == "DaemonApplication"
    )
    node = next(
        item for item in owner.body
        if isinstance(item, ast.FunctionDef) and item.name == name
    )
    body = textwrap.dedent(ast.get_source_segment(source, node))
    namespace = dict(getattr(application_module.DaemonApplication, name).__globals__)
    exec(compile("from __future__ import annotations\n" + body, f"candidate:{name}", "exec"), namespace)
    return namespace[name], node


class Owner:
    def __init__(self, name: str, events: list[str]) -> None:
        self.name = name
        self.events = events
        self.close_count = 0

    def close(self, *_args: object, **_kwargs: object) -> bool:
        self.close_count += 1
        self.events.append(f"{self.name}.close")
        return True

    def stop(self, *_args: object, **_kwargs: object) -> bool:
        self.events.append(f"{self.name}.stop")
        return True

    def shutdown(self, *_args: object, **_kwargs: object) -> bool:
        self.events.append(f"{self.name}.shutdown")
        return True

    def detach(self) -> None:
        return None


class FailureOwner(Owner):
    def __init__(self, name: str, events: list[str], operation: str) -> None:
        super().__init__(name, events)
        self.operation = operation

    def _fail(self, operation: str) -> None:
        self.events.append(f"{self.name}.{operation}")
        if self.operation == operation:
            raise RuntimeError(f"synthetic {self.name} {operation} failure")

    def seal(self) -> None:
        self._fail("seal")

    def close_registrations(self) -> None:
        self._fail("close_registrations")

    def shutdown(self, *_args: object, **_kwargs: object) -> bool:
        self._fail("shutdown")
        return True

    def drain(self, *_args: object, **_kwargs: object) -> bool:
        self._fail("drain")
        return True

    def close(self, *_args: object, **_kwargs: object) -> bool:
        self._fail("close")
        return True


class Runtime(Owner):
    def __init__(self, events: list[str], stop_results: tuple[object, ...]) -> None:
        super().__init__("runtime", events)
        self.stop_results = list(stop_results)
        self.stop_count = 0
        self.failure = RuntimeError("synthetic runtime start failure")

    def start(self) -> None:
        self.events.append("runtime.start")
        raise self.failure

    def stop(self) -> object:
        self.stop_count += 1
        self.events.append(f"runtime.stop.{self.stop_count}")
        result = self.stop_results.pop(0) if self.stop_results else None
        if isinstance(result, BaseException):
            raise result
        return result


class Harnesses(Owner):
    def __init__(self, events: list[str], drain_results: tuple[bool | None, ...]) -> None:
        super().__init__("harnesses", events)
        self.drain_results = list(drain_results)
        self.drain_complete = True
        self.stop_count = 0

    def stop(self, *_args: object) -> None:
        self.stop_count += 1
        self.events.append(f"harnesses.stop.{self.stop_count}")
        self.drain_complete = self.drain_results.pop(0) if self.drain_results else True

    def cleanup_member_processes(self, _timeout: float) -> bool:
        self.events.append("harnesses.cleanup-member-processes")
        return True


class Wakes(Owner):
    def __init__(self, events: list[str], close_results: tuple[bool, ...]) -> None:
        super().__init__("wakes", events)
        self.close_results = list(close_results)
        self.submitted = 0

    def submit(self, _transition: object) -> PortAdmission:
        self.submitted += 1
        self.events.append("wakes.accepted")
        return PortAdmission.ACCEPTED

    def close(self, *_args: object) -> bool:
        self.close_count += 1
        self.events.append(f"wakes.close.{self.close_count}")
        return self.close_results.pop(0) if self.close_results else True


class Directory(Owner):
    def __init__(self, events: list[str]) -> None:
        super().__init__("directory", events)
        self.observer = None

    def presence_projection(self) -> object:
        return object()

    def observe_actor_online(self, observer):
        # Independent supplier subscription; do not replace the inbox binding.
        return lambda: None

    def bind_actor_online(self, observer):
        self.observer = observer
        self.events.append("directory.bind")
        assert observer(SimpleNamespace(actor="agent:o:node:online")) is PortAdmission.ACCEPTED
        return lambda: self.events.append("observer.stop")


class Scenario:
    def __init__(
        self,
        source: str,
        *,
        runtime_stop: tuple[object, ...] = (None,),
        harness_drains: tuple[bool | None, ...] = (True,),
        wake_closes: tuple[bool, ...] = (True,),
    ) -> None:
        self.source = source
        self.events: list[str] = []
        self.traces: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self.runtime = Runtime(self.events, runtime_stop)
        self.harnesses = Harnesses(self.events, harness_drains)
        self.wakes = Wakes(self.events, wake_closes)
        self.directory = Directory(self.events)
        self.inbox_coordinator = object()
        self.presence = object()
        self.owners = {
            name: Owner(name, self.events)
            for name in (
                "delivery_hooks", "adapters", "lark_events",
                "org_endpoint", "user_endpoint", "status_endpoint", "endpoint",
                "lark_client", "user_delivery", "transport", "inbox",
            )
        }
        self.app = SimpleNamespace(
            _actor_hosts=SimpleNamespace(host_for=lambda _owner: None, shutdown=lambda _timeout: True)
        )
        begin = source.index("        recipient_wakes: RecipientWakeCoordinator | None = None")
        end = source.index("        self._fetch_receipt_publisher = FetchReceiptPublisher", begin)
        block = textwrap.dedent(source[begin:end])
        program = "from __future__ import annotations\ndef exercise():\n" + textwrap.indent(block, "    ")
        ast.parse(program)
        namespace = {
            **self.owners,
            "runtime": self.runtime,
            "harnesses": self.harnesses,
            "directory": self.directory,
            "presence": self.presence,
            "RecipientWakeCoordinator": lambda *_args, **_options: self.wakes,
            "inbox_coordinator": self.inbox_coordinator,
            "shared_inbox_events": object(),
            "self": self.app,
            "threading": threading,
            "PortAdmission": PortAdmission,
        }
        namespace["graph"] = SimpleNamespace(
            **self.owners, harnesses=self.harnesses, directory=self.directory,
            presence=self.presence, inbox_coordinator=self.inbox_coordinator,
            shared_inbox_events=namespace["shared_inbox_events"],
        )
        exec(compile(program, "candidate:startup", "exec"), namespace)
        self.exercise = namespace["exercise"]

    def prepare_close(self) -> None:
        close_method, close_node = _method(self.source, "_close")
        self.close = lambda: close_method(self.app)
        for node in ast.walk(close_node):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and not hasattr(self.app, node.attr)
            ):
                setattr(self.app, node.attr, None)
        complete = Owner("complete", self.events)
        for name in (
            "_autoupdate", "_maintenance_scheduler",
            "_restore_policy", "_blocking_failures", "_restore_policy_finalizer",
            "_blocking_failures_finalizer", "user_adapters", "_route_gateway_cache",
            "_state_persistence", "_maintenance_watchdog",
            "_gateway_logger", "_logger", "_status_refresh",
        ):
            setattr(self.app, name, complete)
        self.app._registry_management_lock = threading.Lock()
        _AdapterAdminMixin._init_adapter_operations(self.app)
        self.app._close_adapter_operations = _AdapterAdminMixin._close_adapter_operations.__get__(self.app)
        self.app._degraded_workflow_handles = []
        self.app._lifecycle_domain_ports = ()
        self.app._outbound_gateway_owners = set()
        self.app._maintenance_generation = 0
        self.app.socket_path = _application_path().parent / "absent.sock"
        self.app.state_dir = self.app.socket_path.parent
        for name in (
            "_quota_watchdog", "_inbox_watchdog", "_duplicate_watch", "_actor_token",
        ):
            setattr(self.app, name, None)
        self.app._harnesses = self.harnesses
        self.app._member_terminal_supervisor = None
        self.app._member_terminal_connector = None
        self.app._fetch_receipt_publisher = None
        self.app._forwarding_supervisor = None
        self.app._forwarding_discovery = None
        self.app._lock_stream = None
        self.app._home_guard = None
        self.app._actor_hosts = None
        self.app._transport = self.owners["transport"]
        for name in (
            "_arm_shutdown_stall_dump_if_owned", "_join_restore_thread",
            "_close_ipc_clients", "_flush_agent_activity", "_close_home_lease",
            "_stop_grant_recheck",
        ):
            setattr(self.app, name, lambda *_args, **_kwargs: None)
        self.app._log_trace = lambda *args, **kwargs: self.traces.append((args, kwargs))
        harness_close, _ = _method(self.source, "_close_harnesses_before_agent_domains")
        self.app._close_harnesses_before_agent_domains = lambda **kwargs: harness_close(self.app, **kwargs)
        self.close_final = lambda: close_method(self.app, final=True)
        self.app._provider_auth = None
        self.app._agent_session_domains = None


def test_wake_false_retains_dependencies_until_later_close_true() -> None:
    scenario = Scenario(_candidate_source(), wake_closes=(False, True))
    with pytest.raises(RuntimeError, match="synthetic runtime start failure") as caught:
        scenario.exercise()
    assert caught.value is scenario.runtime.failure
    assert scenario.runtime.stop_count == 0
    assert scenario.wakes.submitted == 1
    assert scenario.wakes.close_count == 0
    assert scenario.directory.observer(SimpleNamespace(actor="agent:o:node:late")) is PortAdmission.CLOSING
    assert scenario.wakes.submitted == 1
    scenario.prepare_close()
    with pytest.raises(RuntimeError, match="recipient wakes did not settle"):
        scenario.close()
    assert scenario.app._recipient_wakes is scenario.wakes
    assert scenario.app._inbox is scenario.owners["inbox"]
    assert scenario.app._directory is scenario.directory
    assert scenario.app._transport is scenario.owners["transport"]
    assert "directory.close" not in scenario.events
    assert "inbox.shutdown" not in scenario.events
    assert "transport.close" not in scenario.events
    scenario.close()
    assert scenario.wakes.close_count == 2
    assert scenario.events.count("directory.close") == 1
    assert scenario.events.count("inbox.shutdown") == 1
    assert scenario.events.count("transport.close") == 1


def test_runtime_false_and_exception_retain_all_owners_for_retry() -> None:
    for first_failure in (False, RuntimeError("synthetic runtime stop error")):
        scenario = Scenario(_candidate_source(), runtime_stop=(first_failure, None))
        with pytest.raises(RuntimeError, match="synthetic runtime start failure") as caught:
            scenario.exercise()
        assert caught.value is scenario.runtime.failure
        assert scenario.runtime.stop_count == 0
        assert scenario.app._runtime is scenario.runtime
        assert scenario.app._recipient_wakes is scenario.wakes
        for name, owner in scenario.owners.items():
            assert getattr(scenario.app, f"_{name}") is owner
            assert owner.close_count == 0
        scenario.prepare_close()
        with pytest.raises(RuntimeError, match="dispatch runtime did not drain"):
            scenario.close()
        assert scenario.app._runtime is scenario.runtime
        assert scenario.app._recipient_wakes is scenario.wakes
        assert "inbox.shutdown" not in scenario.events
        assert "directory.close" not in scenario.events
        assert "transport.close" not in scenario.events
        scenario.close()
        assert scenario.runtime.stop_count == 2
        assert scenario.events.count("directory.close") == 1
        assert scenario.events.count("inbox.shutdown") == 1
        assert scenario.events.count("transport.close") == 1


def test_close_accepts_optional_drain_results_and_closes_later_owners() -> None:
    scenario = Scenario(_candidate_source(), runtime_stop=(None,), harness_drains=(None,))
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()

    scenario.close()

    assert scenario.app._runtime is None
    assert scenario.app._harnesses is None
    assert "wakes.close.1" in scenario.events
    assert "complete.close" in scenario.events
    assert "transport.close" in scenario.events


def test_harness_incomplete_retains_wake_and_transport_until_retry() -> None:
    scenario = Scenario(_candidate_source(), harness_drains=(False, True))
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()
    with pytest.raises(RuntimeError, match="harness domain did not drain"):
        scenario.close()
    assert scenario.app._harnesses is scenario.harnesses
    assert scenario.app._recipient_wakes is scenario.wakes
    assert scenario.app._inbox is scenario.owners["inbox"]
    assert "inbox.shutdown" not in scenario.events
    assert "transport.close" not in scenario.events
    scenario.close()
    assert scenario.harnesses.stop_count == 2
    assert scenario.events.count("directory.close") == 1
    assert scenario.events.count("inbox.shutdown") == 1
    assert scenario.events.count("transport.close") == 1


def test_promoted_close_retries_the_failed_step_and_skips_completed_steps() -> None:
    scenario = Scenario(_candidate_source(), harness_drains=(False,))
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()
    scenario.app._shutdown_completed_steps = set()
    scenario.app._autoupdate = Owner("autoupdate", scenario.events)
    scenario.app._remote_workflow = FailureOwner("remote-workflow", scenario.events, "shutdown")

    with pytest.raises(RuntimeError, match="remote workflow handlers did not drain"):
        scenario.close()
    assert "harnesses.cleanup-member-processes" not in scenario.events

    errors = scenario.close_final()

    assert any("remote workflow handlers did not drain" in str(error) for error in errors)
    assert scenario.events.count("autoupdate.stop") == 1
    assert scenario.events.count("remote-workflow.close_registrations") == 1
    assert scenario.events.count("remote-workflow.shutdown") == 2
    assert "harnesses.cleanup-member-processes" in scenario.events
    assert "inbox.shutdown" in scenario.events
    assert "transport.close" in scenario.events


def test_retry_close_collects_independent_writer_failures_and_logs_the_cause() -> None:
    traces: list[tuple[tuple[object, ...], dict[str, object]]] = []
    steps = ShutdownCloseSteps(lambda *args, **kwargs: traces.append((args, kwargs)), final=False)

    def fail() -> bool:
        raise ValueError("writer is unavailable")

    for resource in ("state-persistence", "gateway-logger", "logger", "usage-cache"):
        assert not close_result(steps, fail, resource, f"{resource} did not drain")

    assert len(steps.errors) == 4
    failures = [entry for entry in traces if entry[0][1] == "daemon.close.failed"]
    assert len(failures) == 4
    assert all(entry[1]["originalErrorType"] == "ValueError" for entry in failures)
    assert all(entry[1]["originalError"] == "writer is unavailable" for entry in failures)


def test_final_close_continues_after_harness_drain_failure() -> None:
    scenario = Scenario(_candidate_source(), harness_drains=(False,))
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()

    errors = scenario.close_final()

    assert len(errors) == 1
    assert "harness domain did not drain" in str(errors[0])
    assert "inbox.shutdown" in scenario.events
    assert "transport.close" in scenario.events
    assert "harnesses.cleanup-member-processes" in scenario.events
    failures = [
        entry for entry in scenario.traces
        if entry[0][1] == "daemon.close.failed"
    ]
    assert any(entry[1].get("resource") == "harnesses" for entry in failures)


@pytest.mark.parametrize(
    ("target", "operation"),
    [
        ("subscriptions", "seal"),
        ("grant-recheck", "close"),
        ("remote-workflow", "close_registrations"),
        ("workflow-service", "close"),
        ("route-registration", "close_registrations"),
    ],
)
def test_final_close_runs_later_steps_after_each_direct_close_failure(
    target: str, operation: str
) -> None:
    scenario = Scenario(_candidate_source(), harness_drains=(False,))
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()
    failure = FailureOwner(target, scenario.events, operation)
    if target == "subscriptions":
        scenario.app._subscriptions = failure
    elif target == "grant-recheck":
        scenario.app._stop_grant_recheck = failure.close
    elif target == "remote-workflow":
        scenario.app._remote_workflow = failure
    elif target == "workflow-service":
        scenario.app._workflow_service = failure
    else:
        scenario.app._route_registration = failure

    errors = scenario.close_final()

    assert any(f"synthetic {target} {operation} failure" in str(error) for error in errors)
    assert "harnesses.cleanup-member-processes" in scenario.events
    assert "inbox.shutdown" in scenario.events
    assert "transport.close" in scenario.events
    failures = [
        entry for entry in scenario.traces
        if entry[0][1] == "daemon.close.failed"
    ]
    assert any(entry[1].get("errorType") == "RuntimeError" for entry in failures)


def test_partial_runtime_owner_allocation_is_drained_by_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, actor_host) -> None:
    path = _runtime_path()
    spec = importlib.util.spec_from_file_location("mobe.core.app.runtime.runtime_candidate", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        closed: list[bool] = []

        class DispatchState:
            def __init__(self, **kwargs: object) -> None:
                pass  # B1 constructs this with an injected actor_host.

            def close(self, _timeout: float) -> bool:
                closed.append(True)
                return True

        class Desired:
            def load(self):
                return SimpleNamespace(as_mailbox=False, interactive_sessions=())

        monkeypatch.setattr(module, "DispatchStateAuthority", DispatchState)
        monkeypatch.setattr(module, "DispatchOwnedMap", lambda _owner, _table: {})
        monkeypatch.setattr(module, "DispatchOwnedSet", lambda _owner, _table: set())
        def fail_offers(_dispatch, **_kwargs):
            raise RuntimeError("synthetic dispatch offer construction failure")
        monkeypatch.setattr(module, "DispatchOfferCoordinator", fail_offers)
        bridge = module.DaemonEventBridge(
            state_dir=tmp_path,
            node_id="node",
            desired_state=Desired(),
            transport=SimpleNamespace(),
            inbox=SimpleNamespace(),
            harnesses=SimpleNamespace(dispatch=lambda *_args: None),
            actor_mode=True,
            actor_host=actor_host,
            cell_delivery=AdmittingCellDelivery(),
        )
        with pytest.raises(RuntimeError, match="synthetic dispatch offer construction failure"):
            bridge.start()
        assert bridge._dispatch_state is not None
        bridge.stop()
        assert closed == [True]
        assert bridge._dispatch_state is None
        assert bridge._startup_in_progress is False
    finally:
        sys.modules.pop(spec.name, None)


def test_partial_dispatch_state_failed_close_remains_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, actor_host
) -> None:
    path = _runtime_path()
    spec = importlib.util.spec_from_file_location("mobe.core.app.runtime.runtime_candidate_retry", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        close_attempts: list[int] = []

        class DispatchState:
            def __init__(self, **kwargs: object) -> None:
                pass  # B1 constructs this with an injected actor_host.

            def close(self, _timeout: float) -> bool:
                close_attempts.append(len(close_attempts) + 1)
                return len(close_attempts) > 1

        class Desired:
            def load(self):
                return SimpleNamespace(as_mailbox=False, interactive_sessions=())

        monkeypatch.setattr(module, "DispatchStateAuthority", DispatchState)
        monkeypatch.setattr(module, "DispatchOwnedMap", lambda _owner, _table: {})
        monkeypatch.setattr(module, "DispatchOwnedSet", lambda _owner, _table: set())
        monkeypatch.setattr(
            module,
            "DispatchOfferCoordinator",
            lambda _dispatch, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("synthetic dispatch offer construction failure")
            ),
        )
        bridge = module.DaemonEventBridge(
            state_dir=tmp_path,
            node_id="node",
            desired_state=Desired(),
            transport=SimpleNamespace(),
            inbox=SimpleNamespace(),
            harnesses=SimpleNamespace(dispatch=lambda *_args: None),
            actor_mode=True,
            actor_host=actor_host,
            cell_delivery=AdmittingCellDelivery(),
        )
        with pytest.raises(RuntimeError, match="synthetic dispatch offer construction failure"):
            bridge.start()
        with pytest.raises(ExceptionGroup, match="daemon shutdown failed"):
            bridge.stop()
        assert close_attempts == [1]
        assert bridge._dispatch_state is not None
        assert bridge._startup_in_progress is True
        bridge.stop()
        assert close_attempts == [1, 2]
        assert bridge._dispatch_state is None
        assert bridge._startup_in_progress is False
    finally:
        sys.modules.pop(spec.name, None)


def test_registration_close_failure_keeps_dispatch_state_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, actor_host
) -> None:
    path = _runtime_path()
    spec = importlib.util.spec_from_file_location("mobe.core.app.runtime.runtime_candidate_registration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        closed: list[str] = []

        class DispatchState:
            def __init__(self, **kwargs: object) -> None:
                pass  # B1 constructs this with an injected actor_host.

            def close(self, _timeout: float) -> bool:
                closed.append("dispatch-state")
                return True

        class Desired:
            def load(self):
                return SimpleNamespace(as_mailbox=False, interactive_sessions=())

        class Registration:
            attempts = 0

            def close(self, *, reason: str, initiator: str) -> None:
                assert reason == "daemon-stop"
                assert initiator == "daemon-runtime"
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("synthetic registration close failure")
                closed.append("registration")

        monkeypatch.setattr(module, "DispatchStateAuthority", DispatchState)
        monkeypatch.setattr(module, "DispatchOwnedMap", lambda _owner, _table: {})
        monkeypatch.setattr(module, "DispatchOwnedSet", lambda _owner, _table: set())

        def fail_offers(_dispatch, **_kwargs):
            raise RuntimeError("synthetic dispatch offer construction failure")

        monkeypatch.setattr(module, "DispatchOfferCoordinator", fail_offers)
        bridge = module.DaemonEventBridge(
            state_dir=tmp_path,
            node_id="node",
            desired_state=Desired(),
            transport=SimpleNamespace(),
            inbox=SimpleNamespace(),
            harnesses=SimpleNamespace(dispatch=lambda *_args: None),
            actor_mode=True,
            actor_host=actor_host,
            cell_delivery=AdmittingCellDelivery(),
        )
        with pytest.raises(RuntimeError, match="synthetic dispatch offer construction failure"):
            bridge.start()
        registration = Registration()
        bridge._actor_registrations["worker"] = registration
        with pytest.raises(ExceptionGroup, match="daemon shutdown failed") as caught:
            bridge.stop()
        assert any(
            "synthetic registration close failure" in str(error)
            for error in caught.value.exceptions
        )
        assert registration.attempts == 1
        assert bridge._actor_registrations["worker"] is registration
        assert bridge._dispatch_state is not None
        assert bridge._startup_in_progress is True
        assert closed == []
        bridge.stop()
        assert registration.attempts == 2
        assert bridge._actor_registrations == {}
        assert bridge._dispatch_state is None
        assert bridge._startup_in_progress is False
        assert closed == ["registration", "dispatch-state"]
    finally:
        sys.modules.pop(spec.name, None)


def test_directory_non_draining_close_still_closes_later_resources() -> None:
    scenario = Scenario(_candidate_source())
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()
    failure = TimeoutError("presence authority did not drain")

    def blocked_directory_close():
        scenario.events.append("directory.close")
        raise failure

    scenario.app._directory = SimpleNamespace(close=blocked_directory_close)
    for attribute, name in (
        ("_transport", "transport"),
        ("_state_persistence", "state-persistence"),
        ("_gateway_logger", "gateway-logger"),
        ("_logger", "logger"),
    ):
        setattr(scenario.app, attribute, Owner(name, scenario.events))
    with pytest.raises(TimeoutError, match="presence authority did not drain") as caught:
        scenario.close()
    assert caught.value is failure
    assert [event for event in scenario.events if event in {
        "directory.close", "transport.close", "state-persistence.close",
        "gateway-logger.close", "logger.close",
    }] == [
        "directory.close", "transport.close", "state-persistence.close",
        "gateway-logger.close", "logger.close",
    ]


@pytest.mark.parametrize(
    ("sources", "latency", "finished"),
    [
        (("auth-logout",), 6.632, True),
        (("auth-logout", "signal"), 6.632, False),
        (("signal",), 6.632, False),
        (("auth-logout",), 30.0, False),
    ],
)
def test_only_pure_logout_can_wait_for_native_transport_to_finish(sources, latency, finished):
    from mobe.core.app.application.onboarding.lifecycle.stop_reason import StopFlags

    calls = []

    class SlowTransport:
        def close(self, timeout=5.0):
            calls.append(timeout)
            if timeout < latency:
                raise TimeoutError("transport operation remains accepted")

    scenario = Scenario(_candidate_source())
    with pytest.raises(RuntimeError, match="synthetic runtime start failure"):
        scenario.exercise()
    scenario.prepare_close()
    flags = StopFlags()
    for source in sources:
        flags.note(source)
    scenario.app.stop_reason = flags.reason
    transport = scenario.app._transport = SlowTransport()
    if finished:
        scenario.close()
        assert scenario.app._transport is None
    else:
        with pytest.raises(TimeoutError, match="transport operation remains accepted"):
            scenario.close()
        assert scenario.app._transport is transport
    assert len(calls) == 1
    assert 5.0 <= calls[0] < 30
