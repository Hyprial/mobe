"""#3175. Stage the selected wheel on loopback and exercise the public installer.

All installations, caches and data belong to a disposable root. The previous
release comes from the official stable channel, pinned independently of the
candidate. Download loss is injected by truncating the response. A second
fault interrupts the installer during target replacement without touching live
applications. A separate external inbox reader exits before a manual Pi start.
During the candidate handover leg only, an isolated private hc terminal and
loopback scripted model gateway behind a controlled PATH execute the real Pi
program so the installed daemon's handover and stop path are exercised without
real vendor credentials or a live external model, so those stay blocked.
"""

import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote
from urllib.request import urlopen

BASELINES = {
    "macosx_13_0_arm64": "1f9b7d4c3e3bb0bae080dde96eb0423d24b546654ccea27a1c81c1828d7d5252",
    "manylinux_2_17_x86_64.manylinux2014_x86_64": "e7859e228488bd7cc3bc3daa6d27163d267e37aedf4ec5f9fc4b917d8e8031ad",
}
OWNER = "upgrade-check"
ACTOR = f"user:{OWNER}"
TRIAL_SECONDS = 840
TERM_GRACE = 10
KILL_GRACE = 5
_E2E_DIR = Path(__file__).resolve().parents[1]


class CleanupError(RuntimeError):
    """A child may still be using the private test directory."""


def remaining(deadline, limit):
    seconds = min(limit, deadline - time.monotonic())
    if seconds <= 0:
        raise TimeoutError("upgrade probe exhausted its work budget")
    return seconds


def signal_group(process, group, sig):
    """Only target the session created by owned, never a reused leader."""
    if group != process.pid or group <= 1 or group == os.getpgrp():
        raise CleanupError("unexpected process group")
    if process.returncode is not None:
        try:
            os.getpgid(group)
        except ProcessLookupError:
            pass
        else:
            raise CleanupError("process identity changed")
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        return False
    return True


def reap(process, group):
    try:
        for sig, grace in ((signal.SIGTERM, TERM_GRACE), (signal.SIGKILL, KILL_GRACE)):
            end = time.monotonic() + grace
            signal_group(process, group, sig)
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                continue
            while signal_group(process, group, 0):
                if time.monotonic() >= end:
                    break
                time.sleep(0.02)
            else:
                return
    except OSError as exc:
        raise CleanupError("cannot verify process cleanup") from exc
    raise CleanupError("upgrade probe process group survived shutdown")


@contextmanager
def owned(command, **kwargs):
    process = subprocess.Popen(command, start_new_session=True, **kwargs)
    try:
        group = os.getpgid(process.pid)
        try:
            yield process
        finally:
            reap(process, group)
    finally:
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()


def run(command, *, timeout, env, check=False):
    with owned(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        out, err = process.communicate(timeout=timeout)
        result = subprocess.CompletedProcess(command, process.returncode, out, err)
    if check:
        result.check_returncode()
    return result


class _HandoverPrerequisite(RuntimeError):
    """Missing isolated tool required to run the candidate Pi handover leg."""


class _HandoverIsolationError(AssertionError):
    """Isolated model gateway attempted an unexpected or unsafe access."""


def _is_executable_file(path):
    return path.is_file() and os.access(path, os.X_OK)


def _resolve_isolated_tool(source_env, env_var, tool_name, missing_msg):
    explicit = source_env.get(env_var, "").strip()
    if explicit:
        candidate = Path(explicit)
        if _is_executable_file(candidate):
            return candidate.resolve()
        raise _HandoverPrerequisite(f"{env_var} is not an executable file")
    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if packages:
        work = Path(packages)
        for rel in (f"tools/bin/{tool_name}", f"test-tools/{tool_name}"):
            if _is_executable_file(work / rel):
                return (work / rel).resolve()
    raise _HandoverPrerequisite(missing_msg)


def _resolve_isolated_magpie(source_env):
    return _resolve_isolated_tool(source_env, "MOBE_E2E_MAGPIE", "magpie", "missing isolated magpie binary")


def _resolve_isolated_hc(source_env):
    return _resolve_isolated_tool(source_env, "MOBE_E2E_HC", "hc", "missing pinned isolated hc binary")


def _resolve_staged_pi(source_env):
    from mobe.core.edge.adapters.harness.pi.interface import packaged_version, require_supported_version

    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if not packages:
        raise _HandoverPrerequisite("missing MOBE_PRODUCT_PACKAGES for staged pi")
    tools_root = (Path(packages) / "tools").resolve()
    candidate = Path(packages) / "tools/bin/pi"
    if not _is_executable_file(candidate):
        raise _HandoverPrerequisite("missing staged pi executable in disposable test toolchain")
    if not candidate.resolve(strict=True).is_relative_to(tools_root):
        raise _HandoverPrerequisite("staged pi resolves outside disposable test toolchain")
    version = packaged_version(candidate)
    if version is None:
        raise _HandoverPrerequisite("staged pi is not @earendil-works/pi-coding-agent")
    try:
        require_supported_version(candidate, version)
    except ValueError as exc:
        raise _HandoverPrerequisite(str(exc)) from exc
    return Path(os.path.abspath(candidate))


def _resolve_node_runtime(source_env, pi_binary):
    from mobe.kernel import find_npm_package_root, node_of_managed_package

    package_root = find_npm_package_root(pi_binary, "@earendil-works/pi-coding-agent")
    if package_root is not None:
        managed = node_of_managed_package(package_root)
        if managed and _is_executable_file(Path(managed)):
            return Path(managed).resolve()
    packages = source_env.get("MOBE_PRODUCT_PACKAGES", "").strip()
    if packages:
        work = Path(packages)
        for rel in ("tools/bin/node", "test-tools/node"):
            if _is_executable_file(work / rel):
                return (work / rel).resolve()
    found = shutil.which("node", path=source_env.get("PATH", ""))
    if found and _is_executable_file(Path(found)):
        return Path(found).resolve()
    raise _HandoverPrerequisite("missing node runtime for staged pi")


def _prepare_handover_bin(root, pi_binary, node_binary):
    handover_bin = root / "handover-bin"
    handover_bin.mkdir(mode=0o700, exist_ok=True)
    for name, target in (("pi", pi_binary), ("node", node_binary)):
        link = handover_bin / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target)
    return handover_bin


def _controlled_handover_path(bin_dir, handover_bin):
    return os.pathsep.join((str(bin_dir), str(handover_bin), "/usr/bin", "/bin"))


def _stage_pinned_isolated_hc(root, handover_env, hc_binary, stage_private_hc):
    from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

    hc_stage_dir = root / "hc-stage-bin"
    hc_stage_dir.mkdir(mode=0o700, exist_ok=True)
    hc_link = hc_stage_dir / "hc"
    if hc_link.exists() or hc_link.is_symlink():
        hc_link.unlink()
    hc_link.symlink_to(hc_binary)
    stage_daemon = SimpleNamespace(root=root, env=dict(handover_env, PATH=str(hc_stage_dir)))
    if not stage_private_hc(stage_daemon):
        raise _HandoverPrerequisite("pinned isolated hc version mismatch")
    installed = installed_hc_executable(load_bundled_hc_lock().version, Path(handover_env["MOBE_HOME"]))
    if not installed.is_file() or installed.is_symlink() or not os.access(installed, os.X_OK):
        raise _HandoverPrerequisite("pinned isolated hc was not staged")


def _unwrap_launch_argv(argv):
    cmd = list(argv)
    if cmd and Path(cmd[0]).name == "env":
        index = 1
        while index + 1 < len(cmd) and cmd[index] == "-u":
            index += 2
        if index < len(cmd) and cmd[index] == "--":
            index += 1
        cmd = cmd[index:]
    if len(cmd) >= 4 and Path(cmd[0]).name == "sh" and cmd[1] == "-c" and cmd[2] == 'exec "$0" "$@"':
        cmd = cmd[3:]
    return cmd


def _argv_matches_staged_pi(argv, pi_binary, model_name, root):
    cmd = _unwrap_launch_argv(argv)
    if len(cmd) < 6 or not Path(cmd[0]).is_absolute():
        return False
    exe = Path(cmd[0])
    try:
        same_binary = exe.is_file() and exe.resolve(strict=True) == pi_binary.resolve(strict=True) and os.path.samefile(exe, pi_binary)
    except OSError:
        return False
    if not same_binary or cmd[1] not in ("--no-approve", "--approve"):
        return False
    if cmd[2:6] != ["--offline", "--no-extensions", "--no-skills", "--no-context-files"] or (len(cmd) - 6) % 2 != 0:
        return False
    options = {}
    for index in range(6, len(cmd), 2):
        flag, value = cmd[index], cmd[index + 1]
        if not flag.startswith("-"):
            return False
        options.setdefault(flag, []).append(value)
    session_ids, session_dirs = options.get("--session-id", []), options.get("--session-dir", [])
    if len(session_ids) != 1 or not session_ids[0] or len(session_dirs) != 1 or not Path(session_dirs[0]).is_absolute():
        return False
    try:
        session_under_root = Path(session_dirs[0]).resolve().is_relative_to(root.resolve())
    except OSError:
        return False
    return (
        session_under_root and options.get("--name") == ["external"]
        and options.get("--provider") == ["magpie"] and options.get("--model") == [model_name]
        and bool(options.get("-e"))
    )


def _process_running(pid):
    shown = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=10, check=False)
    stat_text = shown.stdout.strip()
    return bool(stat_text) and not stat_text.startswith("Z")


@contextmanager
def _scoped_env_var(name, value):
    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


@contextmanager
def mirror(track, filename, payload, interrupted, probe=None):
    endpoint = f"/wheel/{track}/"
    checksum = hashlib.sha256(payload).hexdigest()
    offers = {
        stage: f"mobe-999.0.{number}-" + filename.split("-", 2)[-1]
        for number, stage in enumerate(("first", "second"))
    }

    class Wheel(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            if self.path == endpoint + "SHA256SUMS":
                if probe and (probe / "offline").exists():
                    (probe / "check-failed").touch()
                    self.send_error(503)
                    return
                if probe and (probe / "retry").exists():
                    (probe / "check-retried").touch()
                if probe and (probe / "defer-offer").exists():
                    stage = (probe / "defer-offer").read_text()
                    if stage not in offers:
                        self.send_error(503)
                        return
                    (probe / f"defer-{stage}").touch()
                    offer = offers[stage]
                    digest = hashlib.sha256(offer.encode()).hexdigest()
                    data = f"{digest}  {offer}\n".encode()
                else:
                    data = f"{checksum}  {filename}\n".encode()
            elif probe and unquote(self.path) in {endpoint + name for name in offers.values()}:
                (probe / "defer-download").touch()
                self.send_error(404)
                return
            elif unquote(self.path) == endpoint + filename:
                data = payload
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[:512] if data is payload and interrupted else data)

    with HTTPServer(("127.0.0.1", 0), Wheel) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            worker.join()


def interrupt_target(root, uv, args):
    """Forward real uv calls, interrupt only a replacement in the disposable tool dir."""
    command = [uv, *args]
    until = float(os.environ.get("MOBE_PROBE_DEADLINE", time.monotonic() + 180))
    if args[:2] != ["tool", "install"]:
        return subprocess.run(command, timeout=remaining(until - 5, 30)).returncode
    tools = Path(os.environ["UV_TOOL_DIR"])
    staged = root / "prepared"
    interrupted = root / "interrupted"
    live = root / "tools"
    if not tools.resolve().is_relative_to(root.resolve()) or interrupted.exists():
        return 75
    if tools != live and not staged.exists() and "--offline" not in args:
        status = subprocess.run(
            command, timeout=remaining(until - 30 - TERM_GRACE - KILL_GRACE - 5, 150)
        ).returncode
        if status == 0 and (tools / "mobe/bin/mobe").is_file():
            staged.touch(exist_ok=False)
        return status
    if not staged.exists() or "--offline" not in args:
        return 75
    candidate = tools / "mobe/pyvenv.cfg"
    if tools != live and (tools.parent.parent != root or not tools.parent.name.startswith(".mobe-install-") or candidate.exists()):
        return 75
    (old,) = live.glob(
        "mobe/lib/python*/site-packages/mobe-0.5.6.2.dist-info/METADATA"
    )
    deadline = min(until - TERM_GRACE - KILL_GRACE - 5, time.monotonic() + 30)
    if deadline <= time.monotonic():
        return 75
    process = subprocess.Popen(command)
    replacing = False
    try:
        while process.poll() is None and time.monotonic() < deadline:
            if (tools == live and not old.exists()) or (tools != live and candidate.is_file()):
                replacing = True
                break
            time.sleep(0.001)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                code = process.wait(timeout=TERM_GRACE)
            except subprocess.TimeoutExpired:
                process.kill()
                code = process.wait(timeout=KILL_GRACE)
            if replacing and code < 0:
                interrupted.touch(exist_ok=False)
    return 75


class Trial:
    def __init__(self, root, deadline=None):
        self.root = root
        self.deadline = deadline if deadline is not None else time.monotonic() + TRIAL_SECONDS
        self.group_id = None
        self.bin = root / "bin/mobe"
        self.record = root / "config/mobe/install.json"
        self.env = dict(
            os.environ,
            HOME=str(root / "user"),
            MOBE_HOME=str(root / "home"),
            HARNESS_STATE_DIR=str(root / "state"),
            XDG_CONFIG_HOME=str(root / "config"),
            UV_TOOL_DIR=str(root / "tools"),
            UV_TOOL_BIN_DIR=str(root / "bin"),
            UV_CACHE_DIR=str(root / "uv-cache"),
            UV_NO_CONFIG="1",
            PATH=str(root / "bin") + os.pathsep + os.environ["PATH"],
            MOBE_USER_ID="ou_" + hashlib.sha256(ACTOR.encode()).hexdigest()[:32],
            MOBE_SERVICE_AUTOINSTALL="0",
            MOBE_NETWORK_ISOLATED="1",
            MOBE_DAEMON_AUTOSTART="0",
            MOBE_PEER_DISCOVERY="0",
            NO_PROXY="127.0.0.1,localhost",
            MOBE_ZENOH_LISTEN="",
            MOBE_ZENOH_CONNECT="",
        )
        (root / "user").mkdir()

    def install(self, track, filename, data, fault=None):
        env = dict(self.env, MOBE_TRACK=track)
        if fault == "install":
            uv = shutil.which("uv", path=env["PATH"])
            if not uv:
                raise FileNotFoundError("missing uv")
            hook = self.root / "inject/uv"
            hook.parent.mkdir()
            command = shlex.join(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).resolve()),
                    "--interrupt-target",
                    str(self.root),
                    uv,
                ]
            )
            hook.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
            hook.chmod(0o700)
            env["PATH"] = str(hook.parent) + os.pathsep + env["PATH"]
        with mirror(track, filename, data, fault == "download") as base:
            timeout = remaining(self.deadline, 180)
            proc = run(
                ["sh", "install.sh"],
                timeout=timeout,
                env=dict(env, MOBE_DL_BASE=base, MOBE_PROBE_DEADLINE=str(time.monotonic() + timeout)),
            )
        output = proc.stdout + proc.stderr
        if fault == "download":
            return (
                proc.returncode != 0
                and b"Wheel download failed:" in output
                and b"curl: (18)" in output
            )
        if fault == "install":
            return (
                proc.returncode != 0
                and b"Installing the downloaded packages" in output
                and (self.root / "prepared").exists()
                and (self.root / "interrupted").exists()
            )
        proc.check_returncode()
        info = json.loads(self.record.read_bytes())["install"]
        return (
            info["wheel_asset_name"] == filename
            and info["wheel_sha256"] == hashlib.sha256(data).hexdigest()
        )

    def retry(self, track, name, candidate, install, resume):
        try:
            installed = self.install(track, name, candidate)
        except subprocess.CalledProcessError as exc:
            log = (exc.stdout or b"") + (exc.stderr or b"")
            if exc.returncode < 1 or not (
                b"Installing verified " in log or b"Installed version mismatch:" in log
            ):
                raise
            installed = False
        install["action"] = "PASS" if installed else "FAIL"
        if not installed:
            resume["recovery"] = "FAIL"
        return installed

    def desktop(self, install, channel, version, group=None):
        cleanup_failed = False
        try:
            timeout = remaining(self.deadline - 20, 160)
            run(
                ["node", "gui/tests/acceptance/product/channel.mjs", self.root],
                env=dict(
                    self.env,
                    CHECK_CHANNEL="1" if channel else "0",
                    MOBE_DEFER_GROUP=group or "",
                    MOBE_CHANNEL_TIMEOUT_MS=str(max(1, int(timeout * 1000))),
                ),
                timeout=timeout + 20,
                check=True,
            )
        except CleanupError:
            cleanup_failed = True
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            print("Desktop probe incomplete", type(exc).__name__)
        finally:
            self.desktop_results(install, channel, version, cleanup_failed)

    def desktop_results(self, install, channel, version, cleanup_failed):
        if (self.root / "desktop-ready").exists() or (self.root / "defer-ready").exists():
            install["outcome"] = "PASS"
        report = self.root / "channels.json"
        if not channel or not report.is_file():
            return
        try:
            checks = json.loads(report.read_bytes())
            for key in channel:
                if checks.get(key) in ("PASS", "FAIL"):
                    channel[key] = checks[key]
            if channel["57.6"] == "PASS":
                channel["57.6"] = "BLOCKED"
                if not cleanup_failed:
                    same = self.cli("version")["packageVersion"] == version
                    channel["57.6"] = "PASS" if same else "FAIL"
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            channel["57.6"] = "BLOCKED"
            print("Channel probe incomplete", type(exc).__name__)

    def defer(self, install, checks, group, version):
        receipt = json.loads(self.record.read_bytes())
        try:
            self.desktop(install, {}, version, group)
        except CleanupError:
            if (self.root / "defer-download").exists():
                checks["outcome"] = "FAIL"
            raise
        (self.root / "defer-offer").unlink(missing_ok=True)
        self.defer_results(checks, group, version, receipt)

    def defer_results(self, checks, group, version, receipt):
        attempted = (self.root / "defer-download").exists()
        if attempted:
            checks["outcome"] = "FAIL"
        report = self.root / "defer.json"
        if not report.is_file():
            return
        try:
            observed = json.loads(report.read_bytes())
            for key in checks:
                if observed.get(key) in ("PASS", "FAIL"):
                    checks[key] = observed[key]
            passed = checks["outcome"] == "PASS"
            if passed:
                checks["outcome"] = "BLOCKED"
            if attempted or not self.record.is_file() or json.loads(self.record.read_bytes()) != receipt:
                checks["outcome"] = "FAIL"
                return
            if not passed:
                return
            if self.cli("version")["packageVersion"] != version:
                checks["outcome"] = "FAIL"
                return
            rows = self.cli("message", "history", "--conversation", group, "--from", ACTOR)["entries"]
            texts = [row["message"] for row in rows]
            both = all(texts.count(text) == 1 for text in ("升级前的群消息", "暂缓更新后继续聊天"))
            checks["outcome"] = "PASS" if both else "FAIL"
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            print("Deferred update check incomplete", type(exc).__name__)

    def old_usable(self, saved, snapshot):
        if not self.record.is_file() or self.record.read_bytes() != saved:
            print("Installation record changed")
            return False
        try:
            if self.cli("version")["packageVersion"] != "0.5.6.2":
                return False
            with self.daemon() as status:
                return status["version"] == "0.5.6.2" and self.snapshot() == snapshot
        except (TimeoutError, subprocess.TimeoutExpired):
            raise
        except (
            OSError,
            ValueError,
            KeyError,
            StopIteration,
            subprocess.SubprocessError,
        ) as exc:
            print("Old installation could not be used", type(exc).__name__)
            return False

    def prepare(self):
        run(
            [
                sys.executable,
                "-m",
                "tests.support.gui_home",
                "prepare",
                "--home",
                self.env["MOBE_HOME"],
                "--state-dir",
                self.env["HARNESS_STATE_DIR"],
                "--owner",
                OWNER,
                "--user-id",
                self.env["MOBE_USER_ID"],
                "--json",
            ],
            env=self.env,
            check=True,
            timeout=remaining(self.deadline, 40),
        )

    def cli(self, *args, env=None, timeout=40):
        cmd = run(
            [self.bin, *args, "--json"],
            env=self.env if env is None else env,
            check=True,
            timeout=remaining(self.deadline, timeout),
        )
        return json.loads(cmd.stdout)

    @contextmanager
    def daemon(self, env=None):
        run_env = self.env if env is None else env
        until = time.monotonic() + remaining(self.deadline, 60)
        with owned(
            [self.bin, "daemon", "run"],
            env=run_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            while proc.poll() is None and time.monotonic() < until:
                if (self.root / "state/daemon.sock").exists():
                    status = self.cli("daemon", "status", env=run_env)["daemon"]
                    if status.get("running") and not status.get("restorePending"):
                        yield status
                        return
                time.sleep(0.5)
            raise TimeoutError

    def reader(self):
        return owned(
            [
                "sh",
                "-c",
                '"$1" message inbox external --json > "$2" && read -r stop',
                "reader",
                self.bin,
                self.root / "external-inbox.json",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self.env,
        )

    @contextmanager
    def handover_context(self):
        if str(_E2E_DIR) not in sys.path:
            sys.path.insert(0, str(_E2E_DIR))
        from _daemon_runner import teardown_guard
        from _fake_provider import FakeProvider
        from _model_gateway_fixture import ModelPrerequisite, UnsafeProvider
        from _terminal_agents import ScriptedModel, end_private_hc, stage_private_hc
        from mobe.core.app.terminals.notices import NOTICE

        pi_binary = _resolve_staged_pi(self.env)
        node_binary = _resolve_node_runtime(self.env, pi_binary)
        magpie_path = _resolve_isolated_magpie(self.env)
        hc_binary = _resolve_isolated_hc(self.env)
        handover_bin = _prepare_handover_bin(self.root, pi_binary, node_binary)
        handover_env = dict(self.env, PATH=_controlled_handover_path(self.root / "bin", handover_bin))
        _stage_pinned_isolated_hc(self.root, handover_env, hc_binary, stage_private_hc)
        handover_daemon = SimpleNamespace(root=self.root, env=handover_env)
        log = self.root / "scripted-model" / "state" / "logs" / "requests.jsonl"
        try:
            with FakeProvider(reply="OK", reply_to_harness_requests=True, typed_line=NOTICE, log=log) as provider:
                with _scoped_env_var("MOBE_E2E_MAGPIE", str(magpie_path)):
                    model = ScriptedModel(handover_daemon, provider)
                with model, teardown_guard(
                    lambda: end_private_hc(handover_daemon),
                    record=lambda detail: print("Candidate handover hc cleanup failed", detail[:200]),
                ):
                    yield handover_daemon.env, model.name, pi_binary
        except ModelPrerequisite as exc:
            raise _HandoverPrerequisite(str(exc)) from exc
        except UnsafeProvider as exc:
            raise _HandoverIsolationError(str(exc)) from exc

    def _witness_private_hc_pi(self, env, agent_id, pi_binary, model_name):
        from mobe.core.app.terminals import HcClient, probe_socket_alive
        from mobe.core.app.terminals.supervisor.naming import member_terminal_name, parse_member_terminal_labels
        from mobe.kernel import hc_core_socket_path

        ps = self.cli("ps", env=env)
        connector = next(
            (r for r in ps.get("connectors", []) if isinstance(r, dict) and r.get("runtime") == "pi" and r.get("name") == "external"),
            None,
        )
        if not connector or connector.get("running") is not True:
            return None
        connector_pid = connector.get("pid")
        if not isinstance(connector_pid, int) or connector_pid <= 0:
            return None
        socket_path = hc_core_socket_path(Path(env["MOBE_HOME"]).resolve())
        if not socket_path.resolve().is_relative_to(self.root.resolve()) or not probe_socket_alive(socket_path):
            return None
        client = HcClient(socket_path)
        try:
            records = client.terminal_list(all=True)
        finally:
            client.close()
        expected_name = member_terminal_name(agent_id, "external", "tui")
        for record in records:
            labels = parse_member_terminal_labels(record.labels)
            if (
                record.state == "live" and record.name == expected_name and labels is not None
                and (labels["agent_id"], labels["member"], labels["role"]) == (agent_id, "external", "tui")
                and record.pid == connector_pid and _process_running(connector_pid)
                and _argv_matches_staged_pi(record.argv, pi_binary, model_name, self.root)
            ):
                return connector_pid
        return None

    def _confirm_private_hc_stopped(self, env, agent_id, witnessed_pid):
        from mobe.core.app.terminals import HcClient, probe_socket_alive
        from mobe.core.app.terminals.supervisor.naming import member_terminal_name
        from mobe.kernel import hc_core_socket_path

        ps = self.cli("ps", env=env)
        if any(
            isinstance(r, dict) and r.get("runtime") == "pi" and r.get("name") == "external" and r.get("running") is True
            for r in ps.get("connectors", [])
        ):
            return False
        deadline = time.monotonic() + 5.0
        while _process_running(witnessed_pid):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)
        socket_path = hc_core_socket_path(Path(env["MOBE_HOME"]).resolve())
        if not socket_path.resolve().is_relative_to(self.root.resolve()):
            return False
        if not probe_socket_alive(socket_path):
            return True
        client = HcClient(socket_path)
        try:
            records = client.terminal_list(all=True)
        finally:
            client.close()
        expected_name = member_terminal_name(agent_id, "external", "tui")
        return not any(record.name == expected_name and record.state == "live" for record in records)

    def external(self, env=None):
        return next(a for a in self.cli("agent", "list", env=env)["agents"] if a["actor"] == "external")

    def handover(self, reader, original, ids, *, model_name, pi_binary, env):
        before = self.external(env=env)
        if reader.poll() is not None or before["status"] != "offline" or before.get("sessionId"):
            return False
        reader.communicate(input=b"stop\n", timeout=remaining(self.deadline, 10))
        entries = json.loads((self.root / "external-inbox.json").read_bytes())["entries"]
        if reader.returncode or [entry["messageId"] for entry in entries] != ids:
            return False
        response = self.cli("agent", "start", "pi", "--name", "external", "--model", model_name, "--cwd", str(self.root / "user"), env=env, timeout=90)
        if response.get("ok") is not True or response.get("running") is not True:
            return False
        if len(self.cli("agent", "list", env=env)["agents"]) != 2:
            return False
        active = self.external(env=env)
        witnessed_pid = self._witness_private_hc_pi(env, original["agentId"], pi_binary, model_name)
        if witnessed_pid is None:
            return False
        self.cli("agent", "stop", "external", env=env, timeout=60)
        stopped = self.external(env=env)
        return (
            active["status"] == "online" and stopped["status"] == "offline"
            and self._confirm_private_hc_stopped(env, original["agentId"], witnessed_pid)
            and all(active[k] == stopped[k] == original[k] for k in ("actor", "agentId", "uri"))
        )

    def snapshot(self, env=None):
        agents = self.cli("agent", "list", env=env)["agents"]
        known = {a["actor"]: a["uri"] for a in agents if a["actor"] in {"first", "external"}}
        rows = self.cli("message", "conversation", "list", "--from", ACTOR, env=env)["conversations"]
        thread = next(row for row in rows if row.get("peer") == known["external"])
        messages = self.cli("message", "history", "--conversation", thread["conversationId"], "--from", ACTOR, env=env)["entries"]
        ids = [row["messageId"] for row in messages if row.get("message") == "before upgrade"]
        original = []
        if self.group_id:
            history = self.cli("message", "history", "--conversation", self.group_id, "--from", ACTOR)
            original = [(row["messageId"], row["from"]) for row in history["entries"] if row.get("message") == "升级前的群消息"]
        return known, thread["conversationId"], ids, len(rows), original


def exercise(request, results, root, resources):
    deadline = time.monotonic() + TRIAL_SECONDS
    work = Path(os.environ["MOBE_PRODUCT_PACKAGES"])
    identity = json.loads((work / "report/identity.json").read_bytes())
    info = identity["installed"]
    if (identity["sha"], identity["batch"], info["source"]) != (
        request["sha"],
        request["batch"],
        request["sha"],
    ):
        raise ValueError("wrong batch")
    name = info["file"]
    platform = name.partition("-cp312-abi3-")[2].removesuffix(".whl")
    if Path(name).name != name or platform not in BASELINES:
        raise ValueError("unsupported baseline")
    prior = f"mobe-0.5.6.2-cp312-abi3-{platform}.whl"
    with urlopen(
        "https://dl.hyprial.com/wheel/stable/" + prior, timeout=75
    ) as response:
        previous = response.read()
    candidate = (work / "wheels" / name).read_bytes()
    if (
        hashlib.sha256(previous).hexdigest() != BASELINES[platform]
        or hashlib.sha256(candidate).hexdigest() != info["sha256"]
    ):
        raise ValueError("unexpected wheel")
    trial = Trial(root, deadline)
    if not trial.install("stable", prior, previous):
        raise ValueError("baseline not installed")
    trial.prepare()
    deferred = results.get("F33.05", {})
    group = None
    with trial.daemon():
        trial.cli("agent", "create", "--name", "first")
        trial.cli("agent", "attach", "external")
        trial.cli(
            "message",
            "send",
            "--from",
            ACTOR,
            "--to",
            "external",
            "--summary",
            "before",
            "before upgrade",
        )
        if deferred or "F33.03" in results:
            try:
                original = trial.cli(
                    "message", "group", "create", "--title", "暂缓更新验证", "--member", "first"
                )["conversationId"]
                trial.cli(
                    "message", "send", "--from", ACTOR, "--conversation", original,
                    "--summary", "before", "升级前的群消息",
                )
                trial.group_id = original
                if deferred:
                    group = original
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                print("Original group unavailable", type(exc).__name__)
        snapshot = trial.snapshot()
        if len(snapshot[0]) != 2 or len(snapshot[2]) != 1:
            raise ValueError("missing original data")

        if "F33.02" in results:
            original = trial.external()
            until = time.monotonic() + remaining(trial.deadline, 30)
            reader = resources.enter_context(trial.reader())
            inbox_path = root / "external-inbox.json"
            while not inbox_path.exists() or not inbox_path.stat().st_size:
                if reader.poll() is not None or time.monotonic() > until:
                    raise ValueError("external reader failed")
                time.sleep(0.2)

    track = "stable" if identity["track"] == "stable" else "internal"
    resume = results.get("F33.03", {}) if len(snapshot[4]) == 1 else {}
    install = results.get("F01.02", {})
    saved = trial.record.read_bytes()
    for fault in ("download", "install") if resume else ():
        if not trial.install(track, name, candidate, fault):
            print(f"No evidence for {fault} interruption")
            break
        resume[fault] = "PASS" if trial.old_usable(saved, snapshot) else "FAIL"
        print(f"{fault} interruption observed, old version and data: {resume[fault]}")
        if fault == "install":
            resume["action"] = "PASS"
            resume["outcome"] = resume[fault]
        if resume[fault] == "FAIL":
            break
    if not trial.retry(track, name, candidate, install, resume):
        return
    upgrade = results.get("F33.02", {})
    with mirror(track, name, candidate, False, root) as address, ExitStack() as stack:
        trial.env["MOBE_DL_BASE"] = address
        status = stack.enter_context(trial.daemon())
        same = status["version"] == info["version"] and trial.snapshot() == snapshot
        install["recovery"] = resume["recovery"] = "PASS" if same else "FAIL"
        print(
            f"Full retry version, agents, conversation and messages: {resume['recovery']}"
        )
        if not same:
            upgrade["outcome"] = "FAIL"
            return
        package = trial.root / "tools/mobe/lib"
        builds = list(package.glob("python*/site-packages/mobe/_gui/release.json"))
        if len(builds) == 1:
            release = json.loads(builds[0].read_bytes())
            version = trial.cli("version")
            identities_match = (
                release["sourceCommit"] == request["sha"]
                and release["packageVersion"]
                == info["version"]
                == version["packageVersion"]
            )
            if not identities_match:
                install["outcome"] = "FAIL"
                upgrade["outcome"] = "FAIL"
                return
        else:
            raise ValueError("missing installed desktop")
        channel = results.get("F33.01", {})
        if group:
            trial.defer(install, deferred, group, info["version"])
        if channel or (install and not group):
            trial.desktop(install, channel, info["version"])
        if upgrade:
            external = trial.external()
            inbox = trial.cli("message", "inbox", "external")["entries"]
            matches = [row["messageId"] for row in inbox if row["messageId"] in snapshot[2]]
            if external["status"] != "offline" or external.get("sessionId") or matches != snapshot[2]:
                upgrade["57.7"] = "FAIL"
    if "F33.02" not in results:
        return
    del trial.env["MOBE_DL_BASE"]
    with trial.daemon():
        upgrade["recovery"] = "PASS" if trial.snapshot() == snapshot else "FAIL"
    if upgrade["recovery"] == "PASS" and upgrade["57.7"] != "FAIL":
        try:
            with trial.handover_context() as (handover_env, model_name, pi_binary):
                with trial.daemon(env=handover_env):
                    handed_over = trial.handover(
                        reader, original, snapshot[2],
                        model_name=model_name, pi_binary=pi_binary, env=handover_env,
                    )
                    upgrade["action"] = "PASS" if handed_over else "FAIL"
                    if not handed_over:
                        upgrade["57.7"] = "FAIL"
        except _HandoverPrerequisite as exc:
            print("Candidate handover prerequisite unavailable", str(exc)[:200])
        except _HandoverIsolationError as exc:
            print("Candidate handover model isolation violated", str(exc)[:200])
            upgrade["action"] = "FAIL"
            upgrade["57.7"] = "FAIL"
    if upgrade.get("57.7") == "FAIL":
        upgrade["outcome"] = "FAIL"


def main():
    request = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    results = {i: dict.fromkeys(checks, "BLOCKED") for i, checks in request["cases"].items()}
    root = Path(tempfile.mkdtemp(prefix="upgrade-"))
    cleaned = False
    try:
        try:
            with ExitStack() as resources:
                exercise(request, results, root, resources)
        except (OSError, ValueError, KeyError, IndexError, StopIteration, subprocess.SubprocessError) as exc:
            print("Installation evidence unavailable", type(exc).__name__)
        shutil.rmtree(root)
        cleaned = True
    except CleanupError:
        print("Cleanup incomplete, preserving isolated upgrade directory")
    except OSError:
        print("Could not remove isolated upgrade directory")
    if not cleaned:
        for checks in results.values():
            if all(status == "PASS" for status in checks.values()):
                checks["outcome"] = "BLOCKED"
    out = {key: request[key] for key in ("token", "sha", "batch")}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump({**out, "results": results}, stream)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--interrupt-target"]:
        sys.exit(interrupt_target(Path(sys.argv[2]), sys.argv[3], sys.argv[4:]))
    main()
