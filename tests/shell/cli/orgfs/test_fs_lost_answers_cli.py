"""``mobe org fs`` writes whose answer was lost, over a real local socket (#1672).

The kernel client sends each command to a small daemon stand-in.  It records
the request it received and then loses the answer: ``close`` ends the
connection, ``silent`` keeps it open past the client timeout and ``garbage``
answers with a line that is not JSON.  The stand-in serves one connection at
a time, in order: a last request sent by the test itself therefore proves that
everything the command sent before it has been recorded.
"""

from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mobe.cli.runtime.entry import app
from mobe.kernel import connect_local_ipc, ipc_errors, listen_local_ipc

_WAIT_SECONDS = 20.0
_LAST_REQUEST = "test.last_request"
_DIRECTORY = "ls <space> <directory>"
_MEMBERS = "member list <space>"
_WRITES = [
    (["space", "create", "team"], "orgfs.create", "space list"),
    (["write", "space-1", "a", "text"], "orgfs.write", "read <space> <node>"),
    (["import", "space-1", "a", "SOURCE"], "orgfs.import", _DIRECTORY),
    (["mkdir", "space-1", "d"], "orgfs.mkdir", _DIRECTORY),
    (["mv", "space-1", "a", "b"], "orgfs.move", _DIRECTORY),
    (["rm", "space-1", "a"], "orgfs.remove", "trash list <space>"),
    (["rm", "space-1", "a", "--permanent"], "orgfs.remove", _DIRECTORY),
    (["trash", "restore", "space-1", "a"], "orgfs.restore", _DIRECTORY),
    (["member", "invite", "space-1", "user:reader"], "orgfs.invite", _MEMBERS),
    (["member", "remove", "space-1", "user:reader"], "orgfs.remove_member", _MEMBERS),
]


@pytest.fixture
def socket_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path))
    monkeypatch.setenv("MOBE_DAEMON_AUTOSTART", "0")
    with tempfile.TemporaryDirectory(prefix="lost-") as directory:
        path = Path(directory) / "d.sock"
        monkeypatch.setattr("mobe.cli.commands.common.support._service_socket_path", lambda: path)
        yield path


@pytest.fixture
def lose_answers(
    socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str], Callable[[], list[str]]]]:
    stopped = threading.Event()
    last_request_seen = threading.Event()
    received: list[str] = []
    threads: list[threading.Thread] = []
    listener = listen_local_ipc(socket_path)
    listener.settimeout(0.05)

    def serve(loss: str) -> None:
        while not stopped.is_set():
            try:
                stream, _peer = listener.accept()
            except TimeoutError:
                continue
            with stream:
                stream.settimeout(_WAIT_SECONDS)
                line = b""
                while not line.endswith(b"\n"):
                    chunk = stream.recv(64 * 1024)
                    assert chunk, "a connection ended before its request was complete"
                    line += chunk
                method = json.loads(line)["method"]
                if method == _LAST_REQUEST:
                    last_request_seen.set()
                    continue
                received.append(method)
                if loss == "garbage":
                    stream.sendall(b"not json\n")
                elif loss == "silent":
                    assert stream.recv(1) == b""

    def all_received() -> list[str]:
        with connect_local_ipc(socket_path, _WAIT_SECONDS) as client:
            client.sendall(json.dumps({"method": _LAST_REQUEST}).encode() + b"\n")
            assert last_request_seen.wait(_WAIT_SECONDS)
        return list(received)

    def start(loss: str) -> Callable[[], list[str]]:
        seconds = "0.3" if loss == "silent" else str(_WAIT_SECONDS)
        monkeypatch.setenv("MOBE_IPC_ROUNDTRIP_SECONDS", seconds)
        threads.append(threading.Thread(target=serve, args=(loss,), daemon=True))
        threads[0].start()
        return all_received

    try:
        yield start
    finally:
        stopped.set()
        for thread in threads:
            thread.join(_WAIT_SECONDS)
            assert not thread.is_alive()
        listener.close()


def _run(args: list[str], tmp_path: Path) -> dict[str, object]:
    source = tmp_path / "source.bin"
    source.write_bytes(b"content")
    command = [str(source) if arg == "SOURCE" else arg for arg in args]
    result = CliRunner().invoke(app, ["org", "fs", *command, "--json"])
    assert result.exit_code == 1, result.output
    answer = json.loads(result.stdout)
    assert answer["ok"] is False
    return answer


@pytest.mark.parametrize("loss", ["close", "silent", "garbage"])
@pytest.mark.parametrize("args, method, check", _WRITES)
def test_a_write_whose_answer_was_lost_names_its_check(
    lose_answers, tmp_path, args, method, check, loss
) -> None:
    all_received = lose_answers(loss)
    answer = _run(args, tmp_path)
    command = f"mobe org fs {check}"
    assert all_received() == [method]
    assert answer["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert answer["data"] == {"commitState": "unknown", "nextSteps": [command]}
    removed = " A node that is no longer listed was removed." if "--permanent" in args else ""
    assert answer["error"] == (
        f"The OrgFS write outcome is unknown.{removed} Check with `{command}`."
    )


@pytest.mark.parametrize("args, method, check", _WRITES)
def test_a_write_that_was_not_sent_is_not_reported_as_unknown(
    socket_path, tmp_path, args, method, check
) -> None:
    answer = _run(args, tmp_path)
    assert answer["code"] == ipc_errors.DAEMON_UNAVAILABLE
    assert f"cannot connect to the Harness daemon socket {socket_path}" in answer["error"]


@pytest.mark.parametrize(
    "loss, code",
    [
        ("close", ipc_errors.DAEMON_DISCONNECTED),
        ("silent", ipc_errors.IPC_TIMEOUT),
        ("garbage", "INVALID_JSON"),
    ],
)
def test_a_read_whose_answer_was_lost_keeps_its_own_error(
    lose_answers, tmp_path, loss, code
) -> None:
    all_received = lose_answers(loss)
    assert _run(["ls", "space-1"], tmp_path)["code"] == code
    assert all_received() == ["orgfs.ls"]
