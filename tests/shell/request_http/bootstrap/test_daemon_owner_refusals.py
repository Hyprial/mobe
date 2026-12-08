"""GUI startup and reopen refusals when the owner comes from the daemon.

Decision (boundary-gui-host move-B step 2, t1rd ruling 2026-12-08, option 2):
the GUI side reads no settings field; the owner is the daemon's own
``onboarding.status`` answer.  The daemon here is a fake ping plus the real
serving ``onboarding.status`` handler over the test home, so its answers and
refusals are the daemon's own.  The refusals that stay are pinned on the old
and the new implementation alike; the accepted changes (a retired Casdoor home,
no daemon running, owners that differ between two daemon answers, an unreadable
home while reopening, the owner source itself) fail on the old implementation.
"""

from __future__ import annotations

from dataclasses import replace
import itertools
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from mobe.core.app.application.onboarding import gui_host
from mobe.core.app.application.onboarding.service import ServingOnboardingGateway
from mobe.core.app.onboarding.operations import OperationService
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface
from mobe.core.edge.api.request_http.bootstrap import gui
from mobe.core.edge.api.request_http.server import StartupRefusal
from mobe.kernel import DaemonRequestError, ipc_errors

OWNER = "refusal-owner@example.test"
OTHER = "refusal-other@example.test"
ISSUER = "https://issuer.example.test"


class ServingDaemon:
    """A serving daemon on the home socket answering ping and ``onboarding.status``."""

    def __init__(self, tmp_path: Path, home: Path, *, ping_owner: str | None) -> None:
        self.socket_path = home / "state" / "daemon.sock"
        self.ping_owner = ping_owner
        self.up = True
        self.calls: list[str] = []
        self.status_answers = None
        operations = OperationService.open(tmp_path / "daemon" / "operations")
        gateway = ServingOnboardingGateway(operations=operations, home=home, state_dir=tmp_path / "daemon")
        context = CallContext(
            surface=Surface("home-binding", "host-control", "view", "g1"),
            phase="serving",
            caller="local-operator",
            owner=None,
        )
        self._app = SimpleNamespace(onboarding=gateway, onboarding_context=lambda **_: context)

    def __call__(self, method, params=None, *, socket_path, timeout=None):
        self.calls.append(method)
        if not self.up or Path(socket_path) != self.socket_path:
            raise ipc_errors.DaemonUnavailableError("no daemon on this socket")
        if method == "ping":
            return {
                "version": "test",
                "nodeId": "daemon-node",
                "epoch": "serving-epoch",
                "phase": "serving",
                "owner": self.ping_owner,
                "socket": str(self.socket_path),
                "pid": os.getpid(),
            }
        if method == "onboarding.status":
            if self.status_answers is not None:
                answer = next(self.status_answers)
                if isinstance(answer, Exception):
                    raise answer
                return {"ok": True, "phase": "serving", "owner": answer, "initialized": True}
            return METHOD_REGISTRY.invoke(self._app, "onboarding.status", {})
        if method == "daemon.catalog":
            return {"schemaVersion": 1, "catalogVersion": "1", "epoch": "serving-epoch", "methods": []}
        raise AssertionError(f"unexpected daemon call {method}")


def _home(tmp_path: Path, settings) -> Path:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "state").mkdir(mode=0o700)
    text = settings if isinstance(settings, str) else json.dumps(settings)
    (home / "settings.json").write_text(text, encoding="utf-8")
    return home


@pytest.fixture
def serving(tmp_path, monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)

    def install(settings, *, ping_owner: str | None = OWNER) -> ServingDaemon:
        home = _home(tmp_path, settings)
        daemon = ServingDaemon(tmp_path, home, ping_owner=ping_owner)
        monkeypatch.setattr(gui_host, "daemon_request_once", daemon)
        return daemon

    return install


def _config(tmp_path: Path, *, drain: float = 5.0):
    home = tmp_path / "home"
    config = gui.local_gui_config(home=home, state_dir=home / "state", socket_path=home / "state" / "daemon.sock")
    return replace(config, budgets=replace(config.budgets, shutdown_drain=drain))


def _refusal(tmp_path: Path) -> StartupRefusal:
    with pytest.raises(StartupRefusal) as info:
        gui.open_gui_host(_config(tmp_path))
    return info.value


def _reopen(tmp_path: Path, *, drain: float = 5.0):
    return gui.reopen(_config(tmp_path, drain=drain), threading.Event())


def test_an_owned_home_under_its_serving_daemon_opens_with_that_owner(tmp_path, serving):
    serving({"version": 1, "owner": OWNER})
    host, config = gui.open_gui_host(_config(tmp_path))
    try:
        assert (host.phase, host.owner, config.owner) == ("serving", OWNER, OWNER)
    finally:
        host.close()


@pytest.mark.parametrize("settings", ["{not json", {"identityIssuer": ISSUER}], ids=["corrupt", "residue"])
def test_an_unreadable_home_under_a_serving_daemon_refuses_with_daemon_error_exit_3(tmp_path, serving, settings):
    serving(settings)
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("DAEMON_ERROR", 3)


def test_an_ownerless_home_under_a_serving_daemon_refuses_ownership_busy_exit_3(tmp_path, serving):
    serving({"version": 1})
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("DAEMON_OWNERSHIP_BUSY", 3)


def test_no_daemon_for_an_owned_home_refuses_backend_unavailable_exit_3(tmp_path, serving):
    serving({"version": 1, "owner": OWNER}).up = False
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("BACKEND_UNAVAILABLE", 3)


def test_a_daemon_owner_other_than_the_home_owner_is_refused_on_reopen(tmp_path, serving):
    serving({"version": 1, "owner": OWNER}, ping_owner=OTHER)
    with pytest.raises(StartupRefusal) as info:
        _reopen(tmp_path)
    assert info.value.code == "PRINCIPAL_CONFIG_MISMATCH"
    assert str(info.value) == "the daemon owner differs from the home owner"


def test_reopen_attaches_to_the_serving_daemon_of_an_owned_home(tmp_path, serving):
    serving({"version": 1, "owner": OWNER})
    host, config = _reopen(tmp_path)
    try:
        assert (host.phase, host.owner, config.owner) == ("serving", OWNER, OWNER)
    finally:
        host.close()


def test_reopen_waits_out_a_daemon_that_is_still_restoring(tmp_path, serving):
    daemon = serving({"version": 1, "owner": OWNER})
    restoring = ipc_errors.DaemonRestoringError("restoring")
    daemon.status_answers = itertools.chain([restoring, restoring], itertools.repeat(OWNER))
    host, config = _reopen(tmp_path)
    try:
        assert (host.owner, config.owner) == (OWNER, OWNER)
    finally:
        host.close()


def test_a_retired_casdoor_home_under_a_serving_daemon_refuses_with_daemon_error_exit_3(tmp_path, serving):
    serving({"owner": OWNER, "identityMode": "casdoor", "identityIssuer": ISSUER})
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("DAEMON_ERROR", 3)


@pytest.mark.parametrize(
    "settings",
    ["{not json", {"owner": OWNER, "identityMode": "casdoor", "identityIssuer": ISSUER}],
    ids=["corrupt", "casdoor"],
)
def test_no_daemon_running_refuses_backend_unavailable_whatever_the_home_holds(tmp_path, serving, settings):
    serving(settings).up = False
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("BACKEND_UNAVAILABLE", 3)


def test_the_owner_is_the_daemons_status_answer_not_the_settings_file(tmp_path, serving):
    daemon = serving({"version": 1})
    daemon.status_answers = itertools.repeat(OWNER)
    host, config = gui.open_gui_host(_config(tmp_path))
    try:
        assert (host.phase, host.owner, config.owner) == ("serving", OWNER, OWNER)
    finally:
        host.close()


def test_the_catalog_owner_is_re_read_from_the_daemon(tmp_path, serving):
    daemon = serving({"version": 1, "owner": OWNER})
    daemon.status_answers = itertools.chain([OWNER], itertools.repeat(None))
    host, _config_ = gui.open_gui_host(_config(tmp_path))
    try:
        catalog = host("daemon.catalog", {}, socket_path=host.socket_path)
        assert catalog["principal"]["owner"] is None
    finally:
        host.close()


@pytest.mark.parametrize(
    "error",
    [ipc_errors.DaemonRestoringError("restoring"), DaemonRequestError("DAEMON_NOT_READY", "not ready")],
    ids=["restoring", "not-ready"],
)
def test_a_daemon_that_answers_ping_but_not_status_yet_refuses_backend_unavailable(tmp_path, serving, error):
    daemon = serving({"version": 1, "owner": OWNER})
    daemon.status_answers = itertools.repeat(error)
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("BACKEND_UNAVAILABLE", 3)


def test_any_other_status_refusal_is_daemon_error_exit_3(tmp_path, serving):
    daemon = serving({"version": 1, "owner": OWNER})
    daemon.status_answers = itertools.repeat(DaemonRequestError("CALLER_NOT_AUTHORIZED", "not this caller"))
    refusal = _refusal(tmp_path)
    assert (refusal.code, refusal.exit_code) == ("DAEMON_ERROR", 3)


def test_owners_that_differ_between_two_daemon_answers_are_refused_after_the_drain_budget(tmp_path, serving):
    daemon = serving({"version": 1, "owner": OWNER}, ping_owner=OWNER)
    daemon.status_answers = itertools.cycle([OTHER, OWNER])
    with pytest.raises(StartupRefusal) as info:
        _reopen(tmp_path, drain=0.3)
    assert info.value.code == "PRINCIPAL_CONFIG_MISMATCH"
    assert str(info.value) == "the home owner changed while reopening"


def test_an_unreadable_home_while_reopening_is_daemon_error(tmp_path, serving):
    serving("{not json")
    with pytest.raises(Exception) as info:
        _reopen(tmp_path)
    assert getattr(info.value, "code", None) == "DAEMON_ERROR"
