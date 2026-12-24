"""Offline script upgrades with real uv entry points and disposable tool roots."""

from __future__ import annotations

import hashlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

import mobe.cli.runtime.entry  # noqa: F401
import mobe.core.app.updates as updates
from mobe.cli.commands.common import pending_restart
from mobe.cli.commands.common.services import get_services


def _wheel(directory: Path, version: str, mode: str = "ok") -> Path:
    path = directory / f"mobe-{version}-py3-none-any.whl"
    info = f"mobe-{version}.dist-info"
    reported = "0.0" if mode == "wrong-version" else version
    with ZipFile(path, "w") as archive:
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.1\nName: mobe\nVersion: {version}\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        if mode != "no-entry":
            archive.writestr(
                f"{info}/entry_points.txt", "[console_scripts]\nmobe = mobe:main\n"
            )
        body = (
            "import json\ndef main():\n"
            f"    print(json.dumps(dict(ok=True, packageVersion={reported!r})))\n"
        )
        if mode == "broken":
            body = "def main():\n    raise SystemExit(1)\n"
        archive.writestr("mobe/__init__.py", body)
        for module in updates.staging._NATIVE_MODULES:
            *packages, name = module.split(".")
            for depth in range(1, len(packages) + 1):
                init = "/".join([*packages[:depth], "__init__.py"])
                if init not in archive.namelist():
                    archive.writestr(init, "")
            refused = mode == "refused-library" and module == updates.staging._NATIVE_MODULES[0]
            archive.writestr(
                "/".join([*packages, f"{name}.py"]),
                "raise ImportError('different Team IDs')\n" if refused else "",
            )
        archive.writestr(
            f"{info}/RECORD",
            "".join(f"{name},,\n" for name in archive.namelist())
            + f"{info}/RECORD,,\n",
        )
    return path


def _version(binary: Path) -> str:
    result = subprocess.run(
        [str(binary), "version", "--json"],
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    return json.loads(result.stdout)["packageVersion"]


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "isolated home"
    root.mkdir()
    for key, subdir in (
        ("HOME", ""),
        ("USERPROFILE", ""),
        ("UV_TOOL_DIR", "tools"),
        ("UV_TOOL_BIN_DIR", "bin"),
        ("UV_CACHE_DIR", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_STATE_HOME", "state"),
    ):
        monkeypatch.setenv(key, str(root / subdir))
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    for key in ("UV_OFFLINE", "UV_NO_CONFIG"):
        monkeypatch.setenv(key, "1")
    old = _wheel(root, "0.5.6.1")
    subprocess.run(
        ["uv", "tool", "install", "--python", sys.executable, str(old)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    tools = root / "tools"
    updates.write_install_receipt(
        track="stable",
        wheel_asset_name=old.name,
        wheel_sha256=hashlib.sha256(old.read_bytes()).hexdigest(),
        installed_version="0.5.6.1",
        tool_dir=str(tools),
    )
    prefix = tools / "mobe"
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.syspath_prepend(str(next(prefix.glob("**/site-packages"))))
    monkeypatch.setattr(
        get_services(), "_running_daemon_before_upgrade", lambda _: None
    )
    monkeypatch.setattr(
        get_services(), "_prime_post_install_restart_imports", lambda: None
    )
    assert updates.current_install_kind() == "script"
    assert _version(_public(tools)) == "0.5.6.1"
    return tools


def _public(tools: Path) -> Path:
    return tools.parent / "bin" / ("mobe.exe" if os.name == "nt" else "mobe")


def _remaining_stages(tools: Path) -> list[Path]:
    prefix = updates.staging._sibling_stage_prefix(tools)
    return [
        *tools.parent.glob(f"{prefix}*"),
        *tools.glob("mobe-stage-*"),
        *tools.glob(".mobe-upgrade-*"),
    ]


def _offer(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    body = path.read_bytes()
    wheel = updates.ChannelWheel(
        "stable",
        "https://example.test/" + path.name,
        path.name,
        hashlib.sha256(body).hexdigest(),
        updates.wheel_version(path.name),
    )
    monkeypatch.setattr(updates, "resolve_channel_wheel", lambda track: wheel)
    download = updates.download_wheel
    monkeypatch.setattr(
        updates,
        "download_wheel",
        lambda w, d: download(w, d, opener=lambda *_: io.BytesIO(body)),
    )


def test_exact_version_skips_even_if_manifest_digest_changed(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.1", "broken"))
    monkeypatch.setattr(
        updates, "download_wheel", lambda *_: pytest.fail("downloaded same version")
    )
    result = get_services()._perform_upgrade(
        force=False, restart=False, awaiting_confirmation=True
    )
    assert result["upgraded"] is False
    assert _version(_public(tools)) == "0.5.6.1"


@pytest.mark.parametrize("mode", ["no-entry", "broken", "wrong-version", "refused-library", "receipt"])
def test_failure_preserves_running_tool_and_receipt(
    mode: str, tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2", mode))
    old = updates.receipt_path().read_bytes()
    if mode == "receipt":

        def refuse(**kwargs):
            raise OSError("receipt unavailable")

        monkeypatch.setattr(updates, "write_install_receipt", refuse)
    with pytest.raises(get_services().CliError) as caught:
        get_services()._perform_upgrade(force=False, restart=False)
    assert caught.value.code in {
        "UPGRADE_FAILED",
        "UPGRADE_REPORT_FAILED",
        "UPGRADE_VERSION_MISMATCH",
    }
    if mode == "refused-library":
        assert "ImportError: different Team IDs" in str(caught.value)
    assert _public(tools).is_file()
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old
    assert updates.current_install_kind() == "script"


@pytest.mark.parametrize("mode", ["timeout", "kill"])
def test_interrupted_install_cannot_remove_live_tool(
    mode: str, tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    run = subprocess.run
    child = """
import os, signal, sys, time
from pathlib import Path
tool = Path(os.environ["UV_TOOL_DIR"]) / "mobe"
link = Path(os.environ["UV_TOOL_BIN_DIR"]) / sys.argv[1]
if link.exists():
    link.rename(link.with_name("previous"))
if tool.exists():
    tool.rename(tool.with_name("previous"))
(Path(os.environ["HOME"]) / "started").touch()
if sys.argv[2] == "timeout":
    time.sleep(60)
else:
    os.kill(os.getpid(), signal.SIGTERM)
"""

    def interrupt(argv, **kwargs):
        if argv[1:3] == ["tool", "install"]:
            argv = [sys.executable, "-c", child, _public(tools).name, mode]
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", interrupt)
    monkeypatch.setattr(updates, "UV_INSTALL_TIMEOUT", 2)
    old = updates.receipt_path().read_bytes()
    with pytest.raises(
        get_services().CliError, match="timed out" if mode == "timeout" else "exit -?15"
    ):
        get_services()._perform_upgrade(force=False, restart=False)
    assert (tools.parent / "started").exists()
    assert _public(tools).is_file()
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old


def test_verified_install_keeps_uv_and_both_entry_points_working(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    result = get_services()._perform_upgrade(force=False, restart=False)
    assert result["upgraded"] is True
    assert _version(_public(tools)) == "0.5.6.2"
    assert (
        _version(
            tools / "mobe" / ("Scripts/mobe.exe" if os.name == "nt" else "bin/mobe")
        )
        == "0.5.6.2"
    )
    assert updates.current_install_kind() == "script"
    assert updates.read_install_receipt().tool_dir == str(tools)
    receipt = tomllib.loads(
        (tools / "mobe/uv-receipt.toml").read_text(encoding="utf-8")
    )
    assert Path(receipt["tool"]["entrypoints"][0]["install-path"]) == _public(tools)
    assert "mobe v0.5.6.2" in subprocess.check_output(
        ["uv", "tool", "list"], text=True, timeout=15
    )


def test_explicit_force_can_replace_same_version_and_requests_restart(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel = _wheel(tmp_path, "0.5.6.1")
    with ZipFile(wheel, "a") as archive:
        archive.writestr("mobe/data.txt", "rebuilt")
    _offer(monkeypatch, wheel)
    monkeypatch.setattr(
        get_services(), "_running_daemon_before_upgrade", lambda _: {"pid": 123}
    )
    result = get_services()._perform_upgrade(force=True, restart=False)
    assert result["upgraded"] is True
    assert result["restartRequired"] is True
    assert (
        updates.read_install_receipt().wheel_sha256
        == hashlib.sha256(wheel.read_bytes()).hexdigest()
    )
    assert _version(_public(tools)) == "0.5.6.1"


def test_change_of_track_during_install_stops_publication(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    download = updates.download_wheel

    def switch_track(wheel, directory):
        updates.write_receipt_track("internal")
        return download(wheel, directory)

    monkeypatch.setattr(updates, "download_wheel", switch_track)
    with pytest.raises(get_services().CliError, match="track changed"):
        get_services()._perform_upgrade(force=False, restart=False)
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.read_install_receipt().track == "internal"


def test_active_entry_failure_rolls_back_before_writing_receipt(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.2"))
    old = updates.receipt_path().read_bytes()
    check = updates.staging._check
    observed = []

    def check_entry(prefix: Path, version: str):
        check(prefix, version)
        observed.append(_version(_public(tools)))
        if prefix == tools / "mobe":
            raise OSError("active check failed")

    monkeypatch.setattr(updates.staging, "_check", check_entry)
    with pytest.raises(get_services().CliError, match="active check failed"):
        get_services()._perform_upgrade(force=False, restart=False)
    assert observed == ["0.5.6.1", "0.5.6.2"]
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old


@pytest.mark.parametrize("exchange", [
    False,
    pytest.param(True, marks=pytest.mark.skipif(os.name == "nt", reason="POSIX directory exchange")),
])
def test_abandoned_stage_pruning_preserves_the_only_old_tool(tmp_path, monkeypatch, exchange):
    staging = updates.staging
    monkeypatch.setattr(staging, "file_modes_are_significant", lambda: exchange)
    live = tmp_path / "mobe"
    live.mkdir()
    (live / "version").write_text("old")
    if exchange:
        switch = staging.manysys.exchange_directories

        def fail_restore(source, target):
            if (source / "version").read_text() == "new":
                raise OSError("cannot restore old tool")
            switch(source, target)

        monkeypatch.setattr(staging.manysys, "exchange_directories", fail_restore)
    else:
        rename = Path.rename

        def fail_backup_rename(source, target):
            if source.name == "previous":
                raise OSError("cannot restore old tool")
            return rename(source, target)

        monkeypatch.setattr(Path, "rename", fail_backup_rename)

    with pytest.raises(staging.RollbackError):
        with staging.staging_directory(tmp_path) as stage:
            candidate = stage / "mobe"
            candidate.mkdir()
            (candidate / "version").write_text("new")
            with staging._switched(live, candidate):
                raise OSError("cannot publish install receipt")

    backup = stage / ("mobe" if exchange else "previous") / "version"
    assert backup.read_text() == "old"
    assert (stage / ".preserve").is_file()
    staging.prune_staging(tmp_path)
    assert backup.read_text() == "old"


@pytest.mark.parametrize(("exchange", "moved"), [(True, False), (False, False), (False, True)])
def test_failed_first_switch_cleans_only_verified_unchanged_stage(tmp_path, monkeypatch, exchange, moved):
    staging = updates.staging
    monkeypatch.setattr(staging, "file_modes_are_significant", lambda: exchange)
    live = tmp_path / "mobe"
    live.mkdir()
    (live / "version").write_text("old")
    rename = Path.rename

    def fail_switch(source, target):
        if moved:
            rename(source, target)
        raise OSError("first switch failed")

    if exchange:
        monkeypatch.setattr(staging.manysys, "exchange_directories", fail_switch)
    else:
        monkeypatch.setattr(Path, "rename", fail_switch)
    with pytest.raises(OSError, match="first switch failed"):
        with staging.staging_directory(tmp_path) as stage:
            candidate = stage / "mobe"
            candidate.mkdir()
            (candidate / "version").write_text("new")
            with staging._switched(live, candidate):
                pytest.fail("failed switch must not publish")

    if moved:
        assert (stage / "previous" / "version").read_text() == "old"
        assert (stage / ".preserve").is_file()
    else:
        assert (live / "version").read_text() == "old"
        assert not stage.exists()


def test_noop_upgrade_prunes_abandoned_staging_and_keeps_an_active_stage(tools, tmp_path, monkeypatch):
    staging = updates.staging
    _offer(monkeypatch, _wheel(tmp_path, "0.5.6.1"))
    with monkeypatch.context() as patch:
        patch.setattr(staging, "_remove_stage", lambda *_args, **_kwargs: False)
        with staging.staging_directory(tools) as abandoned:
            (abandoned / "partial.whl").touch()
    unmarked = tools / ".mobe-upgrade-legacy"
    unmarked.mkdir()
    with staging.staging_directory(tools) as active:
        result = get_services()._perform_upgrade(force=False, restart=False)
        assert result["upgraded"] is False
        assert not abandoned.exists()
        assert unmarked.is_dir()
        assert active.is_dir()


def test_pruning_leaves_link_to_marked_stage_alone(tmp_path, monkeypatch):
    staging = updates.staging
    target_root = tmp_path / "other-root"
    target_root.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(staging, "_remove_stage", lambda *_args, **_kwargs: False)
        with staging.staging_directory(target_root) as abandoned:
            (abandoned / "wheel.whl").touch()
    link = tmp_path / ".mobe-upgrade-linked"
    try:
        link.symlink_to(abandoned, target_is_directory=True)
    except OSError:
        pytest.skip("directory links unavailable in this test environment")
    staging.prune_staging(tmp_path)
    assert link.is_symlink() and (abandoned / "wheel.whl").is_file()


@pytest.mark.parametrize("recovers", [True, False])
def test_stalled_download_preserves_live_tool_and_retry_can_complete(tools, tmp_path, monkeypatch, recovers):
    wheel = _wheel(tmp_path, "0.5.6.2")
    _offer(monkeypatch, wheel)
    download = updates.channel.download_wheel
    attempts = 0

    class StalledResponse(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise TimeoutError("stalled wheel")

    def opener(_url, timeout):
        nonlocal attempts
        assert timeout == 30
        attempts += 1
        return io.BytesIO(wheel.read_bytes()) if recovers and attempts == 2 else StalledResponse()

    def download_in_stage(target, directory):
        assert directory.parent == tools.parent
        assert directory.name.startswith(updates.staging._sibling_stage_prefix(tools))
        return download(target, directory, opener=opener)

    monkeypatch.setattr(updates, "download_wheel", download_in_stage)
    old_receipt = updates.receipt_path().read_bytes()
    with pytest.raises(get_services().CliError) as failure:
        get_services()._perform_upgrade(force=False, restart=False)
    assert failure.value.code == "UPGRADE_CHECK_FAILED"
    assert not _remaining_stages(tools)
    assert _version(_public(tools)) == "0.5.6.1"
    assert updates.receipt_path().read_bytes() == old_receipt
    if recovers:
        assert get_services()._perform_upgrade(force=False, restart=False)["upgraded"] is True
        assert _version(_public(tools)) == "0.5.6.2"
    else:
        with pytest.raises(get_services().CliError) as failure:
            get_services()._perform_upgrade(force=False, restart=False)
        assert failure.value.code == "UPGRADE_CHECK_FAILED"
        assert _version(_public(tools)) == "0.5.6.1"
        assert updates.receipt_path().read_bytes() == old_receipt
    assert attempts == 2
    assert not _remaining_stages(tools)


_REPO_SRC = str(Path(__file__).resolve().parents[3] / "src")

_ORPHAN_GRANDCHILD_SCRIPT = """
import json, os, socket, sys
sock = socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=15)
sock.sendall((json.dumps({"role": "grandchild", "pid": os.getpid(), "stage": sys.argv[2]}) + "\\n").encode())
while sock.recv(1):
    pass
"""

_ORPHAN_UV_SCRIPT = """
import json, os, socket, subprocess, sys
port = int(sys.argv[1])
grandchild_script = sys.argv[2]
stage = os.environ["UV_TOOL_DIR"]
if grandchild_script:
    subprocess.Popen([sys.executable, grandchild_script, str(port), stage], close_fds=False)
sock = socket.create_connection(("127.0.0.1", port), timeout=15)
sock.sendall((json.dumps({"role": "uv", "pid": os.getpid(), "stage": stage}) + "\\n").encode())
while sock.recv(1):
    pass
"""

_ORPHAN_PARENT_SCRIPT = """
import sys
from pathlib import Path
import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import pending_restart
import mobe.core.app.updates as updates

root = Path(sys.argv[1])
fake_uv = sys.argv[2]
wheel = Path(sys.argv[3])
with updates.staging.staging_directory(root) as stage:
    pending_restart._run_uv_install(fake_uv, wheel, stage, "test", {})
"""


def _orphan_env(tmp_path: Path, port: int, grandchild_script: str) -> dict[str, str]:
    env = os.environ.copy()
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = _REPO_SRC if not inherited else os.pathsep.join((_REPO_SRC, inherited))
    env["MOBE_HOME"] = str(tmp_path / "mobe-home")
    env["MOBE_NETWORK_ISOLATED"] = "1"
    env["FAKE_UV_PORT"] = str(port)
    env["FAKE_UV_GRANDCHILD"] = grandchild_script
    return env


def _write_fake_uv(directory: Path, script_path: Path) -> Path:
    wrapper = directory / "fake-uv"
    wrapper.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{script_path}" "$FAKE_UV_PORT" "$FAKE_UV_GRANDCHILD"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def _read_json_line(conn: socket.socket) -> dict[str, object]:
    conn.settimeout(15.0)
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            raise AssertionError("peer closed before sending handshake")
        buf += chunk
    return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))


def _wait_pid_gone(pid: int, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            return
        time.sleep(0.02)
    raise AssertionError(f"process {pid} still alive after {timeout}s")


def _kill_if_alive(pid: int | None) -> None:
    if pid is None:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return
    try:
        _wait_pid_gone(pid, timeout=5.0)
    except AssertionError:
        pass


@pytest.mark.skipif(os.name == "nt", reason="POSIX inherited flock test")
def test_sigkilled_upgrader_orphan_uv_keeps_stage_until_uv_exits(tmp_path: Path) -> None:
    root = tmp_path / "tools"
    root.mkdir()
    wheel = tmp_path / "mobe-0.5.6.2-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    uv_script = tmp_path / "fake_uv.py"
    uv_script.write_text(_ORPHAN_UV_SCRIPT, encoding="utf-8")
    grandchild_script = tmp_path / "fake_grandchild.py"
    grandchild_script.write_text(_ORPHAN_GRANDCHILD_SCRIPT, encoding="utf-8")
    fake_uv = _write_fake_uv(tmp_path, uv_script)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(15.0)
    port = srv.getsockname()[1]

    parent: subprocess.Popen[str] | None = None
    uv_conn: socket.socket | None = None
    uv_pid: int | None = None
    try:
        parent = subprocess.Popen(
            [sys.executable, "-c", _ORPHAN_PARENT_SCRIPT, str(root), str(fake_uv), str(wheel)],
            env=_orphan_env(tmp_path, port, ""),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        uv_conn, _ = srv.accept()
        hello = _read_json_line(uv_conn)
        assert hello["role"] == "uv"
        uv_pid = int(hello["pid"])
        stage = Path(str(hello["stage"]))
        assert stage.is_dir()

        parent.kill()
        parent.wait(timeout=15)

        updates.staging.prune_staging(root)
        assert stage.is_dir()

        uv_conn.shutdown(socket.SHUT_WR)
        assert uv_conn.recv(1) == b""
        _wait_pid_gone(uv_pid)

        updates.staging.prune_staging(root)
        assert not stage.exists()
    finally:
        if uv_conn is not None:
            uv_conn.close()
        srv.close()
        if parent is not None and parent.poll() is None:
            parent.kill()
            parent.wait(timeout=15)
        _kill_if_alive(uv_pid)


@pytest.mark.skipif(os.name == "nt", reason="POSIX inherited flock grandchild test")
def test_sigkilled_upgrader_grandchild_keeps_stage_until_grandchild_exits(tmp_path: Path) -> None:
    root = tmp_path / "tools"
    root.mkdir()
    wheel = tmp_path / "mobe-0.5.6.2-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    uv_script = tmp_path / "fake_uv.py"
    uv_script.write_text(_ORPHAN_UV_SCRIPT, encoding="utf-8")
    grandchild_script = tmp_path / "fake_grandchild.py"
    grandchild_script.write_text(_ORPHAN_GRANDCHILD_SCRIPT, encoding="utf-8")
    fake_uv = _write_fake_uv(tmp_path, uv_script)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(15.0)
    port = srv.getsockname()[1]

    parent: subprocess.Popen[str] | None = None
    conns: dict[str, socket.socket] = {}
    pids: dict[str, int] = {}
    try:
        parent = subprocess.Popen(
            [sys.executable, "-c", _ORPHAN_PARENT_SCRIPT, str(root), str(fake_uv), str(wheel)],
            env=_orphan_env(tmp_path, port, str(grandchild_script)),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        stage: Path | None = None
        for _ in range(2):
            conn, _ = srv.accept()
            hello = _read_json_line(conn)
            role = str(hello["role"])
            conns[role] = conn
            pids[role] = int(hello["pid"])
            stage = Path(str(hello["stage"]))
        assert set(conns) == {"uv", "grandchild"}
        assert stage is not None and stage.is_dir()

        parent.kill()
        parent.wait(timeout=15)

        conns["uv"].shutdown(socket.SHUT_WR)
        assert conns["uv"].recv(1) == b""
        _wait_pid_gone(pids["uv"])

        updates.staging.prune_staging(root)
        assert stage.is_dir()

        conns["grandchild"].shutdown(socket.SHUT_WR)
        assert conns["grandchild"].recv(1) == b""
        _wait_pid_gone(pids["grandchild"])

        updates.staging.prune_staging(root)
        assert not stage.exists()
    finally:
        for conn in conns.values():
            conn.close()
        srv.close()
        if parent is not None and parent.poll() is None:
            parent.kill()
            parent.wait(timeout=15)
        for pid in pids.values():
            _kill_if_alive(pid)


def test_windows_installing_marker_keeps_stage_until_marker_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = updates.staging
    monkeypatch.setattr(staging, "file_modes_are_significant", lambda: False)
    seen_kwargs: list[dict[str, object]] = []
    marker_present_during_run: list[bool] = []

    def fake_run(argv, **kwargs):
        seen_kwargs.append(dict(kwargs))
        stage_dir = Path(kwargs["env"]["UV_TOOL_DIR"])
        marker_present_during_run.append((stage_dir / ".mobe-stage-installing").is_file())
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with monkeypatch.context() as patch:
        patch.setattr(staging, "_remove_stage", lambda *_args, **_kwargs: False)
        with staging.staging_directory(tmp_path) as stage:
            pending_restart._run_uv_install("uv", tmp_path / "mobe.whl", stage, "test", {})
            assert not (stage / ".mobe-stage-installing").exists()

    assert marker_present_during_run == [True]
    assert seen_kwargs and "pass_fds" not in seen_kwargs[0]
    (stage / ".mobe-stage-installing").touch(exist_ok=False)
    staging.prune_staging(tmp_path)
    assert stage.is_dir()

    (stage / ".mobe-stage-installing").unlink()
    staging.prune_staging(tmp_path)
    assert not stage.exists()


@pytest.mark.parametrize("simulate_windows", [False, True], ids=["posix", "windows_patched"])
@pytest.mark.parametrize("outcome", ["success", "failure", "timeout"])
def test_normal_failure_and_timeout_leave_no_marker_or_stage(
    tools: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulate_windows: bool,
    outcome: str,
) -> None:
    staging = updates.staging
    if simulate_windows:
        monkeypatch.setattr(staging, "file_modes_are_significant", lambda: False)
    wheel = _wheel(tmp_path, "0.5.6.2")
    _offer(monkeypatch, wheel)
    observed: list[tuple[bool, bool]] = []
    real_run = subprocess.run

    def inspect_run(argv, **kwargs):
        if argv[1:3] == ["tool", "install"]:
            stage_dir = Path(kwargs["env"]["UV_TOOL_DIR"])
            observed.append(("pass_fds" in kwargs, (stage_dir / ".mobe-stage-installing").is_file()))
            if outcome == "failure":
                return subprocess.CompletedProcess(argv, 1, "", "failed")
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 1))
            if simulate_windows:
                return subprocess.CompletedProcess(argv, 0, "", "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", inspect_run)
    if outcome == "success" and simulate_windows:
        with staging.staging_directory(tools) as stage:
            pending_restart._run_uv_install("uv", wheel, stage, "test", {})
            assert not (stage / ".mobe-stage-installing").exists()
    elif outcome == "success":
        result = get_services()._perform_upgrade(force=False, restart=False)
        assert result["upgraded"] is True
    else:
        with pytest.raises(get_services().CliError) as caught:
            get_services()._perform_upgrade(force=False, restart=False)
        assert caught.value.code == "UPGRADE_FAILED"

    use_posix_lock = (not simulate_windows) and (os.name != "nt")
    expected_guard = (use_posix_lock, not use_posix_lock)
    assert observed == [expected_guard]
    assert not _remaining_stages(tools)
