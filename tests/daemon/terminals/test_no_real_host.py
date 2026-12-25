"""The guard in ``tests/daemon/conftest.py``: no daemon test reaches the real hc by accident.

The download itself is replaced here, so a missing guard shows as a failed case and
never as a download.
"""

from __future__ import annotations

import sys

import pytest

from mobe.core.app.terminals import HcAcquisitionError, load_bundled_hc_lock
from mobe.core.app.terminals.acquisition import extract
from mobe.core.app.terminals.supervisor.supervisor import HcStartFailedError, PrivateCoreSupervisor
from mobe.kernel import hc_core_socket_path
from tests.daemon.terminals.fake_hc.server import FakeHcServer


@pytest.fixture
def downloads(monkeypatch) -> list[object]:
    asked: list[object] = []

    def download(target, *_args, **_options):
        asked.append(target)
        raise RuntimeError("the test reached the download")

    monkeypatch.setattr(extract, "download_hc_archive", download)
    return asked


@pytest.fixture
def make_supervisor(tmp_path_factory):
    built: list[PrivateCoreSupervisor] = []

    def make(**options) -> PrivateCoreSupervisor:
        lock = load_bundled_hc_lock()
        built.append(PrivateCoreSupervisor(tmp_path_factory.mktemp("hc"), lock=lock, startup_timeout=0.2, **options))
        return built[-1]

    yield make
    for supervisor in built:
        supervisor.close_for_daemon_shutdown()


def test_nothing_is_installed_after_the_stand_in_host_closed(make_supervisor, downloads) -> None:
    supervisor = make_supervisor()
    lock = supervisor.lock
    with FakeHcServer(hc_core_socket_path(supervisor.home), version=lock.version, generation=lock.generation):
        supervisor.ensure_running()
    with pytest.raises(HcAcquisitionError, match="must not install"):
        supervisor.ensure_running()
    assert not downloads


def test_a_program_that_is_there_is_not_started(make_supervisor) -> None:
    supervisor = make_supervisor(acquirer=lambda: sys.executable)
    with pytest.raises(HcStartFailedError):
        supervisor.ensure_running()
    with pytest.raises(OSError, match="must not start"):
        supervisor._restart_runner((sys.executable, "-c", "pass"), {})


def test_a_test_that_names_it_has_the_real_defaults(real_terminal_host, make_supervisor, downloads) -> None:
    supervisor = make_supervisor()
    with pytest.raises(RuntimeError, match="reached the download"):
        supervisor.viewer_executable()
    assert len(downloads) == 1
    started = supervisor._launcher((sys.executable, "-c", "pass"), {})
    assert started.wait(30) == 0
