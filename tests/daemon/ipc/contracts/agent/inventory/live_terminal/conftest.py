"""A terminal host that ends programs, and a look at the check before a start (#2951).

- Ending a terminal ends its process in this host, as hc promises.  ``stubborn`` keeps the
  program and its terminal alive, and a live terminal cannot be removed; ``forgets`` drops the terminal and keeps the program.
- ``checked`` holds, for each start, what ``check_member`` saw in the terminal host and how
  it ended.  A case without it says nothing about a start.
"""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from mobe.core.app.application.actors import agent_start
from mobe.core.app.application.actors.agent_start import preflight
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.kernel import DaemonRequestError
from tests.daemon.routing.presence import restart_world
from tests.daemon.routing.presence.restart_world import World
from tests.daemon.terminals.fake_hc.server import _FakeError


class EndingHost(restart_world.Host):
    """A host in which the end of a terminal ends its program."""

    stubborn = False
    forgets = False

    def _dispatch(self, method: str, params: Any, stream: Any) -> Any:
        if method == "terminal.rm" and self._terminals[str(params["terminal"])].state == "live":
            raise _FakeError("invalid_state", "the terminal is live")
        return super()._dispatch(method, params, stream)

    def _finish(self, address: str, *how: Any) -> None:
        if self.stubborn:
            return
        super()._finish(address, *how)
        if self.forgets:
            return
        for program in self.programs:
            if program.pid == self._terminals[address].pid:
                program.kill()
                program.wait()


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list[Any]:
    """The waits of a stop, one second at most; a product without the piece has none, and its cases fail by what it does."""
    counted: list[Any] = []
    try:
        from mobe.core.app.terminals import member_end
    except ImportError:
        return counted
    monkeypatch.setattr(member_end, "END_SECONDS", 1.0)
    wait = member_end._wait_until_ended
    monkeypatch.setattr(member_end, "_wait_until_ended", lambda *args: (counted.append(args), wait(*args))[1])
    return counted


@pytest.fixture
def checked(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    check = preflight.check_member

    class Seeing(HcClient):
        def terminal_list(self, **options: Any) -> Any:
            rows = super().terminal_list(**options)
            seen[-1]["terminals"] = [(row.labels.get("mobe.member"), row.state) for row in rows]
            return rows

    def checking(app: Any, agent: Any, spec: Any, *rest: Any, **options: Any) -> None:
        seen.append({"member": spec.member, "terminals": "not asked", "ended": "passed"})
        try:
            check(app, agent, spec, *rest, **options)
        except DaemonRequestError as error:
            seen[-1]["ended"] = error.code
            raise

    monkeypatch.setattr(preflight, "HcClient", Seeing)
    monkeypatch.setattr(agent_start, "check_member", checking)
    return seen


@pytest.fixture
def world(checked, tmp_path_factory, monkeypatch):
    monkeypatch.setattr(restart_world, "Host", EndingHost)
    world = World(tmp_path_factory.mktemp("hc"), others=("reader",))
    monkeypatch.setattr(shutil, "which", lambda name: {"claude": world.row.command[0]}.get(name))
    yield world
    world.close()
