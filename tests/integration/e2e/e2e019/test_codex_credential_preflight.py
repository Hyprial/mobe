"""Real isolated daemon + owning preflight coverage for interactive Codex credentials.

Decision (0.5.5.3, CI run 42756 job 104888): the inaccessible-canonical case
injects the access failure as ENOTDIR at the boundary the preflight reads
(``credential.lstat()``): a regular file occupies the credential's parent
directory slot for the failing start, then the directory is restored for the
manual-repair advance. The former ``chmod(0)`` does not deny a root CI user
anything on Linux (search of a 000 directory still resolves, yielding
ENOENT ``missing``), so the failure it encoded was uid-dependent.

Decision (#2827, 2026-12-29): ``codex`` is in ``NEEDS_MODEL``, so ``agent.start``
without a saved Magpie model refuses ``MODEL_CONFIGURATION_INCOMPLETE`` before
launching or touching the terminal host, and bound launches bypass native
credential preflight.  Each case therefore verifies (1) outer ``agent.start``
refuses ``MODEL_CONFIGURATION_INCOMPLETE`` with zero terminal-host launch,
(2) the owning ``check_codex_launch`` preflight classifies the exact native
credential state on the isolated daemon home without leaking paths, and
(3) running the real remediation command (``mobe agent provider login``) or
manual repair clears the preflight cleanly.
"""

from __future__ import annotations

import json
import os
import shutil
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.actors.agent_start.preflight import check_codex_launch
from mobe.identity import AgentConfig
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.support.runtime.environment import (
    assert_root_local_environment,
    home_with_node_id,
    isolated_environment,
)


class IsolatedCodexNode:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "mobe"
        self.state = root / "state"
        self.user_home = root / "home"
        self.work = root / "work"
        for directory in (self.home, self.state, self.user_home, self.work):
            directory.mkdir(mode=0o700)
        home_with_node_id(self.home)
        (self.home / "settings.json").write_text(
            json.dumps({"owner": "codex-preflight-owner"}), encoding="utf-8"
        )
        self.socket_path = self.state / "daemon.sock"
        from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

        executable = installed_hc_executable(load_bundled_hc_lock().version, self.home)
        executable.parent.mkdir(mode=0o700, parents=True)
        self.host_attempt = self.root / "host-attempt"
        executable.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$@\" > {shlex.quote(str(self.host_attempt))}\n"
            "exit 17\n",
            encoding="utf-8",
        )
        executable.chmod(0o700)
        codex_probe = self.root / "codex"
        codex_probe.write_text("#!/bin/sh\nexit 18\n")
        codex_probe.chmod(0o700)
        self.environment = isolated_environment(root)
        self.environment.update(
            {
                "HOME": str(self.user_home),
                "MOBE_HOME": str(self.home),
                "HARNESS_STATE_DIR": str(self.state),
                "HARNESS_SOCKET_PATH": str(self.socket_path),
                "MOBE_NETWORK_ISOLATED": "1",
                "MOBE_ZENOH_LISTEN": "",
                "MOBE_ZENOH_CONNECT": "",
                "MOBE_PEER_DISCOVERY": "0",
                "PATH": os.pathsep.join([str(self.root), self.environment["PATH"]]),
            }
        )
        assert_root_local_environment(root, self.environment)
        self.process: subprocess.Popen[str] | None = None
        self.configs: dict[str, dict[str, Any]] = {}

    def start(self) -> None:
        with (self.root / "daemon.log").open("w", encoding="utf-8") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "mobe.cli", "daemon", "run"],
                env=self.environment,
                stdout=output,
                stderr=subprocess.STDOUT,
                text=True,
            )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                result = self.ipc("ping", {})
            except (OSError, AssertionError):
                time.sleep(0.05)
                continue
            if result.get("running") is True and result.get("restorePending") is not True:
                assert result["zenoh"]["isolated"] is True
                return
            time.sleep(0.05)
        self.stop()
        raise AssertionError((self.root / "daemon.log").read_text(errors="replace"))

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        process.terminate()
        process.wait(timeout=30)

    def ipc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        frame = json.dumps(
            {"version": 1, "id": uuid.uuid4().hex, "method": method, "params": params},
            separators=(",", ":"),
        ).encode()
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(15)
        try:
            client.connect(str(self.socket_path))
            client.sendall(frame + b"\n")
            response = bytearray()
            while b"\n" not in response:
                chunk = client.recv(64 * 1024)
                if not chunk:
                    raise OSError("daemon closed IPC")
                response.extend(chunk)
        finally:
            client.close()
        document = json.loads(response.partition(b"\n")[0])
        assert "error" not in document, document
        result = document.get("result")
        assert isinstance(result, dict)
        return result

    def create_agent(self, name: str, *, shared_target: Path | None = None) -> Path:
        personality = self.root / f"{name}-personality"
        native = personality / "native" / "codex"
        native.mkdir(parents=True, mode=0o700)
        (native / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\n', encoding="utf-8"
        )
        config: dict[str, Any] = {
            "sources": [{"path": str(personality), "required": True}],
            "discovery": "explicit-only",
        }
        if shared_target is not None:
            config["sharedCredentials"] = {"codex": str(shared_target)}
        self.ipc(
            "agent.create",
            {"name": name, "cwd": str(self.work), "config": config},
        )
        self.configs[name] = config
        credential = self.home / "agents" / name / "secrets" / "native" / "codex" / "auth.json"
        credential.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        credential.parent.parent.parent.chmod(0o700)
        credential.parent.parent.chmod(0o700)
        credential.parent.parent.parent.chmod(0o700)
        credential.parent.chmod(0o700)
        if shared_target is not None:
            credential.symlink_to(shared_target)
        return credential

    def install_operator_credential(self) -> None:
        source = self.user_home / ".codex" / "auth.json"
        source.parent.mkdir(mode=0o700)
        source.write_text('{"access_token":"isolated-test"}\n', encoding="utf-8")
        source.chmod(0o600)

    def apply_command(self, command: str) -> dict[str, Any]:
        arguments = shlex.split(command)
        if arguments[0] == "mobe":
            arguments = [sys.executable, "-m", "mobe.cli", *arguments[1:], "--json"]
        result = subprocess.run(
            arguments,
            cwd=self.work,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, result
        return json.loads(result.stdout) if result.stdout else {"ok": True}

    def start_codex(
        self, name: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        assert not self.host_attempt.exists()
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "mobe.cli",
                "agent",
                "start",
                "codex",
                "--name",
                name,
                "--cwd",
                str(self.work),
                "--json",
            ],
            cwd=self.work,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        payload = json.loads(result.stdout)
        assert not self.host_attempt.exists()
        return result, payload

    def check_preflight(self, name: str) -> dict[str, Any] | None:
        outer, outer_payload = self.start_codex(name)
        assert outer.returncode == 1
        assert outer_payload["code"] == "MODEL_CONFIGURATION_INCOMPLETE", outer_payload
        app = SimpleNamespace(mobe_home=self.home)
        agent = SimpleNamespace(
            actor=name,
            config=AgentConfig.from_json(self.configs[name], "agent.config"),
            args_for=lambda _harness: (),
            entity_token=f"tok-{name}",
        )
        receipt = SimpleNamespace(path=self.home / "agents" / name)
        spec = HarnessLaunchSpec("codex", name, False, cwd=str(self.work))
        try:
            check_codex_launch(app, spec, agent, receipt)
        except DaemonRequestError as error:
            return {
                "code": error.code,
                "error": str(error),
                "data": error.data,
            }
        return None


@pytest.fixture
def node() -> IsolatedCodexNode:
    root = Path(tempfile.mkdtemp(prefix="c19-")).resolve()
    isolated = IsolatedCodexNode(root)
    isolated.start()
    try:
        yield isolated
    finally:
        isolated.stop()
        shutil.rmtree(root)


def _assert_preflight_error(payload: dict[str, Any], *, reason: str, path: Path) -> str:
    assert payload["code"] == "HARNESS_CREDENTIAL_MISSING"
    assert payload["data"] == {"harness": "codex", "lastError": reason}
    assert str(path.resolve(strict=False)) not in json.dumps(payload)
    return payload["error"]


def _assert_command_error(
    payload: dict[str, Any], *, reason: str, path: Path
) -> str:
    message = _assert_preflight_error(payload, reason=reason, path=path)
    command = message.partition(". ")[2]
    expected = f"mobe agent provider login codex --actor canonical-{reason}"
    if reason == "empty":
        expected += " --force"
    assert command == expected
    return command


def _assert_manual_error(
    payload: dict[str, Any], *, reason: str, path: Path
) -> str:
    instruction = _assert_preflight_error(payload, reason=reason, path=path)
    assert "mobe agent provider login" not in json.dumps(payload)
    if reason in {"not-regular", "inaccessible"}:
        assert "repair the native credential manually" in instruction.lower()
    return instruction


def _assert_preflight_cleared(payload: dict[str, Any] | None) -> None:
    assert payload is None, payload


def _repair_with_credential(path: Path) -> None:
    path.write_text('{"access_token":"isolated-test"}\n', encoding="utf-8")
    path.chmod(0o600)


def test_real_start_classifies_missing_canonical_and_login_advances(
    node: IsolatedCodexNode,
) -> None:
    credential = node.create_agent("canonical-missing")
    node.install_operator_credential()

    payload = node.check_preflight("canonical-missing")

    assert payload is not None
    command = _assert_command_error(payload, reason="missing", path=credential)
    assert node.apply_command(command)["ok"] is True

    _assert_preflight_cleared(node.check_preflight("canonical-missing"))


def test_real_start_classifies_empty_canonical_and_forced_login_advances(
    node: IsolatedCodexNode,
) -> None:
    credential = node.create_agent("canonical-empty")
    credential.write_bytes(b"")
    credential.chmod(0o600)
    node.install_operator_credential()

    payload = node.check_preflight("canonical-empty")

    assert payload is not None
    command = _assert_command_error(payload, reason="empty", path=credential)
    assert "--force" in shlex.split(command)
    assert node.apply_command(command)["ok"] is True

    _assert_preflight_cleared(node.check_preflight("canonical-empty"))


def test_real_start_classifies_permissions_and_chmod_advances(
    node: IsolatedCodexNode,
) -> None:
    credential = node.create_agent("canonical-permissions")
    _repair_with_credential(credential)
    credential.chmod(0o644)

    payload = node.check_preflight("canonical-permissions")

    assert payload is not None
    message = _assert_manual_error(payload, reason="permissions", path=credential)
    assert "owner-only" in message
    credential.chmod(0o600)

    _assert_preflight_cleared(node.check_preflight("canonical-permissions"))


def test_real_start_classifies_not_regular_and_manual_repair_advances(
    node: IsolatedCodexNode,
) -> None:
    credential = node.create_agent("canonical-not-regular")
    credential.mkdir()

    payload = node.check_preflight("canonical-not-regular")

    assert payload is not None
    _assert_manual_error(payload, reason="not-regular", path=credential)
    credential.rmdir()
    _repair_with_credential(credential)

    _assert_preflight_cleared(node.check_preflight("canonical-not-regular"))


@pytest.mark.parametrize("initial", ["missing", "empty"])
def test_real_start_classifies_shared_target_and_manual_repair_advances(
    node: IsolatedCodexNode, initial: str
) -> None:
    target = node.root / f"shared-{initial}" / "auth.json"
    target.parent.mkdir(mode=0o700)
    if initial == "empty":
        target.write_bytes(b"")
        target.chmod(0o600)
    node.create_agent(f"shared-{initial}", shared_target=target)

    payload = node.check_preflight(f"shared-{initial}")

    assert payload is not None
    instruction = _assert_manual_error(
        payload, reason="shared-target", path=target
    )
    assert "shared credential target" in instruction
    _repair_with_credential(target)

    _assert_preflight_cleared(node.check_preflight(f"shared-{initial}"))


def test_real_start_classifies_inaccessible_and_manual_repair_advances(
    node: IsolatedCodexNode,
) -> None:
    credential = node.create_agent("canonical-inaccessible")
    canonical = credential.resolve(strict=False)
    parent = credential.parent
    parent.rmdir()
    parent.write_bytes(b"")
    try:
        payload = node.check_preflight("canonical-inaccessible")
    finally:
        parent.unlink()
        parent.mkdir(mode=0o700)
        parent.chmod(0o700)

    assert payload is not None
    _assert_manual_error(payload, reason="inaccessible", path=canonical)
    _repair_with_credential(credential)

    _assert_preflight_cleared(node.check_preflight("canonical-inaccessible"))
    assert stat.S_IMODE(parent.stat().st_mode) == 0o700
