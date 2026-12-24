#!/usr/bin/env python3
# Temporary probe on test/launchd-session for issue #1453. Never merged.
# Question: an install.sh install whose OLD mobe wrote its own launchd unit
# upgrades to the current public internal build. Does the running daemon move?
#   case A: 0.5.6.1, manual `mobe daemon upgrade`; the unit is written with a
#           PATH that lacks ~/.local/bin, so it takes the `-m mobe.cli` form.
#   case B: 0.5.6.2, the daemon's own 15:17 run (TZ moves the daemon's clock);
#           the unit is written from a shell that has ~/.local/bin on PATH.
# Recovery order when the upgrade alone fails:
#   restart-first: upgrade status, daemon restart, doctor, doctor --fix
#   doctor-first:  upgrade status, doctor, doctor --fix (no restart before it,
#                  so doctor --fix is judged on its own)
# The daemon gets MOBE_OWNER=probe: without an owner it stays in the bootstrap
# phase, which runs no scheduler and reports no version in `daemon status`.
# MOBE_DL_BASE exists only in the installer's own environment.
# Runs under the runner's python3, never the tool venv the upgrade replaces.
# Refuses to run outside a GitHub-hosted macOS arm64 runner.
"""Real launchd upgrade probe on a hosted Mac."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PUBLIC = "https://dl.hyprial.com"
LABEL = "com.hyprial.mobe.daemon"
BASELINES = {
    "A": (
        "0.5.6.1",
        "mobe-0.5.6.1-cp312-abi3-macosx_13_0_arm64.whl",
        "0dc9491a0c5078b2b05c7f2602bcfa66759eea6e966f11a5b374f2db2b883c97",
        "https://files.pythonhosted.org/packages/35/80/b5532b2015943fa50f25543b93ee6e5786d3ae3dc9c27ba7e5c6eeed7eb3/"
        "mobe-0.5.6.1-cp312-abi3-macosx_13_0_arm64.whl",
    ),
    "B": (
        "0.5.6.2",
        "mobe-0.5.6.2-cp312-abi3-macosx_13_0_arm64.whl",
        "1f9b7d4c3e3bb0bae080dde96eb0423d24b546654ccea27a1c81c1828d7d5252",
        f"{PUBLIC}/wheel/stable/mobe-0.5.6.2-cp312-abi3-macosx_13_0_arm64.whl",
    ),
}
BASE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
DAEMON_RE = re.compile(r"mobe(\.cli)?\s+daemon\s+run(\s|$)")
LOG_EVENT_RE = re.compile(r"autoupdate|restart|daemon\.(start|stop)|upgrade|supervis")


class Abort(Exception):
    pass


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        return


class Probe:
    def __init__(self, case: str, recovery: str, out: Path) -> None:
        self.case = case
        self.recovery = recovery
        self.out = out
        self.home = Path.home()
        self.state = self.home / ".mobe" / "state"
        self.unit = self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.receipt = self.home / ".config" / "mobe" / "install.json"
        self.domain = f"gui/{os.getuid()}"
        self.job = f"{self.domain}/{LABEL}"
        self.local_bin = self.home / ".local" / "bin"
        self.user_path = f"{self.local_bin}:{BASE_PATH}"
        self.mobe_bin = str(self.local_bin / "mobe")
        self.base_env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "SHELL") if k in os.environ}
        self.base_env.update(LANG="en_US.UTF-8", NO_COLOR="1", PATH=self.user_path)
        self.product_env = {"MOBE_NETWORK_ISOLATED": "1", "MOBE_USAGE_DISABLE": "1", "MOBE_OWNER": "probe"}
        self.installed = False
        self.plain_pid = -1
        self.data: dict = {"case": case, "recovery": recovery, "notes": [], "verdicts": {}, "commands": []}

    def save(self) -> None:
        (self.out / "results.json").write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")

    def note(self, status: str, name: str) -> None:
        print(f"{status}\t{name}", flush=True)
        self.data["notes"].append([status, name])
        self.save()

    def verdict(self, line: str, value: str) -> None:
        self.data["verdicts"][line] = value
        self.note(value.split(" ", 1)[0], f"{line}: {value}")

    def check(self, ok: bool, name: str, *, fatal: bool = True) -> None:
        self.note("PASS" if ok else "FAIL", name)
        if not ok and fatal:
            raise Abort(name)

    def run(self, argv: list, *, path: str | None = None, extra: dict | None = None, timeout: float = 120.0):
        env = {**self.base_env, **self.product_env, **(extra or {})}
        if path is not None:
            env["PATH"] = path
        try:
            done = subprocess.run(argv, env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
            return done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired:
            return 124, "", f"timed out after {timeout:g}s"
        except OSError as error:
            return 127, "", type(error).__name__

    def mobe(self, args: list, *, record: str | None = None, argv0: list | None = None,
             path: str | None = None, extra: dict | None = None, timeout: float = 120.0):
        code, out, err = self.run([*(argv0 or [self.mobe_bin]), *args], path=path, extra=extra, timeout=timeout)
        payload = None
        for text in (out.strip(), *reversed(out.splitlines())):
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                payload = parsed
                break
        if record:
            entry = {"step": record, "args": args, "exit": code, "json": payload, "stderr": err[-2000:]}
            if payload is None:
                entry["stdout"] = out[-3000:]
            self.data["commands"].append(entry)
            print(f"== {record}: mobe {' '.join(args)} (exit {code})")
            print((json.dumps(payload) if payload is not None else out + err)[:3000], flush=True)
            self.save()
        return code, payload

    def launchctl(self, *args: str):
        return self.run(["/bin/launchctl", *args], timeout=60.0)

    def pid_of(self) -> int | None:
        code, out, _ = self.launchctl("print", self.job)
        match = re.search(r"^\s*pid = (\d+)$", out, re.MULTILINE) if code == 0 else None
        return int(match.group(1)) if match else None

    def wait_new_pid(self, old: int | None, seconds: float = 60.0) -> int | None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            pid = self.pid_of()
            if pid and pid != old:
                return pid
            time.sleep(1)
        return None

    def daemon_processes(self) -> list:
        _, out, _ = self.run(["/bin/ps", "-axo", "pid=,command="])
        rows = (line.strip().split(None, 1) for line in out.splitlines())
        return sorted(int(r[0]) for r in rows if len(r) == 2 and DAEMON_RE.search(r[1]))

    def daemon_status(self) -> dict:
        _, payload = self.mobe(["daemon", "status", "--json"], timeout=60.0)
        daemon = (payload or {}).get("daemon")
        return daemon if isinstance(daemon, dict) else {}

    def wait_serving(self, seconds: float = 120.0) -> dict:
        deadline = time.monotonic() + seconds
        daemon = self.daemon_status()
        while not daemon.get("version") and time.monotonic() < deadline:
            time.sleep(3)
            daemon = self.daemon_status()
        return daemon

    def service_status(self, path: str | None = None) -> dict:
        _, payload = self.mobe(["daemon", "service", "status", "--json"], path=path, timeout=60.0)
        return payload or {}

    def observe(self, target: str, old_pid: int) -> dict:
        daemon, service = self.daemon_status(), self.service_status()
        job, procs, pid = self.pid_of(), self.daemon_processes(), daemon.get("pid")
        conditions = {
            "version": daemon.get("version") == target,
            "newPid": isinstance(pid, int) and pid != old_pid,
            "launchdPid": job is not None and job == pid,
            "attributed": service.get("attributed") is True,
            "supervised": service.get("supervision") == "supervised",
            "noOldProcess": procs == [pid] and old_pid not in procs,
        }
        return {
            "conditions": conditions, "failed": [k for k, ok in conditions.items() if not ok],
            "version": daemon.get("version"), "pid": pid, "launchdPid": job, "daemonProcesses": procs,
            "attributed": service.get("attributed"), "supervision": service.get("supervision"),
            "ownershipReason": service.get("ownershipReason"), "templateMatches": service.get("templateMatches"),
        }

    def upgraded(self, label: str, target: str, old_pid: int, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while True:
            seen = self.observe(target, old_pid)
            if not seen["failed"]:
                time.sleep(30)
                again = {"launchdPid": self.pid_of(), "daemonPid": self.daemon_status().get("pid")}
                seen["after30s"] = again
                if again["launchdPid"] != seen["pid"] or again["daemonPid"] != seen["pid"]:
                    seen["failed"] = ["samePidAfter30s"]
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(5)
        self.data.setdefault("observations", {})[label] = seen
        print(f"== observation {label}: {json.dumps(seen)}", flush=True)
        self.save()
        return not seen["failed"]

    def download(self, url: str, path: Path) -> None:
        code, _, err = self.run(["/usr/bin/curl", "--disable", "--fail", "--silent", "--show-error", "--location",
                                 "--user-agent", "launchd-probe", "--max-time", "300", "--retry", "2",
                                 "--output", str(path), url], timeout=960.0)
        if code != 0:
            raise Abort(f"download failed ({code}): {err[-300:]}")

    def internal_target(self) -> tuple:
        manifest = self.out / "internal-SHA256SUMS"
        self.download(f"{PUBLIC}/wheel/internal/SHA256SUMS", manifest)
        text = manifest.read_text(encoding="utf-8")
        rows = [line.split() for line in text.splitlines()]
        matches = [r for r in rows if len(r) == 2 and re.fullmatch(
            r"\*?mobe-[0-9][A-Za-z0-9.!+_]*-(py3-none|cp312-abi3)-macosx_[0-9]+_[0-9]+_arm64\.whl", r[1])]
        if len(matches) != 1:
            raise Abort(f"expected one arm64 wheel on the internal track, found {len(matches)}")
        digest, name = matches[0][0], matches[0][1].lstrip("*")
        return name.removeprefix("mobe-").split("-", 1)[0], digest

    def fetch_baseline(self, stage: Path) -> None:
        _, name, digest, url = BASELINES[self.case]
        directory = stage / "wheel" / "stable"
        directory.mkdir(parents=True)
        self.download(url, directory / name)
        actual = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        self.check(actual == digest, f"old wheel digest verified: {name}")
        (directory / "SHA256SUMS").write_text(f"{digest}  {name}\n", encoding="utf-8")

    def install_old(self) -> None:
        version = BASELINES[self.case][0]
        with tempfile.TemporaryDirectory(prefix="probe-") as raw:
            stage, scripts = Path(raw) / "serve", Path(raw) / "installer"
            scripts.mkdir()
            self.fetch_baseline(stage)
            code, script, err = self.run(["/usr/bin/git", "show", f"v{version}:install.sh"])
            self.check(code == 0 and bool(script), f"read install.sh of v{version}")
            (scripts / "install.sh").write_text(script, encoding="utf-8")
            server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(stage)))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                self.installed = True
                code, out, err = self.run(
                    ["/bin/sh", str(scripts / "install.sh")], path=BASE_PATH, timeout=420.0,
                    extra={"MOBE_TRACK": "stable", "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_address[1]}"})
            finally:
                server.shutdown()
                server.server_close()
        print((out + err)[-2500:])
        self.check(code == 0, f"{version} installer exit {code}")
        self.check((self.local_bin / "uv").is_file(), "installer put uv in ~/.local/bin")
        _, payload = self.mobe(["version", "--json"], record="version after install")
        payload = payload or {}
        self.check(payload.get("installKind") == "script" and payload.get("packageVersion") == version,
                   f"script install of {version}")

    def tool_python(self) -> str:
        code, out, _ = self.run([str(self.local_bin / "uv"), "tool", "dir"])
        python = Path(out.strip()) / "mobe" / "bin" / "python"
        self.check(code == 0 and python.is_file(), "tool interpreter found")
        return str(python)

    def keep_plist(self, label: str) -> dict:
        if not self.unit.is_file():
            facts = {"exists": False}
        else:
            raw = self.unit.read_bytes()
            (self.out / f"plist-{label}.plist").write_bytes(raw)
            plist = plistlib.loads(raw)
            args = plist.get("ProgramArguments") or []
            facts = {"ProgramArguments": args, "ProcessType": plist.get("ProcessType"),
                     "moduleForm": args[1:3] == ["-m", "mobe.cli"], "mentionsLoopback": b"127.0.0.1" in raw}
        self.data.setdefault("plists", {})[label] = facts
        print(f"== plist {label}: {json.dumps(facts)}", flush=True)
        self.save()
        return facts

    def set_clock(self) -> tuple:
        now = datetime.now(timezone.utc)
        diff = (15 * 60 + 13) - (now.hour * 60 + now.minute)
        while diff > 720:
            diff -= 1440
        while diff <= -720:
            diff += 1440
        offset = -diff
        value = f"UTC{'+' if offset >= 0 else '-'}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}"
        local_date = (now + timedelta(minutes=diff)).date().isoformat()
        self.check(self.launchctl("setenv", "TZ", value)[0] == 0, f"launchd TZ set to {value}")
        return value, local_date

    def prepare(self) -> int:
        old = BASELINES[self.case][0]
        for key, value in self.product_env.items():
            self.check(self.launchctl("setenv", key, value)[0] == 0, f"launchctl setenv {key}")
        self.install_old()
        code, _ = self.mobe(["init", "--no-service", "--json"], record="init",
                            extra={"MOBE_SERVICE_AUTOINSTALL": "0"}, timeout=240.0)
        self.check(code == 0, f"{old}: init without a service")
        self.check(not self.unit.exists(), f"{old}: init left no service file")
        plain = self.wait_serving()
        self.check(isinstance(plain.get("pid"), int) and plain.get("version") == old,
                   f"{old}: plain daemon serving (phase {plain.get('phase')})")
        self.plain_pid = plain["pid"]
        code, _ = self.mobe(["daemon", "stop", "--json"], record="stop plain daemon")
        self.check(code == 0, f"{old}: stop the plain daemon")

        tz, local_date = self.set_clock() if self.case == "B" else (None, None)
        if self.case == "A":
            install_path, argv0 = BASE_PATH, [self.tool_python(), "-m", "mobe.cli"]
        else:
            install_path, argv0 = self.user_path, [self.mobe_bin]
        plist_path = f"{self.local_bin}:/opt/homebrew/bin:/usr/local/bin:{BASE_PATH}"
        self.data["mobeOnPath"] = {name: shutil.which("mobe", path=value) for name, value in
                                   (("serviceInstall", install_path), ("userShell", self.user_path), ("plist", plist_path))}
        code, _ = self.mobe(["daemon", "service", "install", "--yes"], argv0=argv0, path=install_path,
                            record=f"{old} writes its own service", timeout=240.0)
        self.check(code == 0, f"{old}: writes and loads its own service")
        facts = self.keep_plist("after-install")
        self.data["moduleForm"] = facts.get("moduleForm")
        self.check(facts.get("mentionsLoopback") is False, "unit does not point at loopback")
        first = self.wait_new_pid(None)
        self.check(first is not None, f"{old}: daemon running under launchd")
        self.check(self.wait_serving().get("version") == old, f"{old}: supervised daemon serving")
        if tz:
            _, env_text, _ = self.run(["/bin/ps", "eww", "-o", "command=", "-p", str(first)])
            self.data["daemonHasTZ"] = f"TZ={tz}" in env_text
            self.data["expectedLocalDate"] = local_date
        self.data["serviceStatusInstallPath"] = self.service_status(path=install_path)
        self.data["serviceStatusUserPath"] = self.service_status()
        return first

    def control(self, target: str) -> None:
        old = BASELINES[self.case][0]
        passed = self.upgraded("control", target, self.plain_pid, 0)
        seen = self.data["observations"]["control"]
        sound = (not passed and seen["version"] == old and "version" in seen["failed"]
                 and seen["conditions"]["launchdPid"] and seen["conditions"]["newPid"]
                 and seen["conditions"]["noOldProcess"])
        self.check(sound, f"control: check rejects the old daemon (failed: {', '.join(seen['failed'])})")

    def set_track(self) -> None:
        code, payload = self.mobe(["config", "set", "updateTrack", "internal", "--json"], record="set track")
        self.check(code == 0 and (payload or {}).get("value") == "internal", "track set to internal")
        _, status = self.mobe(["daemon", "upgrade", "status", "--json"], record="upgrade status before")
        status = status or {}
        self.check(status.get("source") == f"{PUBLIC}/wheel/internal", "upgrade source is the public internal track")
        self.check(self.launchctl("getenv", "MOBE_DL_BASE")[1].strip() == "", "launchd has no MOBE_DL_BASE")
        self.check("127.0.0.1" not in self.receipt.read_text(encoding="utf-8"), "receipt has no loopback address")
        if self.case == "B":
            scheduler = status.get("scheduler") if isinstance(status.get("scheduler"), dict) else {}
            next_run = str(scheduler.get("nextRunAt"))
            expected = f"{self.data['expectedLocalDate']}T15:17:00"
            self.check(next_run.startswith(expected), f"VOID guard: next run {next_run}, expected {expected}")

    def last_run(self) -> dict | None:
        try:
            value = json.loads((self.state / "autoupdate-last.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def upgrade(self) -> bool:
        if self.case == "A":
            code, _ = self.mobe(["daemon", "upgrade", "--json"], record="manual upgrade", timeout=480.0)
            self.data["upgradeExit"] = code
            return True
        deadline = time.monotonic() + 540
        record = self.last_run()
        while record is None and time.monotonic() < deadline:
            time.sleep(3)
            record = self.last_run()
        if record is None:
            return False
        first_seen = time.monotonic()
        while record.get("ok") is True and "autoRestart" not in record and time.monotonic() < first_seen + 30:
            time.sleep(2)
            record = self.last_run() or record
        self.data["autoupdateLast"] = record
        auto = record.get("autoRestart") or {}
        print(f"== scheduled run: ok={record.get('ok')} code={record.get('code')} "
              f"autoRestart.scheduled={auto.get('scheduled')} autoRestart.reason={auto.get('reason')}", flush=True)
        return True

    def recover(self, target: str, old_pid: int) -> None:
        self.mobe(["daemon", "upgrade", "status", "--json"], record="user sees: upgrade status")
        recovered_by_restart = False
        if self.recovery == "restart-first":
            self.mobe(["daemon", "restart", "--yes", "--json"], record="user sees: daemon restart", timeout=300.0)
            recovered_by_restart = self.upgraded("after-restart", target, old_pid, 45)
            self.verdict("after daemon restart", "PASS" if recovered_by_restart else "FAIL")
        else:
            self.verdict("after daemon restart", "SKIPPED (doctor-first variant)")
        self.mobe(["doctor", "--json"], record="user sees: doctor", timeout=180.0)
        self.mobe(["doctor", "--fix", "--json"], record="doctor --fix", timeout=300.0)
        fixed = self.upgraded("after-doctor-fix", target, old_pid, 180)
        self.keep_plist("after-doctor-fix")
        suffix = " (already recovered by daemon restart, doctor --fix not judged)" if recovered_by_restart else ""
        self.verdict("after doctor --fix", ("PASS" if fixed else "FAIL") + suffix)

    def execute(self) -> None:
        old = BASELINES[self.case][0]
        version, digest = self.internal_target()
        self.data["target"] = {"version": version, "sha256": digest}
        self.note("INFO", f"target {version} {digest}")
        self.check(version != old, "target differs from the old version")

        first = self.prepare()
        self.control(version)
        self.set_track()
        ran = self.upgrade()
        if not ran:
            state = "FAIL" if self.data.get("daemonHasTZ") else "VOID"
            self.verdict("upgrade alone", f"{state} (no scheduled run within 9 minutes)")
            return
        passed = self.upgraded("upgrade-alone", version, first, 180)
        self.keep_plist("after-upgrade")
        _, installed = self.mobe(["version", "--json"], record="version after upgrade")
        installed_version = (installed or {}).get("packageVersion")
        self.data["installedAfterUpgrade"] = installed_version
        end = self.internal_target()
        self.data["targetAtEnd"] = {"version": end[0], "sha256": end[1]}
        if passed:
            self.verdict("upgrade alone", "PASS")
        elif end != (version, digest):
            self.verdict("upgrade alone", "VOID (the internal target moved during the run)")
        elif installed_version == version:
            self.verdict("upgrade alone", "FAIL (wheel installed, daemon check failed)")
            self.recover(version, first)
        else:
            last = self.data.get("autoupdateLast") or {}
            _, seen = self.mobe(["daemon", "upgrade", "status", "--json"], record="upgrade status, no new wheel")
            code = last.get("code") or f"upgrade exit {self.data.get('upgradeExit')}"
            self.verdict("upgrade alone", f"FAIL (wheel not installed: {code}; installed {installed_version}, "
                                          f"track offered {last.get('resolvedVersion')})")
            for line in ("after daemon restart", "after doctor --fix"):
                self.verdict(line, "NOT-APPLICABLE (the new version is not installed)")

    def collect_logs(self) -> None:
        for name in ("autoupdate-apply.log", "autoupdate.log", "autoupdate-last.json", "daemon-service.stderr.log"):
            source = self.state / name
            if source.is_file():
                (self.out / name).write_bytes(source.read_bytes()[-200_000:])
        source = self.state / "logs" / "daemon.jsonl"
        if source.is_file():
            lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
            kept = [line for line in lines if LOG_EVENT_RE.search(line) or '"error"' in line]
            (self.out / "daemon-lines.jsonl").write_text("\n".join(kept[-300:]) + "\n", encoding="utf-8")

    def cleanup(self) -> None:
        if self.installed and Path(self.mobe_bin).is_file():
            self.mobe(["daemon", "service", "uninstall", "--yes", "--json"], record="clean-up: uninstall")
            if self.launchctl("print", self.job)[0] == 0:
                self.launchctl("bootout", self.job)
            self.unit.unlink(missing_ok=True)
            self.mobe(["daemon", "stop", "--json"], timeout=60.0)
        for key in (*self.product_env, "TZ"):
            self.launchctl("unsetenv", key)

    def summary(self) -> None:
        lines = [f"## case {self.case}, {self.recovery}",
                 f"- target: {self.data.get('target')}", f"- unit is -m mobe.cli form: {self.data.get('moduleForm')}",
                 f"- mobe on PATH: {self.data.get('mobeOnPath')}",
                 f"- installed after upgrade: {self.data.get('installedAfterUpgrade')}"]
        for name in ("serviceStatusInstallPath", "serviceStatusUserPath"):
            seen = self.data.get(name) or {}
            lines.append(f"- old version, {name} before upgrade: attributed={seen.get('attributed')} "
                         f"supervision={seen.get('supervision')} templateMatches={seen.get('templateMatches')}")
        lines += [f"- {name}: {value}" for name, value in self.data["verdicts"].items()] or ["- no verdict reached"]
        lines += [f"- {status}: {name}" for status, name in self.data["notes"] if status in ("FAIL", "VOID")]
        text = "\n".join(lines)
        print("== summary\n" + text, flush=True)
        (self.out / "summary.md").write_text(text + "\n", encoding="utf-8")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
                stream.write(text + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=sorted(BASELINES), required=True)
    parser.add_argument("--recovery", choices=("restart-first", "doctor-first"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        print("not a hosted runner")
        return 1
    if sys.platform != "darwin" or platform.machine() != "arm64":
        print("not a macOS arm64 runner")
        return 1
    if (Path.home() / ".mobe").exists() or (Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist").exists():
        print("runner already has product state")
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    probe = Probe(args.case, args.recovery, args.out)
    try:
        probe.execute()
    except Exception as error:
        probe.note("FAIL", f"stopped: {type(error).__name__}: {error}")
    finally:
        for step in (probe.collect_logs, probe.cleanup, probe.summary, probe.save):
            try:
                step()
            except Exception as error:
                print(f"{step.__name__} failed: {type(error).__name__}: {error}")
    return 0 if probe.data["verdicts"].get("upgrade alone") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
