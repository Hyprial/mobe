"""Capture only windows of a pinned DMG on a disposable hosted macOS runner."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostics

SYSTEM = "/usr/bin:/bin:/usr/sbin:/sbin"
PROFILE = Path(__file__).with_name("egress.sb").resolve()
SANDBOX = ["/usr/bin/sandbox-exec", "-f", str(PROFILE)]
GUI = ["gui", "--no-open", "--json", "--port", "0", "--stdin-stop"]
CLI = ["-I", "-m", "mobe.cli"]
CHECK_IPC = """
from pathlib import Path
import json, sys
from mobe.kernel import connect_local_ipc
client = connect_local_ipc(Path(sys.argv[1]), timeout=5)
client.sendall(b'{"version":1,"id":"visual","method":"ps","params":{}}\\n')
payload = bytearray()
while len(payload) < 1048576:
    part = client.recv(8192)
    if not part:
        break
    payload.extend(part)
    if b'\\n' in part:
        break
client.close()
reply = json.loads(payload.splitlines()[0])
print(json.dumps(reply.get("id") == "visual" and reply["result"]["zenoh"]["isolated"] is True))
"""
CHECK_CONNECTION = """
import errno, json, socket, sys
with socket.socket() as remote:
    remote.settimeout(6)
    error = remote.connect_ex((sys.argv[1], 443))
with socket.socket() as server:
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.settimeout(4)
    with socket.create_connection(server.getsockname(), 4) as local:
        conn, _ = server.accept()
        with conn:
            conn.sendall(b"ok")
            print(json.dumps({"external":errno.errorcode.get(error,error),"loopback":local.recv(2)==b"ok"}))
"""


class Invalid(Exception):
    pass


class Blocked(Exception):
    pass


def require(value, message):
    if not value:
        raise Invalid(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(args, *, env=None, timeout=30, check=True):
    result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=timeout, text=True, errors="replace")
    if check and result.returncode:
        raise Invalid(f"{Path(args[0]).name} exited {result.returncode}")
    return result


def controls(report):
    target = socket.gethostbyname("pypi.org")
    binary = [sys.executable, "-I", "-c", CHECK_CONNECTION, target]
    for name, args in (
        ("control", binary),
        ("confined", SANDBOX + binary),
        ("descendant", SANDBOX + ["/bin/sh", "-c", '"$@"; exit $?', "probe"] + binary),
    ):
        result = command(args, check=False)
        if result.returncode:
            raise Blocked(f"{name} network probe exited {result.returncode}")
        test = report[name] = json.loads(result.stdout)
        expected = (0,) if name == "control" else ("EPERM", "EACCES")
        if test["external"] not in expected or not test["loopback"]:
            raise Blocked(f"{name} external or loopback network control failed")


def unpack(sample, source, work, report, pinned_sha):
    images = list(source.glob("*.dmg"))
    require(len(images) == 1, "Expected one DMG")
    image = images[0]
    bootstrap = source / "bootstrap-manifest.json"
    expected = {image.name: sha(image), bootstrap.name: sha(bootstrap)}
    require(expected[image.name] == pinned_sha, "DMG differs from build pin")
    sums = (source / "SHA256SUMS").read_text().splitlines()
    require(sorted(sums) == sorted(f"{v}  {k}" for k, v in expected.items()), "Artifact checksum mismatch")
    meta = json.loads(bootstrap.read_text())
    require(meta["sourceCommit"] == report["sourceCommit"] and meta["track"] == "stable", "Wrong release")
    require(meta["installerSha256"] == sha(source / "install.sh"), "Wrong installer source")
    mount = work / "mount"
    mount.mkdir()
    app = work / "mobe.app"
    command(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen",
             "-mountpoint", mount, image], timeout=120)
    try:
        command(["/usr/bin/ditto", mount / app.name, app], timeout=180)
    finally:
        command(["/usr/bin/hdiutil", "detach", mount], timeout=90)
    report["detached"] = True
    command(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], timeout=90)
    binary = app / "Contents/MacOS/mobe-desktop"
    require((source / "install.sh").read_bytes() in binary.read_bytes(), "Embedded installer mismatch")
    seed = app / "Contents/Resources/offline-seed"
    report.update(dmgSha256=sha(image), dmgBytes=image.stat().st_size, executableSha256=sha(binary),
                  installerSha256=meta["installerSha256"], signature="ad-hoc verified", hasSeed=seed.is_dir())
    if sample == "old":
        require(not seed.exists() and "seedSha256" not in meta, "Expected pre-seed control")
    else:
        require(meta["target"] == "aarch64-apple-darwin", "Wrong architecture")
        require(meta["seedSha256"] == sha(seed / "SHA256SUMS"), "Seed digest mismatch")
        report["seedSha256"] = meta["seedSha256"]
    return app


def children(pid):
    result = command(["/usr/bin/pgrep", "-P", str(pid)], check=False)
    return [int(value) for value in result.stdout.split() if value.isdecimal()]


def argv(pid):
    return command(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="], check=False).stdout.strip()


def health(pid):
    for host in children(pid):
        text = command(["/usr/sbin/lsof", "-nP", "-a", "-p", str(host), "-iTCP",
                        "-sTCP:LISTEN", "-Fn"], check=False, timeout=8).stdout
        for address, port in re.findall(r"^n(127[.]0[.]0[.]1|\[::1\]):([0-9]+)$", text, re.M):
            client = http.client.HTTPConnection(address.strip("[]"), int(port), timeout=3)
            try:
                client.request("GET", "/__gui/healthz")
                if client.getresponse().status == 200:
                    return True
            except OSError:
                pass
            finally:
                client.close()
    return False


def screenshot(helper, proc, output, phase, step):
    snap = step["visual"] = {"method": "screencapture -x -o -l", "status": "BLOCKED"}
    window = {}
    for _ in range(12):
        if proc.poll() is not None:
            snap["error"] = "Application exited before capture"
            return
        window = json.loads(command([helper, "window", str(proc.pid)]).stdout)
        if "windowID" in window:
            break
        time.sleep(0.5)
    snap.update(window)
    if "windowID" not in window:
        snap["error"] = "No on-screen layer-zero application window for the launched PID"
        with tempfile.TemporaryDirectory() as scratch:
            probe = command(["/usr/sbin/screencapture", "-x", "-R0,0,1,1", Path(scratch) / "permission.png"],
                            check=False)
            snap.update(permissionProbeCode=probe.returncode, permissionProbeError=probe.stderr.strip())
        return
    require(window["ownerPID"] == proc.pid, "Wrong window owner")
    path = output / f"{phase}.png"
    for attempt in range(3):
        if attempt:
            time.sleep(4)
            info = json.loads(command([helper, "window", str(proc.pid)]).stdout)
            if proc.poll() is not None or info.get("windowID") != window["windowID"]:
                snap["error"] = "Window changed during capture"
                return
        result = command(["/usr/sbin/screencapture", "-x", "-o", "-l" + str(window["windowID"]), path],
                         check=False)
        snap.update(exitCode=result.returncode, attempt=attempt + 1)
        if result.returncode or not path.is_file() or not path.stat().st_size:
            snap["error"] = (result.stderr or result.stdout).strip() or "No screenshot file was produced"
            return
        snap.update(file=path.name, sha256=sha(path), status="REVIEW")
        recognition = command([helper, "inspect", path], timeout=45, check=False)
        if recognition.returncode:
            snap["ocrExit"] = recognition.returncode
            return
        text = snap["recognition"] = json.loads(recognition.stdout)
        if phase == "old" and text.get("installError"):
            snap["status"] = "PASS"
            return
        if (phase != "old" and text.get("pageMarkers") and not text["bootstrap"]
                and not text["installError"] and text["detectedLines"] >= 2):
            snap["status"] = "PASS"
            return


def launchctl(*args):
    return command(["/bin/launchctl", *args], check=False, timeout=60)


class Case:
    def __init__(self, app, work, runner, report):
        self.app = app
        self.report = report
        self.runner = runner
        self.work = work
        self.home = Path.home()
        self.product = self.home / ".mobe"
        self.state = self.product / "state"
        self.handoff = self.state / "gui/daemon/launch.url"
        self.binary = app / "Contents/MacOS/mobe-desktop"
        self.receipt = work / "xc/mobe/install.json"
        self.python = work / "tools/mobe/bin/python"
        self.console = work / "bin/mobe"
        self.gui = [self.python, *CLI, *GUI]
        bundle = plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleIdentifier"]
        self.log = self.home / "Library/Logs" / bundle / "bootstrap.log"
        self.label = bundle + ".daemon"
        self.plist = self.home / "Library/LaunchAgents" / (self.label + ".plist")
        self.domain = f"gui/{os.getuid()}"
        self.job = self.domain + "/" + self.label
        self.env = dict(HOME=str(self.home), USER=os.environ["USER"], LOGNAME=os.environ["USER"],
                        LC_ALL="C", MOBE_NETWORK_ISOLATED="1", MOBE_USAGE_DISABLE="1",
                        MOBE_PEER_DISCOVERY="0", MOBE_ZENOH_LISTEN="", MOBE_ZENOH_CONNECT="")
        for key, leaf in {"XDG_CONFIG_HOME": "xc", "XDG_DATA_HOME": "xd", "XDG_CACHE_HOME": "xk",
                          "XDG_STATE_HOME": "xs", "XDG_RUNTIME_DIR": "xr", "TMPDIR": "tmp",
                          "UV_TOOL_DIR": "tools", "UV_TOOL_BIN_DIR": "bin", "UV_INSTALL_DIR": "bin",
                          "UV_CACHE_DIR": "cache", "UV_PYTHON_INSTALL_DIR": "py"}.items():
            (work / leaf).mkdir(exist_ok=True)
            self.env[key] = str(work / leaf)
        system = work / "system"
        system.mkdir()
        for name in "awk shasum mktemp rm wc tr sed cp mv mkdir date curl sh uname chmod launchctl ps id".split():
            (system / name).symlink_to(shutil.which(name, path=SYSTEM))
        self.env["PATH"] = f"{work}/bin:{system}"
        self.prefix = [] if report["appNetwork"] == "allowed" else SANDBOX
        self.snapshot = None
        self.daemon = None

    def preflight(self):
        if any(path.exists() or path.is_symlink() for path in (self.product, self.receipt, self.plist, self.log)):
            raise Blocked("Runner already has product state")
        if launchctl("print", self.domain).returncode:
            raise Blocked("No GUI bootstrap domain")
        if launchctl("print", self.job).returncode == 0:
            raise Blocked("Runner already has the product job")
        if launchctl("getenv", "MOBE_NETWORK_ISOLATED").stdout.strip():
            raise Blocked("Runner isolation setting was already present")
        for name in ("uv", "python", "python3", "python3.12"):
            require(not shutil.which(name, path=self.env["PATH"]), "Unexpected installer tool on PATH")
        self.report.update(cleanHome=True, emptyToolAndPythonCaches=True, callerPathHasPythonOrUv=False)
        if launchctl("setenv", "MOBE_NETWORK_ISOLATED", "1").returncode:
            raise Blocked("Could not isolate the runner LaunchAgent")

    def installed(self, step):
        record = json.loads(self.receipt.read_bytes())
        install = record["install"]
        manifest = json.loads((self.app / "Contents/Resources/offline-seed/manifest.json").read_text())
        wheel = manifest["wheel"]
        digest = manifest["wheels"][wheel]
        require(record["schema"] == 1 and install["method"] == "wheel" and install["track"] == "stable",
                "Wrong receipt contract")
        require(install["tool_dir"] == self.env["UV_TOOL_DIR"] and install["wheel_asset_name"] == wheel
                and install["wheel_sha256"] == digest == install["wheel_sha256_index"]
                and install["digest_verification"] == "pass", "Installed wheel does not match sealed inventory")
        require(self.python.resolve(strict=True).is_relative_to(self.work) and self.console.is_file(),
                "Interpreter escaped the persistent tool installation")
        current = [sha(self.receipt), self.receipt.stat().st_ino, sha(self.python)]
        if self.snapshot:
            require(self.snapshot == current, "Receipt or interpreter changed on reopen")
            step["receiptReused"] = True
        self.snapshot = current
        step.update(receiptSha256=current[0], interpreterSha256=current[2], wheelSha256=digest,
                    installedVersion=install["installed_version"], wheelCount=len(manifest["wheels"]))
        version = json.loads(command(self.prefix + [self.python, *CLI, "version", "--json"], env=self.env).stdout)
        require(version["packageVersion"] == install["installed_version"], "Wrong CLI version")

    def service(self, step):
        config = plistlib.loads(self.plist.read_bytes())
        args = config["ProgramArguments"]
        require(config["Label"] == self.label and Path(args[0]).resolve().is_relative_to(self.work)
                and config["EnvironmentVariables"]["MOBE_HOME"] == str(self.product),
                "Service does not belong to this install")
        job = launchctl("print", self.job)
        match = re.search(r"^\s*pid = (\d+)", job.stdout, re.M)
        require(job.returncode == 0 and match and "state = running" in job.stdout, "Service is not running")
        pid = int(match[1])
        reply = command(self.prefix + [self.python, *CLI, "daemon", "status", "--json"], env=self.env)
        status = json.loads(reply.stdout)
        require(status["ok"] and status["daemon"]["pid"] == pid, "Daemon identity mismatch")
        probe = command(self.prefix + [self.python, "-I", "-c", CHECK_IPC, self.state / "daemon.sock"], env=self.env)
        require(json.loads(probe.stdout) is True, "Daemon did not report network isolation")
        if self.daemon:
            require(self.daemon == pid, "Daemon changed on reopen")
        self.daemon = pid
        step.update(serviceReady=True, daemonPid=pid, cliStatusPid=pid, daemonIsolated=True)

    def run_app(self, phase):
        existing_log = self.log.read_bytes() if self.log.is_file() else b""
        old = phase == "old"
        step = self.report["steps"][phase] = {"status": "RUNNING"}
        require(not self.handoff.exists(), "Stale handoff")
        proc = subprocess.Popen(self.prefix + [self.binary], cwd=self.work, env=self.env, start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        step["appPid"] = proc.pid
        started = time.monotonic()
        appeared = None
        changes = step["transitions"] = []
        last = None
        try:
            while time.monotonic() - started < (150 if old else 660):
                current = (self.receipt.is_file(), self.plist.exists(), (self.state / "daemon.sock").is_socket())
                if last != current and len(changes) < 64:
                    changes.append(dict(elapsed=round(time.monotonic() - started, 3),
                                        receipt=current[0], plist=current[1], socket=current[2]))
                    last = current
                require(proc.poll() is None, "Application exited during startup")
                if self.log.is_file() and self.log.read_bytes() != existing_log:
                    error = re.search(r"stage=(install|init) error=([A-Z_]+) status=(-?\d+|unknown|none)",
                                      self.log.read_text(errors="replace")[-2048:])
                    if error:
                        step.update(stage=error[1], error=error[2], exitStatus=error[3])
                        break
                if self.handoff.exists():
                    if appeared is None:
                        appeared = time.monotonic()
                        step["handoffObserved"] = True
                elif appeared is not None:
                    step["handoffElapsed"] = round(time.monotonic() - appeared, 3)
                    break
                time.sleep(0.02 if self.receipt.exists() else 0.1)
            step.update(receiptPresent=self.receipt.is_file(), interpreterPresent=self.python.is_file(),
                        startupSeconds=round(time.monotonic() - started, 2))
            time.sleep(3 if old else 5)
            screenshot(self.runner / "window", proc, self.runner / "evidence", phase, step)
            require(proc.poll() is None, "App exited before observation")
            if old:
                require(step.get("stage") == "install" and step.get("error") == "NONZERO"
                        and step.get("exitStatus") not in ("0", "unknown", "none"), "Old installer failure not observed")
                require(not self.receipt.exists() and not self.python.exists() and not self.plist.exists(),
                        "Old control unexpectedly installed")
                step["status"] = "EXPECTED_INSTALL_FAILURE"
            else:
                require("error" not in step, "Native bootstrap failed")
                require(step.get("handoffElapsed", 1000) < 45, "No timely GUI handoff consumption")
                self.installed(step)
                expected = " ".join(map(str, self.gui))
                sessions = [pid for pid in children(proc.pid) if argv(pid) == expected]
                require(len(sessions) == 1, "Receipt-selected GUI child missing")
                require(health(sessions[0]), "Loopback GUI host is not healthy")
                step.update(guiCliPid=sessions[0], guiHandoffConsumed=True, guiLoopbackHealthy=True)
                self.service(step)
                step["status"] = "PASS"
        finally:
            if step["status"] == "RUNNING":
                step["status"] = "FAIL"
            if "visual" not in step and proc.poll() is None:
                try:
                    screenshot(self.runner / "window", proc, self.runner / "evidence", phase, step)
                except (OSError, subprocess.SubprocessError, ValueError, Invalid):
                    step["visual"] = {"status": "BLOCKED", "error": "Window capture failed during cleanup"}
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=40)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                    raise Invalid("App exceeded its shutdown budget")
            step["appStopped"] = True

    def cli_gui(self):
        step = self.report["steps"]["cliBetweenLaunches"] = {"status": "RUNNING"}
        with tempfile.TemporaryFile(dir=self.work) as output:
            proc = subprocess.Popen(self.prefix + self.gui, env=self.env, cwd=self.work,
                                    stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and proc.poll() is None:
                    line, sep, _ = os.pread(output.fileno(), 65536, 0).partition(b"\n")
                    if sep and self.handoff.is_file():
                        data = json.loads(line)
                        require(data["ok"] and data["backend_driver"] == "daemon"
                                and data["handoff_path"] == str(self.handoff), "CLI GUI handshake failed")
                        require(health(proc.pid), "Standalone CLI GUI host unhealthy")
                        self.service(step)
                        step.update(status="PASS", guiLoopbackHealthy=True, guiHandoffObserved=True)
                        break
                    time.sleep(0.05)
                require(step["status"] == "PASS", "Standalone CLI GUI did not become ready")
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=10)
            require(proc.returncode == 0, "Standalone CLI did not stop cleanly")

    def run(self, sample):
        self.preflight()
        cleanup = self.report["cleanup"] = {}
        try:
            if sample == "old":
                self.run_app("old")
            else:
                try:
                    self.run_app("fresh")
                except Exception:
                    diagnostic = self.report["diagnostics"] = {}
                    diagnostic["initial"] = diagnostics.snapshot(self, command, launchctl)
                    if self.python.is_file():
                        diagnostic["initRetry"] = diagnostics.cli(self, command, ["init", "--service"])
                        diagnostic["afterRetry"] = diagnostics.snapshot(self, command, launchctl)
                        if diagnostic["initRetry"].get("service", {}).get("ok"):
                            self.run_app("diagnostic-reopen")
                    raise
                self.report["diagnostics"] = {"afterLaunch": diagnostics.snapshot(self, command, launchctl)}
                self.cli_gui()
                self.run_app("reopen")
            self.report["mechanical"] = "PASS"
        finally:
            try:
                if self.plist.is_file() and not self.plist.is_symlink():
                    record = plistlib.loads(self.plist.read_bytes())
                    require(record["Label"] == self.label and
                            Path(record["ProgramArguments"][0]).resolve().is_relative_to(self.work),
                            "Refusing to unload unrelated service")
                    if launchctl("print", self.job).returncode == 0:
                        require(launchctl("bootout", self.job).returncode == 0, "Service did not unload")
                cleanup["serviceAbsent"] = launchctl("print", self.job).returncode != 0
            finally:
                cleanup["isolationCleared"] = (launchctl("unsetenv", "MOBE_NETWORK_ISOLATED").returncode == 0 and
                                                not launchctl("getenv", "MOBE_NETWORK_ISOLATED").stdout.strip())
        require(all(cleanup.values()), "Runner cleanup incomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", choices=("old", "seeded"))
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--dmg-sha256", required=True)
    parser.add_argument("--online-control", action="store_true")
    args = parser.parse_args()
    sample = args.sample
    runner = Path(os.environ["RUNNER_TEMP"]).resolve()
    report = {"sourceCommit": args.source_sha, "appNetwork": "allowed" if args.online_control else "blocked",
              "sample": sample, "arch": platform.machine(),
              "run": os.environ["GITHUB_RUN_ID"], "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
              "status": "BLOCKED", "mechanical": "NOT_RUN", "steps": {}, "network": {"profile": sha(PROFILE)}}
    try:
        require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("PROBE_ENVIRONMENT") == "github-hosted"
                and sys.platform == "darwin" and platform.machine() == "arm64", "Expected hosted macOS arm64")
        controls(report["network"])
        with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="mv-") as folder:
            work = Path(folder)
            app = unpack(sample, runner / "in", work, report, args.dmg_sha256)
            Case(app, work, runner, report).run(sample)
        visuals = [step["visual"]["status"] for step in report["steps"].values() if "visual" in step]
        require(len(visuals) == (1 if sample == "old" else 2), "Expected window evidence missing")
        report["status"] = "BLOCKED" if "BLOCKED" in visuals else "REVIEW" if "REVIEW" in visuals else "PASS"
    except Blocked as error:
        report["reason"] = str(error)
    except Invalid as error:
        report.update(status="FAIL", mechanical="FAIL", reason=str(error))
    except Exception as error:
        report.update(status="FAIL", reason=type(error).__name__, line=error.__traceback__.tb_lineno)
    finally:
        (runner / "evidence/evidence.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(sample, report["status"], report.get("reason", ""))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    sys.exit(main())
