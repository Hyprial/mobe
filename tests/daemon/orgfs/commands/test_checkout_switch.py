"""Issue #2371: the answer to turning a checkout on or off matches what is there."""

from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time

import pytest

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition import checkout as switch_module
from mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary import _CheckoutTicket
from mobe.core.edge.adapters.storage.replicated_spaces.projection.checkout import (
    ORGFS_CHECKOUT_STATUS_FILE,
    make_checkout_writable,
)
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.kernel.impl.ipc.client import _default_request_timeout


def _open_runtime(state: Path) -> OrgFsRuntime:
    return OrgFsRuntime(
        state,
        node_id="node-a",
        author="user:a",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
    )


class _Space:
    def __init__(self, state: Path) -> None:
        self.runtime = _open_runtime(state)
        self.id = self.runtime.facade.create_space("shared").space_id
        self.write("a.txt")
        self.write("busy.txt")
        self.root = Path(str(self.switch(True)["path"]))

    def write(self, name: str) -> None:
        self.runtime.facade.write_text(self.id, name, "one")

    def switch(self, enabled: bool) -> dict[str, object]:
        return self.runtime.checkout(self.id, enabled)

    def names(self) -> set[str]:
        return {path.name for path in self.root.iterdir()} - {ORGFS_CHECKOUT_STATUS_FILE}

    def configured(self) -> bool:
        return self.id in json.loads(self.runtime._checkout_config.read_text(encoding="utf-8"))["spaces"]

    def follows_a_change(self) -> bool:
        self.write("later.txt")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if (self.root / "later.txt").exists():
                return True
            time.sleep(0.05)
        return False


@pytest.fixture
def space(tmp_path: Path) -> Iterator[_Space]:
    made = _Space(tmp_path / "state")
    yield made
    made.runtime.close()
    make_checkout_writable(made.root)


def _is_on(space: _Space) -> None:
    assert space.names() == {"a.txt", "busy.txt"}
    for name in space.names():
        assert not (space.root / name).stat().st_mode & stat.S_IWUSR
    assert space.configured()
    assert space.follows_a_change()


def test_a_checkout_that_could_not_be_removed_stays_on(space: _Space, monkeypatch: pytest.MonkeyPatch) -> None:
    unlink = os.unlink

    def refuse_busy(name: str, *args: object, **kwargs: object) -> None:
        if os.path.basename(name) == "busy.txt":
            error = PermissionError(13, "refused")
            error.winerror = 32
            raise error
        unlink(name, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(os, "unlink", refuse_busy)
        with pytest.raises(OrgFsError, match="still on.*file in it open.*turn the checkout off again.*refused"):
            space.switch(False)
        _is_on(space)

    assert space.switch(False)["enabled"] is False
    assert not space.root.exists()
    assert not space.configured()


def test_an_open_file_never_leaves_part_of_the_checkout(space: _Space) -> None:
    with (space.root / "busy.txt").open("rb"):
        try:
            space.switch(False)
        except OrgFsError:
            _is_on(space)
        else:
            assert not space.root.exists()
            assert not space.configured()

    space.switch(False)
    assert not space.root.exists()
    assert not space.configured()


def _hold_an_update(space: _Space) -> threading.Event:
    owner = space.runtime._checkouts[space.id]
    entered, release = threading.Event(), threading.Event()
    scan = owner.manager._scan_tree

    def slow_scan() -> object:
        entered.set()
        assert release.wait(60)
        return scan()

    owner.manager._scan_tree = slow_scan
    owner.request_reconcile()
    assert entered.wait(10)
    return release


def _queued(space: _Space, count: int) -> None:
    """Wait until ``count`` requests are known and the first one is running."""

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        queue = list(space.runtime._checkout_queues.get(space.id, ()))
        if len(queue) == count and queue[0].running:
            return
        time.sleep(0.01)
    raise AssertionError("the requests did not arrive")


@pytest.mark.parametrize("wanted", [(False, True), (False, True, False), (False, True, False, True)])
def test_the_last_request_decides_while_an_update_runs(space: _Space, wanted: tuple[bool, ...]) -> None:
    answers: dict[int, object] = {}
    release = _hold_an_update(space)

    def ask(position: int, value: bool) -> None:
        answers[position] = space.switch(value)["enabled"]

    requests = [threading.Thread(target=ask, args=item) for item in enumerate(wanted)]
    for count, request in enumerate(requests, start=1):
        request.start()
        _queued(space, count)
    release.set()
    for request in requests:
        request.join(30)

    assert answers == dict(enumerate(wanted))
    if wanted[-1]:
        _is_on(space)
    else:
        assert not space.root.exists()
        assert not space.configured()
    assert space.runtime._checkout_queues == {}


def test_waiting_requests_give_up_and_leave_other_spaces_alone(
    space: _Space, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = 3.0
    monkeypatch.setattr(switch_module, "CHECKOUT_SWITCH_WAIT_SECONDS", limit)
    other = space.runtime.facade.create_space("other").space_id
    release = _hold_an_update(space)
    refused: list[tuple[str, float]] = []

    def turn_on() -> None:
        began = time.monotonic()
        try:
            space.switch(True)
        except OrgFsError as error:
            refused.append((f"{error.code}: {error.message}", time.monotonic() - began))

    stuck = threading.Thread(target=lambda: space.switch(False))
    waiting = [threading.Thread(target=turn_on) for _ in range(6)]
    try:
        stuck.start()
        _queued(space, 1)
        for request in waiting:
            request.start()
        _queued(space, 7)
        assert Path(str(space.runtime.checkout(other, True)["path"])).is_dir()
        assert space.runtime.checkout(other, False)["enabled"] is False
        assert refused == []
        for request in waiting:
            request.join(20)
        assert len(refused) == 6
        for text, waited in refused:
            assert text.startswith("unavailable")
            assert "Nothing was changed" in text
            assert limit * 0.9 <= waited < limit + 5
    finally:
        release.set()
        stuck.join(30)
    assert not space.root.exists()
    assert not space.configured()


def test_a_request_that_gave_up_never_runs(space: _Space) -> None:
    late = _CheckoutTicket(deadline=time.monotonic() - 1)
    space.runtime._checkout_queues[space.id] = [late]
    with pytest.raises(OrgFsError, match="Nothing was changed"):
        space.runtime._checkout_sync(space.id, False, late)

    withdrawn = _CheckoutTicket(deadline=time.monotonic() + 60)
    space.runtime._checkout_queues.clear()
    with pytest.raises(OrgFsError, match="Nothing was changed"):
        space.runtime._checkout_sync(space.id, False, withdrawn)
    _is_on(space)


def test_a_client_is_still_waiting_when_a_request_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_IPC_ROUNDTRIP_SECONDS", raising=False)
    assert switch_module.CHECKOUT_SWITCH_WAIT_SECONDS < _default_request_timeout("orgfs.checkout")


def test_a_checkout_that_cannot_be_turned_on_again_stays_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _Space(tmp_path / "state")
    other = space.runtime.facade.create_space("other").space_id
    manager = space.runtime._checkouts[space.id].manager

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(5, "input/output error")

    with monkeypatch.context() as patched:
        patched.setattr(manager, "disable", refuse)
        patched.setattr(manager, "reconcile", refuse)
        with pytest.raises(OrgFsError, match="still on but may be incomplete"):
            space.switch(False)
        space.runtime.checkout(other, True)
        assert space.configured()
    space.runtime.close()

    runtime = _open_runtime(tmp_path / "state")
    try:
        assert space.names() == {"a.txt", "busy.txt"}
        assert space.id in runtime._checkouts
        runtime.checkout(space.id, False)
        runtime.checkout(other, False)
    finally:
        runtime.close()


_KILLED = """
import os, sys
from pathlib import Path
from tests.daemon.orgfs.commands.test_checkout_switch import _Space

space = _Space(Path(sys.argv[1]))
print(space.id, flush=True)
unlink = os.unlink

def die_after_one(*args, **kwargs):
    unlink(*args, **kwargs)
    os._exit(9)

os.unlink = die_after_one
space.switch(False)
"""


def test_a_daemon_killed_while_turning_off_completes_the_checkout_at_the_next_start(tmp_path: Path) -> None:
    state = tmp_path / "state"
    killed = subprocess.run(
        [sys.executable, "-c", _KILLED, str(state)],
        cwd=Path(__file__).parents[4],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(["src", "."])},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert killed.returncode == 9, killed.stderr
    space_id = killed.stdout.split()[-1]
    root = state / "orgfs" / "spaces" / space_id / "checkout"
    left = {path.name for path in root.iterdir()}
    assert not {"a.txt", "busy.txt", ORGFS_CHECKOUT_STATUS_FILE} <= left

    runtime = _open_runtime(state)
    try:
        assert space_id in runtime._checkouts
        assert {path.name: path.read_text() for path in root.glob("*.txt")} == {"a.txt": "one", "busy.txt": "one"}
        assert not (root / "a.txt").stat().st_mode & stat.S_IWUSR
        assert runtime.checkout(space_id, False)["enabled"] is False
        assert not root.exists()
    finally:
        runtime.close()
