"""However a subscription ends, its places in the daemon are free again (#2722).

- A subscription holds two places: one of 64 client connections and, once it is
  admitted, one of 32 subscriptions. Both must be free after every ending.
- The server, the client and the socket or named pipe are real. The hub's frame
  builder fails on request here: before the first frame for a caller that asked for
  ``agents``, and in the middle of the stream for one that asked for ``groups``.
"""

import json
import threading
import time
from contextlib import ExitStack

import pytest

from mobe.core.app.application.messaging.subscription import hub as subscription_hub
from mobe.core.edge.api.ipc import server as ipc_server
from mobe.kernel import connect_local_ipc
from tests.daemon.conversations.group_messages.group_message_support import OWNER, group_daemon
from tests.daemon.ipc.subscription.test_subscription import read_frame, request, serving
from tests.support.golden.app import golden_daemon as golden_daemon


def until(condition, seconds=3.0):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.002)
    return condition()


def free_connections(app):
    taken = 0
    while app._ipc_client_slots.acquire(blocking=False):
        taken += 1
    if taken:
        app._ipc_client_slots.release(taken)
    return taken


def all_free(app):
    return not app._subscriptions._active and free_connections(app) == ipc_server._IPC_MAX_CLIENTS


def refusal(app, **params):
    with request(app, params={"from": OWNER, **params}, serverStream=True) as stream:
        return read_frame(stream)["error"]["code"]


def read_then_leave(app):
    with request(app, serverStream=True) as stream:
        assert read_frame(stream)["result"]["reason"] == "open"


def leave_before_the_first_frame(app):
    with request(app, serverStream=True):
        pass


def caller_is_not_the_owner(app):
    assert refusal(app, **{"from": "user:someone-else"}) == "SENDER_NOT_AUTHENTICATED"


def request_is_not_valid(app):
    assert refusal(app, conversationId="../file") == "INVALID_ARGUMENT"


def first_frame_fails(app):
    assert refusal(app, agents=True) == "DAEMON_UNAVAILABLE"


def later_frame_fails(app):
    with request(app, params={"from": OWNER, "groups": True}, serverStream=True) as stream:
        assert read_frame(stream)["result"]["reason"] == "open"
        app._subscriptions.groups_changed()
        assert stream.recv(1) == b""


def connect_and_say_nothing(app):
    with connect_local_ipc(app.socket_path, timeout=2):
        pass


def send_half_a_request(app):
    with connect_local_ipc(app.socket_path, timeout=2) as connection:
        connection.sendall(b'{"version": 1, "method": "daemon.subs')


ENDINGS = (read_then_leave, leave_before_the_first_frame, caller_is_not_the_owner, request_is_not_valid,
           first_frame_fails, later_frame_fails, connect_and_say_nothing, send_half_a_request)


@pytest.fixture
def app(golden_daemon, monkeypatch):
    build = subscription_hub.Subscription._frame

    def frame(self, *args):
        if self.agents or (self.groups and self._seq):
            raise RuntimeError("the frame cannot be built")
        return build(self, *args)

    monkeypatch.setattr(subscription_hub.Subscription, "_frame", frame)
    return group_daemon(golden_daemon, monkeypatch).app


def test_a_hundred_subscriptions_leave_every_place_free(app):
    limit = subscription_hub.CAPACITY
    with serving(app):
        with ExitStack() as held:
            for _ in range(limit):
                stream = held.enter_context(request(app, serverStream=True))
                assert read_frame(stream)["result"]["reason"] == "open"
            assert refusal(app) == "DAEMON_UNAVAILABLE"
        for index in range(100 - limit - 1):
            assert until(lambda: len(app._subscriptions._active) < limit // 2)
            ENDINGS[index % len(ENDINGS)](app)
        with request(app, method="ping", params={}) as ordinary:
            assert read_frame(ordinary)["result"]["epoch"] == app.epoch
        assert until(lambda: all_free(app)), (len(app._subscriptions._active), free_connections(app))


def test_a_client_that_stays_but_stops_reading_or_writing_is_let_go(app, monkeypatch):
    write = ipc_server._write_ipc_response
    monkeypatch.setattr(ipc_server, "_IPC_CLIENT_IDLE_TIMEOUT", 0.5)
    monkeypatch.setattr(ipc_server, "_write_ipc_response",
                        lambda *args, **options: write(*args, **{**options, "timeout": 0.5}))
    document = "c.conversationoneaaaaaaaaaaa"
    monkeypatch.setattr(app, "open_subscription", lambda params, *, authorize, internal, agent_list: app._subscriptions.open(
        document=document, root=None, state=app._subscription_state, authorize=lambda: None))

    def notified_until_free():
        app._subscriptions.history(document)
        return all_free(app)

    with serving(app):
        with connect_local_ipc(app.socket_path, timeout=2) as half:
            half.sendall(b'{"version": 1')
            assert until(lambda: free_connections(app) < ipc_server._IPC_MAX_CLIENTS)
            assert until(lambda: all_free(app))
        with request(app, serverStream=True) as stream:
            assert read_frame(stream)["result"]["reason"] == "open"
            assert until(notified_until_free, 15)


def test_unread_bytes_from_a_client_that_left_do_not_keep_its_place(app, monkeypatch):
    monkeypatch.setattr(subscription_hub, "HEARTBEAT_SECONDS", 0.5)
    with serving(app):
        with request(app, serverStream=True) as stream:
            assert read_frame(stream)["result"]["reason"] == "open"
            stream.sendall(json.dumps({"unexpected": True}).encode())
        assert until(lambda: all_free(app))


@pytest.mark.parametrize("step", ["build", "start"])
def test_a_worker_thread_that_cannot_be_created_keeps_no_place(app, monkeypatch, step):
    class Connection:
        closed = False

        def close(self):
            self.closed = True

    def exhausted(*_args, **_options):
        raise RuntimeError("can't start new thread")

    connection = Connection()
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "__init__" if step == "build" else "start", exhausted)
        with pytest.raises(RuntimeError, match="can't start new thread"):
            app._start_ipc_client(connection)
    assert connection.closed
    assert free_connections(app) == ipc_server._IPC_MAX_CLIENTS
    assert not (app._ipc_clients or app._ipc_client_states or app._ipc_client_threads)
