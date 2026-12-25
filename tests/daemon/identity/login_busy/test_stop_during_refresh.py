"""A normal stop while a login refresh is running must not cost the login (#2557).

The order is fixed: the service has rotated the token and holds its answer, then the real application closes and
ends its process.  The answer arrives some seconds after the stop has begun, later than a stop without the wait
needs, or it never arrives.  Times are taken inside the process that stops; an upper bound is only there to tell
a limited wait from an endless one, so it is wide.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.bootstrap.exit_independence import process_exit_owned
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.shutdown.steps import finish_login_refresh, stop_mailbox_worker
from mobe.core.domain.cells.kinds.org.network.request.worker import OrgRequestMailboxWorker
from mobe.core.domain.cells.kinds.user.onboarding.credentials import refresh
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.identity import IdentityCredentialService
from mobe.kernel import DAEMON_CLOSE_STEP_BUDGETS

from .support import CLIENTS, Issuer, intent, registry_call

LIMIT = dict(DAEMON_CLOSE_STEP_BUDGETS)["org-request-mailbox-worker"]
SLOW = 25
_PROGRAM = textwrap.dedent("""
    import sys, threading, time
    from pathlib import Path
    from types import SimpleNamespace
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.daemon_wiring import daemon_dependencies
    from tests.daemon.identity.login_busy.support import action_call

    home, issuer, how = Path(sys.argv[1]), SimpleNamespace(url=sys.argv[2]), sys.argv[3]
    app = DaemonApplication(state_dir=home / "state", socket_path=home / "d.sock", mobe_home=home,
                            node_id="node-stop", **daemon_dependencies())
    app._owns_process_exit = True
    output_lock = threading.Lock()

    def print_line(*parts):
        with output_lock:
            sys.stdout.write(" ".join(map(str, parts)) + "\\n")
            sys.stdout.flush()

    def refresh_now():
        try:
            print_line("REFRESH", action_call(home, issuer, timeout=90)())
        except Exception as error:
            print_line("REFRESH", error.code)

    if how == "early":
        app._direct_messages = SimpleNamespace(close=refresh_now)
    else:
        threading.Thread(target=refresh_now, daemon=True).start()
    sys.stdin.readline()
    print_line("STOPPING")
    app.stop_event.set()
    began = time.monotonic()
    if how == "logout-first":
        app._shutdown_completed_steps = set()
        app._close(final=False)
        assert "org-request-mailbox-worker" in app._shutdown_completed_steps
    app._close(final=True)
    print_line("TOOK", time.monotonic() - began)
    app._finish_shutdown_and_leave({}, owned=True)
""")


def stop_application(issuer: Issuer, home: Path, how: str, answer_after: float | None = None) -> tuple[float, str]:
    """Stop the real application in its own process; return how long its close took and what it printed.

    Read STOPPING without buffering so later output stays in the pipe for communicate().
    """

    rotated, release = threading.Event(), threading.Event()

    def held():
        with issuer.lock:
            token = issuer.token_calls[-1]
        answer = issuer.accept(token)
        rotated.set()
        assert release.wait(120)
        return answer

    if how != "early":
        issuer.answers = [held]
    child = subprocess.Popen([sys.executable, "-c", _PROGRAM, str(home), issuer.url, how], bufsize=0,
                             cwd=Path(__file__).parents[4],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        if how != "early":
            assert rotated.wait(60), "the refresh never reached the service"
            assert intent(home).exists()
        child.stdin.write(b"stop\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == b"STOPPING"
        if answer_after is not None:
            threading.Timer(answer_after, release.set).start()
        raw_out, raw_err = child.communicate(timeout=100)
        out, err = raw_out.decode(), raw_err.decode()
        assert child.returncode == 0, err[-2000:]
        took = [line for line in out.splitlines() if line.startswith("TOOK ")]
        assert len(took) == 1, out
        return float(took[0].split()[1]), out
    finally:
        release.set()
        child.kill()


@pytest.mark.parametrize("how", ["stop", "logout-first"])
def test_a_normal_stop_lets_the_running_refresh_finish(tmp_path: Path, how: str) -> None:
    """Also when a logout turns into a final stop, whose second close does not repeat the worker step."""

    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        stop_application(issuer, home, how, 1.5)
        assert not intent(home).exists()
        assert registry_call(home, issuer)() == ()


def test_a_service_that_never_answers_delays_the_stop_only_up_to_the_limit(tmp_path: Path) -> None:
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        took, _out = stop_application(issuer, home, "stop")
        assert LIMIT <= took < LIMIT + SLOW
        assert intent(home).exists()


def test_a_refresh_is_refused_from_the_first_steps_of_the_stop(tmp_path: Path) -> None:
    """The attempt comes from a resource that closes long before the mailbox worker."""

    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        _took, out = stop_application(issuer, home, "early")
        assert "REFRESH REFRESH_STOPPED" in out.splitlines()
        assert issuer.token_calls == []
        assert not intent(home).exists()
        assert registry_call(home, issuer)() == ()


@pytest.mark.parametrize("name", CLIENTS)
def test_a_stop_starts_no_new_refresh_and_keeps_the_login(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[object] = []
    discover = OidcClient.fetch_endpoints

    def counted(self, *args, **kwargs):
        asked.append(args)
        return discover(self, *args, **kwargs)

    monkeypatch.setattr(OidcClient, "fetch_endpoints", counted)
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        IdentityCredentialService.settle_login_refresh(home, LIMIT)
        with pytest.raises(Exception) as caught:
            CLIENTS[name](home, issuer)()
        error = caught.value
        word = getattr(error, "detail", None) or getattr(error, "reason", None) or error.code
        assert word == ("REFRESH_STOPPED" if name == "action" else "issuer-unreachable"), repr(error)
        assert asked == []
        assert issuer.token_calls == []
        assert not intent(home).exists()
        refresh._stopping.clear()
        CLIENTS["action"](home, issuer)()
        assert len(issuer.token_calls) == len(asked) == 1


class Flight:
    """A refresh in this process whose answer the service holds until ``release``."""

    def __init__(self, issuer: Issuer, home: Path) -> None:
        self.release = threading.Event()
        sent = threading.Event()

        def held():
            answer = issuer.accept(issuer.token_calls[-1])
            sent.set()
            assert self.release.wait(90)
            return answer

        issuer.answers = [held]
        self.thread = threading.Thread(target=CLIENTS["action"](home, issuer, timeout=80), daemon=True)
        self.thread.start()
        assert sent.wait(30)

    def end(self) -> None:
        self.release.set()
        self.thread.join(30)
        assert not self.thread.is_alive()


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The limits that the real wait is called with."""

    seen: list[float] = []
    real = IdentityCredentialService.settle_login_refresh

    def recorded(home: Path, timeout: float) -> None:
        seen.append(timeout)
        real(home, timeout)

    monkeypatch.setattr(IdentityCredentialService, "settle_login_refresh", staticmethod(recorded))
    return seen


def busy_worker(until: threading.Event, seconds: float) -> OrgRequestMailboxWorker:
    polling = threading.Event()

    def upkeep() -> None:
        polling.set()
        until.wait(seconds)

    worker = OrgRequestMailboxWorker(poll_org=lambda _space: None, upkeep=upkeep)
    worker.start()
    assert polling.wait(30)
    return worker


@pytest.mark.parametrize("answered", [True, False])
def test_the_refresh_gets_the_time_that_the_mailbox_worker_leaves(
    tmp_path: Path, answered: bool, waits: list[float],
) -> None:
    budget, used = (30.0 if answered else 3.0), 0.5
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        flight = Flight(issuer, home)
        worker = busy_worker(threading.Event(), used)
        application = SimpleNamespace(mobe_home=home, _org_request_mailbox_worker=worker)
        try:
            began = time.monotonic()
            stop_mailbox_worker(application, budget)
            left = budget - (time.monotonic() - began)
            assert not worker.is_running()
            assert application._org_request_mailbox_worker is None
            assert intent(home).exists()
            if answered:
                threading.Timer(0.5, flight.release.set).start()
            began = time.monotonic()
            finish_login_refresh(application, budget)
            took = time.monotonic() - began
            assert len(waits) == 1 and left <= waits[0] < budget
            assert intent(home).exists() is not answered
            assert took < budget if answered else waits[0] <= took < budget + SLOW
        finally:
            flight.end()


def test_a_worker_that_uses_the_whole_step_leaves_no_wait_for_the_refresh(
    tmp_path: Path, waits: list[float],
) -> None:
    """The worker still gets its whole time, and the step is not spent twice."""

    until = threading.Event()
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        flight = Flight(issuer, home)
        worker = busy_worker(until, 60)
        application = SimpleNamespace(mobe_home=home, _org_request_mailbox_worker=worker)
        try:
            stop_mailbox_worker(application, 1.0)
            assert worker.is_running()
            finish_login_refresh(application, 1.0)
            assert waits == [0.0]
            assert intent(home).exists()
        finally:
            until.set()
            flight.end()


def test_the_stop_of_one_home_does_not_touch_another(tmp_path: Path) -> None:
    with Issuer() as issuer:
        stopped, other = issuer.home(tmp_path, "stopped"), issuer.home(tmp_path, "other")
        flight = Flight(issuer, other)
        try:
            began = time.monotonic()
            IdentityCredentialService.settle_login_refresh(stopped, 60)
            assert time.monotonic() - began < SLOW
            assert intent(other).exists() and flight.thread.is_alive()
        finally:
            flight.end()
        assert CLIENTS["action"](other, issuer)() == "done"
        with pytest.raises(refresh.RefreshError):
            CLIENTS["action"](stopped, issuer)()


def test_a_process_that_goes_on_after_a_logout_can_refresh(tmp_path: Path) -> None:
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        application = DaemonApplication(state_dir=home / "state", socket_path=home / "d.sock", mobe_home=home,
                                        node_id="node-logout", **daemon_dependencies())
        application._exit_unless_logout = True
        assert process_exit_owned(application)
        application.stop_policy.note("auth-logout")
        assert not process_exit_owned(application)
        application.stop_event.set()
        application._close(final=process_exit_owned(application))
        assert CLIENTS["action"](home, issuer)() == "done"
        issuer.sign_in(home)
        assert CLIENTS["action"](home, issuer)() == "done"
        assert len(issuer.token_calls) == 2
