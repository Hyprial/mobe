"""An error nobody expected fails that one request; the lifecycle port goes on serving the next.

The port has one thread per domain. Before this, anything raised outside the wait for the domain ended that thread,
and every later start and stop stayed queued. Each case raises at another place, then sends a second request.
A member whose state cannot be read counts as not running, so that nothing is launched on a guess.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.lifecycle.atomic_lifecycle_ports import HarnessLifecycleDomainPort
from mobe.core.app.terminals.members import member_may_run
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import HarnessLaunchSpec, PortAdmission, ipc_errors
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.missing_program.test_missing_program import path_without as path_without


def _raise():
    raise RuntimeError("nobody expected this")


@pytest.mark.parametrize("place", ["running-check", "submit", "completion"])
def test_the_port_refuses_that_request_and_serves_the_next(path_without, place):
    path_without("claude")
    published, calls = [], []

    def first(at):
        calls.append(at)
        return at == place and calls.count(at) == 1

    def may_run(spec):
        if first("running-check"):
            _raise()
        return True

    def submit(request):
        if first("submit"):
            _raise()
        if place == "completion" and request.correlation_id == "one":
            return PortAdmission.ACCEPTED
        return PortAdmission.CLOSING

    port = HarnessLifecycleDomainPort(
        failure_control=None, may_run=may_run, domain="harness",
        router=SimpleNamespace(publish=lambda event, **_: published.append(event)),
        generation=lambda: 1, version=lambda: 1, submit_domain=submit, wait_domain=lambda *_: object(),
        retire_receipt=lambda *_: True, confirm_receipt_retired=lambda *_: None,
    )
    payload = object.__new__(EnsureHarnessCommand)
    object.__setattr__(payload, "spec", SimpleNamespace(harness="claude", command=None))
    for name in ("one", "two"):
        request = SimpleNamespace(payload=payload, correlation_id=name, attempt_token=name)
        assert port.submit(request) is PortAdmission.ACCEPTED

    wait_until(lambda: len(published) == 2, timeout=3)
    assert [event.correlation_id for event in published] == ["one", "two"]
    assert published[0].code == ipc_errors.LIFECYCLE_DOMAIN_FAILED
    kind = "TypeError" if place == "completion" else "RuntimeError"
    assert kind in published[0].detail and "nobody expected" not in published[0].detail
    assert "again" in published[0].detail
    assert published[1].code == "PORT_CLOSING"
    assert port.drain(3)


@pytest.mark.parametrize(("broken", "terminal", "expected"), [
    ("status", TerminalEvidence.UNKNOWN, True),
    ("status", None, False),
    ("snapshot", None, False),
    ("agents", None, False),
])
def test_a_member_whose_state_cannot_be_read_is_answered(broken, terminal, expected):
    logged = []

    def snapshot(key):
        if broken == "snapshot":
            _raise()
        return () if terminal is None else (SimpleNamespace(evidence=terminal),)

    app = SimpleNamespace(
        _harnesses=SimpleNamespace(status=_raise if broken == "status" else lambda: ()),
        agents=SimpleNamespace(get=lambda name: _raise() if broken == "agents" else SimpleNamespace(agent_id="a.one")),
        _member_terminal_supervisor=SimpleNamespace(member_snapshot=snapshot),
        _log=lambda *args, **fields: logged.append(fields),
    )
    assert member_may_run(app, HarnessLaunchSpec("claude", "worker", False)) is expected
    assert [fields["errorType"] for fields in logged] == ["RuntimeError"]
