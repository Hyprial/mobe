"""#3175. Stage the selected wheel on loopback and exercise the public installer.

All installations, caches and data belong to a disposable root. The previous
release comes from the official stable channel, pinned independently of the
candidate. Download loss is injected by truncating the response. A second
fault interrupts the installer during target replacement without touching live
applications. A separate external inbox reader exits before a manual Pi start.
The in-tree Pi RPC worker replaces only the model protocol. It exercises
the installed daemon's handover and stop path but cannot attest to real
vendor credentials or a live model, so those stay blocked.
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

    def cli(self, *args):
        cmd = run(
            [self.bin, *args, "--json"],
            env=self.env,
            check=True,
            timeout=remaining(self.deadline, 40),
        )
        return json.loads(cmd.stdout)

    @contextmanager
    def daemon(self):
        until = time.monotonic() + remaining(self.deadline, 60)
        with owned(
            [self.bin, "daemon", "run"],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            while proc.poll() is None and time.monotonic() < until:
                if (self.root / "state/daemon.sock").exists():
                    status = self.cli("daemon", "status")["daemon"]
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

    def pin_pi(self):
        binary = self.root / "bin/pi"
        fixture = Path("tests/fixtures/harnesses/fake_pi_rpc.py").resolve(strict=True)
        command = shlex.join([sys.executable, str(fixture)])
        marker = shlex.quote(str(self.root / "pi-started"))
        with binary.open("x", encoding="utf-8") as stream:
            stream.write(f'#!/bin/sh\n: > {marker}\nexec {command} "$@"\n')
        binary.chmod(0o700)
        self.env["PATH"] = os.pathsep.join((str(binary.parent), "/usr/bin", "/bin"))

    def external(self):
        return next(
            a for a in self.cli("agent", "list")["agents"] if a["actor"] == "external"
        )

    def handover(self, reader, original, ids):
        if reader.poll() is not None or self.external()["status"] != "offline":
            return False
        reader.communicate(input=b"stop\n", timeout=remaining(self.deadline, 10))
        entries = json.loads((self.root / "external-inbox.json").read_bytes())[
            "entries"
        ]
        if reader.returncode or [entry["messageId"] for entry in entries] != ids:
            return False
        response = self.cli(
            "agent",
            "start",
            "pi",
            "--name",
            "external",
            "--headless",
            "--cwd",
            str(self.root / "user"),
        )
        if not response.get("running"):
            return False
        active = self.external()
        self.cli("agent", "stop", "external")
        stopped = self.external()
        return (
            (self.root / "pi-started").exists()
            and active["status"] == "online"
            and stopped["status"] == "offline"
            and all(
                active[key] == stopped[key] == original[key]
                for key in ("actor", "agentId", "uri")
            )
        )

    def snapshot(self):
        agents = self.cli("agent", "list")["agents"]
        known = {
            a["actor"]: a["uri"] for a in agents if a["actor"] in {"first", "external"}
        }
        rows = self.cli("message", "conversation", "list", "--from", ACTOR)[
            "conversations"
        ]
        thread = next(row for row in rows if row.get("peer") == known["external"])
        messages = self.cli(
            "message",
            "history",
            "--conversation",
            thread["conversationId"],
            "--from",
            ACTOR,
        )["entries"]
        ids = [
            row["messageId"]
            for row in messages
            if row.get("message") == "before upgrade"
        ]
        original = []
        if self.group_id:
            history = self.cli("message", "history", "--conversation", self.group_id, "--from", ACTOR)
            original = [
                (row["messageId"], row["from"])
                for row in history["entries"]
                if row.get("message") == "升级前的群消息"
            ]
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
            matches = [
                row["messageId"] for row in inbox if row["messageId"] in snapshot[2]
            ]
            if (
                external["status"] != "offline"
                or external.get("sessionId")
                or matches != snapshot[2]
            ):
                upgrade["57.7"] = "FAIL"
    if "F33.02" not in results:
        return
    del trial.env["MOBE_DL_BASE"]
    trial.pin_pi()
    with trial.daemon():
        upgrade["recovery"] = "PASS" if trial.snapshot() == snapshot else "FAIL"
        if upgrade["recovery"] == "PASS" and upgrade["57.7"] != "FAIL":
            handed_over = trial.handover(reader, original, snapshot[2])
            upgrade["action"] = "PASS" if handed_over else "FAIL"
            if not handed_over:
                upgrade["57.7"] = "FAIL"
        if upgrade.get("57.7") == "FAIL":
            upgrade["outcome"] = "FAIL"


def main():
    request = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    results = {
        i: dict.fromkeys(checks, "BLOCKED") for i, checks in request["cases"].items()
    }
    root = Path(tempfile.mkdtemp(prefix="upgrade-"))
    cleaned = False
    try:
        try:
            with ExitStack() as resources:
                exercise(request, results, root, resources)
        except (
            OSError,
            ValueError,
            KeyError,
            IndexError,
            StopIteration,
            subprocess.SubprocessError,
        ) as exc:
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
