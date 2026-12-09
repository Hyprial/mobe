#!/usr/bin/env python3
"""Black-box launch smoke of a packaged Linux mobe desktop bundle under Xvfb.

Decision record (S2 Linux packaging, 2026-12-09):
- Mirrors packaging/clients/smoke_bundle.py (macOS) while keeping the macOS
  script and its tests untouched. Reuses verify_runtime.py's isolated
  environment, /proc carrier discovery, home daemon verification, graceful
  daemon stop, and manifest integrity checks.
- Launches the extracted AppImage through `<appdir>/AppRun` with
  `cwd=<appdir>/usr` (run 48313297500 root cause: `tauri-bundler`'s
  `linuxdeploy-plugin-gtk.sh` binary-patches `/usr` -> `././` inside
  `libwebkit2gtk-4.1.so`, so WebKitGTK resolves
  `././/lib/x86_64-linux-gnu/webkit2gtk-4.1/WebKitNetworkProcess` relative to
  `$APPDIR/usr`; launching `usr/bin/mobe-desktop` directly with `cwd=<root>/u`
  bypassed `AppRun`'s `chdir("$APPDIR/usr")` and `apprun-hooks` and crashed
  WebKitGTK with SIGTRAP / exit -5). Both `AppRun` and `AppRun.wrapped` use
  `exec`, preserving `shell.pid` as `mobe-desktop`'s PID.
- Sets headless CI WebKitGTK environment variables (`GDK_BACKEND=x11`,
  `WEBKIT_DISABLE_DMABUF_RENDERER=1`, `WEBKIT_DISABLE_COMPOSITING_MODE=1`,
  `LIBGL_ALWAYS_SOFTWARE=1`, `NO_AT_BRIDGE=1`, and
  `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1` for Ubuntu 24.04 headless
  runners where unprivileged `bwrap` userns is restricted by AppArmor) strictly
  in this smoke harness, never in product code, under the caller's Xvfb + D-Bus
  session (`DISPLAY`, `XAUTHORITY`, `DBUS_SESSION_BUS_ADDRESS`).
- Filters direct child processes to the bundled Python CLI (`mobe.cli`) so
  WebKitGTK helper processes (WebKitWebProcess / WebKitNetworkProcess) do not
  cause false positives on the single-CLI invariant.
- Verifies launch.url creation and consumption within the 60 s grant TTL,
  optional second-start single-instance check, single isolated daemon, SIGTERM
  or SIGKILL stop + restart (for kill9), graceful daemon stop, zero leftover
  carriers, and unchanged runtime-manifest.json.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
GRANT_TTL = 60.0
INTERRUPTS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
INTERRUPT_STATUS = {"SIGINT": 130, "SIGTERM": 143, "SIGHUP": 129}
DISPLAY_PASSTHROUGH = ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")


def _load_verify() -> Any:
    spec = importlib.util.spec_from_file_location("_mobe_verify_runtime", HERE / "verify_runtime.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify = _load_verify()
Step = verify.Step


def _processes() -> list[tuple[int, int, str]]:
    listing = subprocess.run(
        ["ps", "-axww", "-o", "pid=,ppid=,command="],
        capture_output=True,
        text=True,
        check=False,
        timeout=verify.PS_TIMEOUT,
    )
    rows = []
    for line in listing.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows.append((int(parts[0]), int(parts[1]), parts[2]))
    return rows


def running_shells() -> list[int]:
    return sorted(
        pid
        for pid, _, text in _processes()
        if text.split(" ", 1)[0].endswith("/mobe-desktop") or text.startswith("mobe-desktop")
    )


def cli_children(parent_pid: int, interpreter: str) -> list[tuple[int, str]]:
    return [
        (child, text)
        for child, parent, text in _processes()
        if parent == parent_pid and interpreter in text and "mobe.cli" in text
    ]


def _wait(predicate: Any, timeout: float, step: float = 0.05) -> float | None:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if predicate():
            return time.monotonic() - started
        time.sleep(step)
    return None


def _resolve_runtime_dir(appdir: Path) -> Path:
    direct = appdir / "usr" / "lib" / "mobe" / "runtime"
    if (direct / verify.MANIFEST_NAME).is_file():
        return direct
    matches = sorted(appdir.rglob(verify.MANIFEST_NAME))
    if len(matches) == 1:
        return matches[0].parent
    raise FileNotFoundError(f"cannot locate unique {verify.MANIFEST_NAME} under {appdir}")


def _resolve_entrypoint(appdir: Path) -> Path:
    binary = appdir / "usr" / "bin" / "mobe-desktop"
    if not binary.is_file():
        raise FileNotFoundError(f"missing Linux desktop binary: {binary}")
    apprun = appdir / "AppRun"
    if not apprun.is_file() or not os.access(apprun, os.X_OK):
        raise FileNotFoundError(f"missing executable AppImage entrypoint: {apprun}")
    return apprun


def _build_app_env(root: Path, appdir: Path, *, app_home: bool) -> tuple[dict[str, str], Path, Path]:
    env = verify.isolated_environment(root)
    if app_home:
        env.pop("MOBE_HOME", None)
        env.pop("HARNESS_STATE_DIR", None)
        state = root / "u" / ".mobe" / "state"
        expected_home = root / "u" / ".mobe"
    else:
        state = root / "s"
        expected_home = root / "h"
    for key in DISPLAY_PASSTHROUGH:
        value = os.environ.get(key)
        if value:
            env[key] = value
    env["APPDIR"] = str(appdir)
    env["GDK_BACKEND"] = "x11"
    env["WEBKIT_DISABLE_DMABUF_RENDERER"] = "1"
    env["WEBKIT_DISABLE_COMPOSITING_MODE"] = "1"
    env["WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS"] = "1"
    env["LIBGL_ALWAYS_SOFTWARE"] = "1"
    env["NO_AT_BRIDGE"] = "1"
    return env, state, expected_home


def _launcher_log_tail(root: Path, limit: int = 4000) -> str:
    logs = sorted(root.rglob("launcher.log"))
    chunks: list[str] = []
    for path in logs:
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")[-limit:]
            chunks.append(f"=== {rel} ===\n{text}")
    return "\n".join(chunks)[-limit:]


def _start_app(entrypoint: Path, appdir: Path, env: dict[str, str], log: Path) -> subprocess.Popen[bytes]:
    with log.open("ab") as sink:
        return subprocess.Popen(
            [str(entrypoint)],
            cwd=str(appdir / "usr"),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
            start_new_session=True,
        )


def _await_launch(shell: subprocess.Popen[bytes], launch: Path, startup_timeout: float) -> tuple[float | None, float | None, str]:
    appeared = _wait(lambda: launch.exists() or shell.poll() is not None, startup_timeout)
    if appeared is None or not launch.exists():
        return None, None, f"launch.url never appeared (app exit {shell.poll()})"
    appeared_at = time.monotonic()
    consumed = _wait(lambda: not launch.exists(), GRANT_TTL)
    if consumed is None or time.monotonic() - appeared_at >= GRANT_TTL:
        return appeared, None, f"launch.url not consumed within the {GRANT_TTL:.0f} s TTL"
    return appeared, consumed, ""


def _one_daemon(found: Any, expect: int | None = None) -> tuple[str | None, int | None]:
    problem = found.problem()
    if problem is None and len(found.expected) != 1:
        problem = f"expected exactly one running daemon of the home, found {found.expected}"
    if problem is None and expect is not None and found.expected != [expect]:
        problem = f"the home's daemon is {found.expected}, not the earlier {expect}"
    return problem, (found.expected[0] if len(found.expected) == 1 else None)


@dataclass
class _Held:
    root: Path | None = None
    interpreter: str = ""
    shells: list[subprocess.Popen[bytes]] = field(default_factory=list)


class Interrupted(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signal.Signals(signum).name)
        self.signum = signum


def _raise_interrupted(signum: int, _frame: Any) -> None:
    raise Interrupted(signum)


@contextlib.contextmanager
def _signals_ignored() -> Iterator[None]:
    previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in INTERRUPTS}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _drive(
    appdir: Path,
    steps: list[Step],
    evidence: dict[str, Any],
    held: _Held,
    *,
    root_parent: Path,
    stop: str,
    app_home: bool,
    second_start: bool,
    startup_timeout: float,
    daemon_stop_timeout: float,
) -> None:
    appdir = appdir.resolve()
    evidence.update({"appdir": str(appdir), "stop": stop, "appHome": app_home})

    if not os.environ.get("DISPLAY"):
        steps.append(Step("preflight", "BLOCKED", "DISPLAY is not set; run under xvfb-run"))
        return
    others = running_shells()
    if others:
        steps.append(Step("preflight", "BLOCKED", f"mobe-desktop already running: {others}"))
        return

    entrypoint = _resolve_entrypoint(appdir)
    runtime_dir = _resolve_runtime_dir(appdir)
    interpreter = str(runtime_dir / verify.INTERPRETER)

    root = Path(tempfile.mkdtemp(prefix="sm-", dir=root_parent))
    held.root, held.interpreter = root, interpreter
    env, state, expected_home = _build_app_env(root, appdir, app_home=app_home)
    stop_env = {**env, "MOBE_HOME": str(expected_home)} if app_home else env
    socket_bytes = len(os.fsencode(state / "daemon.sock"))
    fits = socket_bytes <= verify.SOCKET_LIMIT
    steps.append(Step("preflight", "PASS" if fits else "BLOCKED", f"DISPLAY={os.environ['DISPLAY']}; daemon socket path {socket_bytes} bytes"))
    if not fits:
        return

    log = root / "app.log"
    shell = _start_app(entrypoint, appdir, env, log)
    held.shells.append(shell)
    evidence["appPid"] = shell.pid
    launch = state / "gui" / "daemon" / "launch.url"
    appeared, consumed, problem = _await_launch(shell, launch, startup_timeout)
    cli = cli_children(shell.pid, interpreter)
    evidence["cli"] = [{"pid": pid, "command": text.replace(str(appdir), "<appdir>")} for pid, text in cli]
    if problem:
        if log.is_file():
            evidence["appLogTail"] = log.read_text(encoding="utf-8", errors="replace")[-2000:]
        launcher_tail = _launcher_log_tail(root)
        if launcher_tail:
            evidence["launcherLogTail"] = launcher_tail
        evidence["appChildren"] = [
            {"pid": child, "command": text.replace(str(appdir), "<appdir>")}
            for child, parent, text in _processes()
            if parent == shell.pid
        ]
        steps.append(Step("launch", "FAIL", problem))
        return

    evidence["launchUrlAppearedSeconds"] = round(appeared or 0.0, 2)
    evidence["launchUrlConsumedAfterSeconds"] = round(consumed or 0.0, 2)
    unused_empty = not app_home or (not any((root / "h").iterdir()) and not any((root / "s").iterdir()))
    home_ok = len(cli) == 1 and unused_empty
    steps.append(
        Step(
            "launch",
            "PASS" if home_ok else "FAIL",
            f"appeared after {appeared:.2f} s under <root>/{state.relative_to(root)}, consumed {consumed:.2f} s later; CLI children {len(cli)}; unused isolated dirs empty {unused_empty}",
        )
    )
    if not home_ok:
        return

    if second_start:
        with log.open("ab") as sink:
            second = subprocess.run(
                [str(entrypoint)],
                cwd=str(appdir / "usr"),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=sink,
                timeout=30,
                check=False,
            )
        still = cli_children(shell.pid, interpreter)
        ok = second.returncode == 0 and shell.poll() is None and len(still) == 1
        steps.append(Step("second-start", "PASS" if ok else "FAIL", f"second exit {second.returncode}, first alive {shell.poll() is None}, CLI children {len(still)}"))

    problem, daemon_pid = _one_daemon(verify.home_daemons(root, state, interpreter))
    steps.append(Step("daemon", "FAIL" if problem else "PASS", problem or f"exactly one daemon of the home, pid {daemon_pid}"))
    if problem or daemon_pid is None:
        return
    evidence["daemonPid"] = daemon_pid

    cli_pid = cli[0][0]
    started = time.monotonic()
    if stop == "kill9":
        os.kill(shell.pid, signal.SIGKILL)
        shell.wait(timeout=10)
        gone = _wait(lambda: not verify._alive(cli_pid), 5.0)
        steps.append(Step("kill9", "PASS" if gone is not None else "FAIL", f"CLI {cli_pid} gone {gone:.2f} s after SIGKILL" if gone is not None else "CLI still running 5 s after SIGKILL"))
        problem, _ = _one_daemon(verify.home_daemons(root, state, interpreter), daemon_pid)
        steps.append(Step("daemon-survives", "FAIL" if problem else "PASS", problem or f"daemon {daemon_pid} survived SIGKILL"))
        restarted = _start_app(entrypoint, appdir, env, log)
        held.shells.append(restarted)
        evidence["restartedAppPid"] = restarted.pid
        appeared, consumed, problem = _await_launch(restarted, launch, startup_timeout)
        restart_cli = cli_children(restarted.pid, interpreter)
        if not problem and len(restart_cli) != 1:
            problem = f"restarted app has {len(restart_cli)} CLI children, expected 1"
        if not problem:
            problem, _ = _one_daemon(verify.home_daemons(root, state, interpreter), daemon_pid)
        steps.append(Step("restart", "FAIL" if problem else "PASS", problem or f"restarted app {restarted.pid} attached to daemon {daemon_pid}"))
        if problem:
            return
        os.kill(restarted.pid, signal.SIGTERM)
        try:
            status = restarted.wait(timeout=30)
        except subprocess.TimeoutExpired:
            status = None
        steps.append(Step("restart-stop", "PASS" if status is not None else "FAIL", f"restarted app exit {status} after SIGTERM"))
    else:
        os.kill(shell.pid, signal.SIGTERM)
        try:
            status = shell.wait(timeout=30)
        except subprocess.TimeoutExpired:
            status = None
        steps.append(Step("sigterm", "PASS" if status is not None else "FAIL", f"app exit {status} after {time.monotonic() - started:.2f} s"))

    outcome = verify.stop_daemon(root, interpreter, stop_env, daemon_pid, wait=daemon_stop_timeout)
    evidence["daemonStop"] = outcome
    steps.append(verify.daemon_stop_step(outcome, daemon_stop_timeout))

    left_after = _wait(lambda: not verify.carriers(root, command=interpreter), 20.0)
    left = verify.carriers(root, command=interpreter)
    steps.append(Step("orphans", "PASS" if not left else "FAIL", f"no process on the isolated root {left_after:.2f} s after stops" if not left else f"left running: {left}"))

    problems, _ = verify.check_manifest(runtime_dir)
    steps.append(Step("integrity", "PASS" if not problems else "FAIL", f"runtime {'; '.join(problems[:5]) or 'unchanged'}"))
    if log.is_file():
        evidence["appLogTail"] = log.read_text(encoding="utf-8", errors="replace")[-1000:]


def _cleanup(held: _Held, evidence: dict[str, Any], keep: bool) -> str | None:
    if held.root is None:
        return None
    root, interpreter = held.root, held.interpreter
    log = root / "app.log"
    if "appLogTail" not in evidence and log.is_file():
        evidence["appLogTail"] = log.read_text(encoding="utf-8", errors="replace")[-2000:]
    if "launcherLogTail" not in evidence:
        launcher_tail = _launcher_log_tail(root)
        if launcher_tail:
            evidence["launcherLogTail"] = launcher_tail
    for shell in held.shells:
        if shell.poll() is None:
            try:
                os.kill(shell.pid, signal.SIGTERM)
                shell.wait(timeout=20)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
    earlier = evidence.get("daemonStop", {}).get("fallbackKilled", [])
    failure = None
    try:
        evidence["fallbackKilled"] = sorted({*earlier, *verify.carriers(root, command=interpreter)})
        verify.kill_carriers(root, command=interpreter)
        evidence["leftAtExit"] = verify.carriers(root, command=interpreter)
    except (OSError, subprocess.SubprocessError) as error:
        failure = f"carriers failed ({error})"
    if keep:
        evidence["kept"] = str(root)
    else:
        shutil.rmtree(root, ignore_errors=True)
    return failure


def run(
    appdir: Path,
    *,
    root_parent: Path,
    stop: str,
    app_home: bool,
    second_start: bool,
    startup_timeout: float,
    keep: bool,
    daemon_stop_timeout: float,
) -> tuple[int, str, dict[str, Any]]:
    steps: list[Step] = []
    evidence: dict[str, Any] = {}
    held = _Held()
    try:
        _drive(
            appdir,
            steps,
            evidence,
            held,
            root_parent=root_parent,
            stop=stop,
            app_home=app_home,
            second_start=second_start,
            startup_timeout=startup_timeout,
            daemon_stop_timeout=daemon_stop_timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        steps.append(Step("runner", "BLOCKED", str(error)))
    except (KeyboardInterrupt, Interrupted) as error:
        name = "SIGINT" if isinstance(error, KeyboardInterrupt) else str(error)
        evidence["interrupted"] = name
        steps.append(Step("runner", "BLOCKED", f"interrupted by {name}"))
    finally:
        with _signals_ignored():
            failure = _cleanup(held, evidence, keep)
    if failure:
        steps.append(Step("cleanup", "BLOCKED", failure))
    code, line = verify._verdict(steps)
    evidence["steps"] = [item.__dict__ for item in steps]
    evidence["verdict"] = line
    return code, line, evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appdir", type=Path, required=True)
    parser.add_argument("--root-parent", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--stop", choices=("sigterm", "kill9"), default="sigterm")
    parser.add_argument("--app-home", action="store_true")
    parser.add_argument("--second-start", action="store_true")
    parser.add_argument("--startup-timeout", type=float, default=200.0)
    parser.add_argument("--daemon-stop-timeout", type=float, default=30.0)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args(argv)

    handlers = {signal.SIGINT: signal.default_int_handler, signal.SIGTERM: _raise_interrupted, signal.SIGHUP: _raise_interrupted}
    previous = {sig: signal.signal(sig, handler) for sig, handler in handlers.items() if signal.getsignal(sig) != signal.SIG_IGN}
    try:
        code, line, evidence = run(
            args.appdir,
            root_parent=args.root_parent,
            stop=args.stop,
            app_home=args.app_home,
            second_start=args.second_start,
            startup_timeout=args.startup_timeout,
            keep=args.keep,
            daemon_stop_timeout=args.daemon_stop_timeout,
        )
    except (KeyboardInterrupt, Interrupted) as error:
        name = "SIGINT" if isinstance(error, KeyboardInterrupt) else str(error)
        print(f"BLOCKED runner interrupted by {name}")
        return INTERRUPT_STATUS[name]
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(line)
    return INTERRUPT_STATUS[evidence["interrupted"]] if "interrupted" in evidence else code


if __name__ == "__main__":
    raise SystemExit(main())
