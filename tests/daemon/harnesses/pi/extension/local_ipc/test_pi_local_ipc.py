"""The shared Node local-IPC module against the frozen endpoint contract.

These tests drive the shipped ``pi_local_ipc.ts`` / ``pi_daemon_ipc.ts``
under plain ``node`` (>= 22.6 strips types natively):

* every endpoint-file sample in ``contract/wire/local-ipc-endpoint-samples.json``
  resolves or rejects exactly as the contract says, with ``platform`` forced
  to ``win32`` so non-Windows machines exercise the Windows branch;
* non-win32 platforms return the path untouched without reading anything;
* ``pi_daemon_ipc.callDaemon`` connects to the endpoint file's pipe name.
  Windows uses the pipe published by the kernel listener. On POSIX the
  Windows pipe name is one literal cwd-relative socket path.

Skipped when node is absent.
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.pi import PI_TERMINAL_EXTENSION
from tests.daemon.harnesses.pi.extension._pi_test_support import RecordingDaemon, node_environment

PI_LOCAL_IPC = PI_TERMINAL_EXTENSION.with_name("pi_local_ipc.ts")
PI_DAEMON_IPC = PI_TERMINAL_EXTENSION.with_name("pi_daemon_ipc.ts")
CONTRACT = (
    Path(__file__).resolve().parents[6] / "contract" / "wire"
)
SAMPLES = json.loads(
    (CONTRACT / "local-ipc-endpoint-samples.json").read_text(encoding="utf-8")
)

NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is required")

ACTOR = "agent:op:node-1:pi-worker"
SESSION_REF = "sess-local-ipc-1"
PIPE_SUFFIX = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
PIPE_NAME = "\\\\.\\pipe\\mobe-" + PIPE_SUFFIX

RESOLVE_DRIVER = """
import { resolveLocalIpcEndpoint } from "./pi_local_ipc.ts";

const [endpointPath, platform] = process.argv.slice(2);
try {
  process.stdout.write(
    JSON.stringify({ ok: true, endpoint: resolveLocalIpcEndpoint(endpointPath, platform) }) + "\\n",
  );
} catch (error) {
  process.stdout.write(JSON.stringify({ ok: false, error: String(error) }) + "\\n");
}
"""

CALL_DRIVER = """
Object.defineProperty(process, "platform", { value: "win32" });
const { callDaemon } = await import("./pi_daemon_ipc.ts");
try {
  const result = await callDaemon(
    "identity.whoami",
    { actor: process.env.MOBE_WORKER_ACTOR, sessionRef: process.env.MOBE_WORKER_SESSION_REF },
    false,
  );
  process.stdout.write(JSON.stringify({ ok: true, result }) + "\\n");
} catch (error) {
  process.stdout.write(JSON.stringify({ ok: false, error: String(error) }) + "\\n");
}
"""


def _stage(workdir: Path, driver_name: str, driver_source: str) -> None:
    for source in (PI_LOCAL_IPC, PI_DAEMON_IPC):
        shutil.copy(source, workdir / source.name)
    (workdir / driver_name).write_text(driver_source, encoding="utf-8")


def _run_node(workdir: Path, driver: str, *args: str, env: dict[str, str] | None = None) -> dict[str, object]:
    assert NODE is not None
    completed = subprocess.run(
        [NODE, driver, *args],
        cwd=workdir,
        env=node_environment(workdir, env),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip())


@pytest.mark.parametrize("case", SAMPLES["cases"], ids=lambda case: case["id"])
def test_win32_samples_resolve_or_reject(case: dict[str, object], tmp_path: Path) -> None:
    _stage(tmp_path, "resolve_driver.ts", RESOLVE_DRIVER)
    endpoint_file = tmp_path / "endpoint"
    endpoint_file.write_text(str(case["file"]), encoding="utf-8")
    payload = _run_node(tmp_path, "resolve_driver.ts", str(endpoint_file), "win32")
    if case["expect"] == "resolve":
        assert payload["ok"] is True, payload
        assert payload["endpoint"] == case["endpoint"]
    else:
        assert payload["ok"] is False, payload
        assert "invalid local Windows IPC endpoint" in str(payload["error"])


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_non_win32_returns_the_path_without_reading_it(
    platform: str, tmp_path: Path
) -> None:
    _stage(tmp_path, "resolve_driver.ts", RESOLVE_DRIVER)
    missing = tmp_path / "no-such-endpoint"
    payload = _run_node(tmp_path, "resolve_driver.ts", str(missing), platform)
    assert payload == {"ok": True, "endpoint": str(missing)}


def _whoami_response(frame: dict) -> dict:
    return {
        "version": 1,
        "id": frame.get("id"),
        "result": {"ok": True, "actor": frame["params"]["actor"], "sessionRegistered": True},
    }


@pytest.fixture
def win32_call_rig():
    with tempfile.TemporaryDirectory(prefix="pi-w32-") as directory:
        workdir = Path(directory)
        state_dir = workdir / "state"
        state_dir.mkdir()
        _stage(workdir, "call_driver.ts", CALL_DRIVER)
        listener_path = workdir / ("listener.sock" if sys.platform == "win32" else PIPE_NAME)
        daemon = RecordingDaemon(listener_path, _whoami_response)
        try:
            document = {"transport": "windows-pipe-v1", "pipe": PIPE_NAME}
            if sys.platform == "win32":
                document = json.loads(listener_path.read_text(encoding="utf-8"))
            endpoint = state_dir / "daemon.sock"
            endpoint.write_text(json.dumps(document), encoding="utf-8")
            yield workdir, daemon, endpoint
        finally:
            daemon.close()


def _call_whoami(workdir: Path) -> dict[str, object]:
    return _run_node(workdir, "call_driver.ts", env={
        "MOBE_WORKER_ACTOR": ACTOR,
        "MOBE_WORKER_SESSION_REF": SESSION_REF,
        "HARNESS_STATE_DIR": str(workdir / "state"),
    })


def test_win32_call_daemon_connects_to_the_pipe_name(win32_call_rig) -> None:
    workdir, daemon, _ = win32_call_rig
    payload = _call_whoami(workdir)
    assert payload["ok"] is True, payload
    result = payload["result"]
    assert isinstance(result, dict)
    assert result["actor"] == ACTOR
    assert result["sessionRegistered"] is True
    (frame,) = daemon.frames
    assert frame["method"] == "identity.whoami"
    assert frame["params"]["actor"] == ACTOR


def test_win32_call_daemon_rejects_an_invalid_endpoint_file(win32_call_rig) -> None:
    workdir, daemon, endpoint = win32_call_rig
    document = json.loads(endpoint.read_text(encoding="utf-8"))
    invalid_transport = "r15-fixture-invalid-transport"
    document["transport"] = invalid_transport
    endpoint_contents = json.dumps(document)
    endpoint.write_text(endpoint_contents, encoding="utf-8")
    payload = _call_whoami(workdir)
    assert payload["ok"] is False, payload
    error = payload["error"]
    assert isinstance(error, str)
    assert error == "Error: IPC_INVALID_ENDPOINT: invalid local daemon IPC endpoint"
    assert endpoint_contents not in error
    assert invalid_transport not in error
    assert str(endpoint) not in error
    assert f"{endpoint.parent}/{endpoint.name}" not in error
    assert daemon.frames == []


HOME_DRIVER = """
import { homedir } from "node:os";
import { daemonSocketPath } from "./pi_daemon_ipc.ts";

for (const name of ["HOME", "MOBE_HOME", "HARNESS_STATE_DIR", "HARNESS_SOCKET_PATH"]) {
  delete process.env[name];
}
const fallback = daemonSocketPath();
process.env.HARNESS_SOCKET_PATH = "explicit.sock";
const explicit = daemonSocketPath();
process.env.MOBE_HOME = process.argv[2];
const fromHome = daemonSocketPath();
process.env.HARNESS_STATE_DIR = process.argv[3];
const fromStateDir = daemonSocketPath();
process.stdout.write(JSON.stringify({ home: homedir(), fallback, explicit, fromHome, fromStateDir }));
"""


def test_daemon_socket_uses_node_home_when_no_location_is_provided(tmp_path: Path) -> None:
    _stage(tmp_path, "home_driver.ts", HOME_DRIVER)
    profile = tmp_path / "profile"
    profile.mkdir()
    mobe_home = tmp_path / "mobe"
    state_dir = tmp_path / "state"
    result = _run_node(tmp_path, "home_driver.ts", str(mobe_home), str(state_dir), env={"USERPROFILE": str(profile)})
    assert result["fallback"] == f'{result["home"]}/.mobe/state/daemon.sock'
    assert "undefined" not in str(result["fallback"])
    assert result["explicit"] == "explicit.sock"
    assert result["fromHome"] == f"{mobe_home}/state/daemon.sock"
    assert result["fromStateDir"] == f"{state_dir}/daemon.sock"
