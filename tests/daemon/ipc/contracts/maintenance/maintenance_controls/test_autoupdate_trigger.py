"""B6a ``autoupdate.trigger`` real producer, serving-path and registry tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.app.autoupdate import InProcessAutoUpdateScheduler, LAST_RUN_FILENAME
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options

from .support import (
    ACCEPTED_REASON,
    REJECTED_REASON,
    SCHEDULER_AUTHORITY_KEYS,
    SCHEDULER_BASE_KEYS,
    FakeScheduler,
    ProxyApp,
    _close_test_applications as _close_test_applications,
    _wire_af_unix,
    isolated_app,
)


def _inprocess_scheduler(tmp_path: Path) -> InProcessAutoUpdateScheduler:
    def refuse_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("isolated autoupdate test must not spawn a child")

    return InProcessAutoUpdateScheduler(
        state_dir=tmp_path,
        mobe_home=tmp_path,
        runner=refuse_run,
    )


def test_serving_trigger_accepts_then_rejects_on_real_autoupdate_authority(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)

    first = app.handle("autoupdate.trigger", {})
    second = app.handle("autoupdate.trigger", {})

    assert first["ok"] is True
    assert first["triggered"] is True
    assert first["reason"] == ACCEPTED_REASON
    assert set(first) == {"ok", "triggered", "reason", "scheduler"}
    assert set(first["scheduler"]) == SCHEDULER_AUTHORITY_KEYS
    assert first["scheduler"]["running"] is False
    assert first["scheduler"]["active"] is False
    assert first["scheduler"]["pending"] is True
    assert first["scheduler"]["lastError"] is None

    assert second["ok"] is True
    assert second["triggered"] is False
    assert second["reason"] == REJECTED_REASON
    assert set(second["scheduler"]) == SCHEDULER_AUTHORITY_KEYS
    assert second["scheduler"]["pending"] is True


def test_serving_trigger_rejects_when_authority_is_stopped(tmp_path: Path) -> None:
    app, _manager = isolated_app(tmp_path)
    assert app._autoupdate.stop(timeout=1.0) is True

    result = app.handle("autoupdate.trigger", {})

    assert result["ok"] is True
    assert result["triggered"] is False
    assert result["reason"] == REJECTED_REASON
    assert result["scheduler"]["running"] is False
    assert result["scheduler"]["pending"] is False


def test_serving_trigger_accepts_and_rejects_on_inprocess_scheduler_with_last_run(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    original = app._autoupdate
    assert original.stop(timeout=1.0) is True
    scheduler = _inprocess_scheduler(tmp_path)
    app._autoupdate = scheduler
    try:
        last_run_path = tmp_path / LAST_RUN_FILENAME
        last_run = {"ok": True, "upgraded": False, "skipReason": "already current"}
        last_run_path.write_text(json.dumps(last_run), encoding="utf-8")

        first = app.handle("autoupdate.trigger", {})
        assert first["ok"] is True
        assert first["triggered"] is True
        assert first["reason"] == ACCEPTED_REASON
        assert set(first["scheduler"]) == SCHEDULER_BASE_KEYS
        assert "lastError" not in first["scheduler"]
        assert first["scheduler"]["pending"] is True
        assert first["scheduler"]["autoUpgradeEnabled"] is False
        assert first["scheduler"]["lastRun"] == last_run

        last_run_path.write_text("{not-json", encoding="utf-8")
        second = app.handle("autoupdate.trigger", {})
        assert second["ok"] is True
        assert second["triggered"] is False
        assert second["reason"] == REJECTED_REASON
        assert second["scheduler"]["lastRun"]["ok"] is False
        assert "not valid JSON" in second["scheduler"]["lastRun"]["error"]
    finally:
        scheduler.stop()
        app._autoupdate = original


def test_serving_trigger_calls_trigger_ipc_before_status_and_ignores_extra_params(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    assert app._autoupdate.stop(timeout=1.0) is True
    scheduler = FakeScheduler(accepted=True)
    app._autoupdate = scheduler

    result = app.handle(
        "autoupdate.trigger",
        {"legacyExtension": {"kept": [None, True, 1]}, "force": True},
    )

    assert scheduler.events == [("trigger", "ipc"), ("status",)]
    assert result["ok"] is True
    assert result["triggered"] is True
    assert result["reason"] == ACCEPTED_REASON


def test_serving_trigger_restore_gate_precedes_scheduler_access(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    assert app._autoupdate.stop(timeout=1.0) is True
    app._autoupdate = FakeScheduler(
        trigger_error=AssertionError("scheduler touched during restore")
    )
    app._restore_done.clear()
    try:
        with pytest.raises(DaemonRequestError) as caught:
            app.handle("autoupdate.trigger", {})
    finally:
        app._restore_done.set()
    assert caught.value.code == ipc_errors.DAEMON_RESTORING


class _BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_bootstrap_refuses_autoupdate_trigger_and_unknown_autoupdate_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = OwnerlessHome()
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(home.home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home.state))
    admitted = BootstrapDispatcher.admit(
        app=_BootstrapApp(),
        home=home.home,
        state_dir=home.state,
        socket_path=home.socket,
        policy=WIRE_POLICY,
        gateway_options=gateway_options(),
    )
    try:
        with pytest.raises(DaemonRequestError) as caught:
            admitted.call("autoupdate.trigger", {})
        assert caught.value.code == ACCOUNT_REQUIRED
        assert caught.value.data == {
            "reason": ACCOUNT_REQUIRED,
            "phase": "bootstrap",
            "method": "autoupdate.trigger",
        }
        with pytest.raises(DaemonRequestError) as unknown:
            admitted.call("autoupdate.bogus", {})
        assert unknown.value.code == ipc_errors.METHOD_NOT_FOUND
        assert unknown.value.data is None
    finally:
        admitted.close()
        home.cleanup()


def test_registry_trigger_runs_real_authority_accept_reject_and_stopped(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)

    first = METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {})
    second = METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {})

    assert first["ok"] is True
    assert first["triggered"] is True
    assert first["reason"] == ACCEPTED_REASON
    assert set(first["scheduler"]) == SCHEDULER_AUTHORITY_KEYS
    assert first["scheduler"]["pending"] is True

    assert second["ok"] is True
    assert second["triggered"] is False
    assert second["reason"] == REJECTED_REASON
    assert second["scheduler"]["pending"] is True

    assert app._autoupdate.stop(timeout=1.0) is True
    stopped = METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {})
    assert stopped["ok"] is True
    assert stopped["triggered"] is False
    assert stopped["reason"] == REJECTED_REASON
    assert stopped["scheduler"]["running"] is False
    assert stopped["scheduler"]["pending"] is False


def test_registry_trigger_runs_inprocess_scheduler_without_last_error(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    original = app._autoupdate
    assert original.stop(timeout=1.0) is True
    scheduler = _inprocess_scheduler(tmp_path)
    app._autoupdate = scheduler
    try:
        result = METHOD_REGISTRY.invoke(
            app, "autoupdate.trigger", {"legacyExtension": True}
        )

        assert result["ok"] is True
        assert result["triggered"] is True
        assert result["reason"] == ACCEPTED_REASON
        assert set(result["scheduler"]) == SCHEDULER_BASE_KEYS

        rejected = METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {})
        assert rejected["ok"] is True
        assert rejected["triggered"] is False
        assert rejected["reason"] == REJECTED_REASON
        assert set(rejected["scheduler"]) == SCHEDULER_BASE_KEYS
    finally:
        scheduler.stop()
        app._autoupdate = original


@pytest.mark.parametrize("mode", ["none", "absent"])
def test_missing_scheduler_preserves_legacy_attribute_error_and_wire_daemon_error(
    tmp_path: Path, mode: str
) -> None:
    app, _manager = isolated_app(tmp_path)
    original = app._autoupdate
    assert original.stop(timeout=1.0) is True
    try:
        if mode == "none":
            app._autoupdate = None
        else:
            del app._autoupdate

        with pytest.raises(AttributeError) as producer_error:
            app._ipc_autoupdate_trigger()
        with pytest.raises(AttributeError) as registry_error:
            METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {})
        assert str(registry_error.value) == str(producer_error.value)

        response = _wire_af_unix(app, "autoupdate.trigger", {})
        assert response == {
            "version": 1,
            "id": "inventory",
            "error": {"code": ipc_errors.DAEMON_ERROR, "message": str(producer_error.value)},
        }
    finally:
        app._autoupdate = original


@pytest.mark.parametrize(
    "host",
    [SimpleNamespace(), ProxyApp(scheduler_present=False)],
    ids=["attribute-absent", "scheduler-none"],
)
def test_registry_trigger_missing_scheduler_on_synthetic_hosts_raises_attribute_error(
    host: Any,
) -> None:
    with pytest.raises(AttributeError):
        METHOD_REGISTRY.invoke(host, "autoupdate.trigger", {})


def test_registry_trigger_passes_through_raw_scheduler_error_and_wire_daemon_error(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    original = app._autoupdate
    assert original.stop(timeout=1.0) is True
    raw_error = RuntimeError("scheduler trigger fault")
    app._autoupdate = FakeScheduler(trigger_error=raw_error)
    try:
        with pytest.raises(RuntimeError) as caught:
            METHOD_REGISTRY.invoke(app, "autoupdate.trigger", {})
        assert caught.value is raw_error

        response = _wire_af_unix(app, "autoupdate.trigger", {})
        assert response["error"] == {
            "code": ipc_errors.DAEMON_ERROR,
            "message": "scheduler trigger fault",
        }
    finally:
        app._autoupdate = original


def test_registry_trigger_rejects_non_object_params(tmp_path: Path) -> None:
    app, _manager = isolated_app(tmp_path)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "autoupdate.trigger", cast(Any, []))
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
