#!/usr/bin/env python3
"""Black-box launch smoke of a packaged Windows mobe desktop NSIS installation.

Decision record (S3 Windows packaging, 2026-12-09):
- Mirrors packaging/clients/smoke_bundle.py (macOS) and smoke_linux_bundle.py
  (Linux) while keeping macOS and Linux scripts and tests untouched. Reuses
  verify_runtime.py's isolated environment, CIM process/carrier discovery,
  home daemon verification, graceful daemon stop, and manifest integrity check.
- Launches the installed NSIS binary (<install-dir>\\mobe-desktop.exe) with
  WEBVIEW2_USER_DATA_FOLDER isolated under <root>\\wv2 so WebView2 never writes
  to the host runner's real user profile, after hardening <root> and its
  isolated subdirectories via the bundled runtime's
  `mobe.kernel.secure_private_directory` (KP-123: elevated `runneradmin`
  processes otherwise leave `tempfile.mkdtemp` + `mkdir()` without a
  current-user ACE, causing `GUI_HOME_UNSAFE`; hardening `<root>\\u` with an
  inheritable current-user DACL also lets `mobe-desktop.exe`'s `--app-home`
  `DirBuilder` creation of `<root>\\u\\.mobe` pass unchanged product checks
  while keeping `<root>\\h` and `<root>\\s` empty).
- Filters direct child processes to the bundled Python CLI (`mobe.cli`) so
  WebView2 helper processes (`msedgewebview2.exe`) do not cause false positives
  on the single-CLI invariant.
- Normalizes path separators (`\\` -> `/`) when matching `cli_children` so
  Windows mixed-slash command lines or `\\\\?\\` extended-length prefixes from
  Rust `canonicalize()` still match the bundled interpreter cleanly without
  weakening the `parent == appPid` + bundled interpreter + `mobe.cli` +
  `len(cli) == 1` assertions (run 48323493922 `smoke_close` diagnosis).
- Refuses `--app-home` on Windows with `BLOCKED preflight`: Tauri 2's
  `app.path().home_dir()` uses `dirs::home_dir()` -> Win32
  `SHGetKnownFolderPath(FOLDERID_Profile)` and ignores `USERPROFILE`/`HOME`,
  so omitting `MOBE_HOME` would touch the real user profile
  `C:\\Users\\<user>\\.mobe` instead of `<root>\\u\\.mobe` (run 48323493922
  `smoke_kill` root cause; violates test isolation).
- Starts without a seeded node identity and requires the shell to initialize it.
- Verifies launch.url creation and consumption within the 60 s grant TTL,
  optional second-start single-instance check, single isolated daemon, graceful
  window close (`--stop close`) or hard process kill + Job Object cleanup +
  daemon survival + restart (`--stop kill`), graceful daemon stop, zero
  leftover carriers, and unchanged runtime-manifest.json.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
GRANT_TTL = 60.0
IMAGE_SUBSYSTEM_WINDOWS_GUI = 2


def _load_verify() -> Any:
    spec = importlib.util.spec_from_file_location("_mobe_verify_runtime", HERE / "verify_runtime.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify = _load_verify()
Step = verify.Step


def _processes() -> list[tuple[int, int, str, str]]:
    rows: list[tuple[int, int, str, str]] = []
    for item in verify._windows_processes():
        pid = item.get("ProcessId")
        ppid = item.get("ParentProcessId")
        if isinstance(pid, int) and isinstance(ppid, int):
            rows.append(
                (
                    pid,
                    ppid,
                    str(item.get("Name") or ""),
                    f"{item.get('ExecutablePath') or ''} {item.get('CommandLine') or ''}",
                )
            )
    return rows


def running_shells() -> list[int]:
    return sorted(pid for pid, _, name, _ in _processes() if name.lower() == "mobe-desktop.exe")


def _norm(value: str) -> str:
    return value.replace("\\", "/").lower()


def cli_children(parent_pid: int, interpreter: str) -> list[tuple[int, str]]:
    needle = _norm(interpreter)
    return [
        (child, text)
        for child, parent, _, text in _processes()
        if parent == parent_pid and needle in _norm(text) and "mobe.cli" in text.lower()
    ]


def _launcher_log_tail(root: Path, limit: int = 4000) -> str:
    logs = sorted(root.rglob("launcher.log"))
    chunks: list[str] = []
    for path in logs:
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")[-limit:]
            chunks.append(f"=== {rel} ===\n{text}")
    return "\n".join(chunks)[-limit:]


def _wait(predicate: Any, timeout: float, step: float = 0.1) -> float | None:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if predicate():
            return time.monotonic() - started
        time.sleep(step)
    return None


def _resolve_runtime_dir(install_dir: Path) -> Path:
    direct = install_dir / "runtime"
    if (direct / verify.MANIFEST_NAME).is_file():
        return direct
    matches = sorted(install_dir.rglob(verify.MANIFEST_NAME))
    if len(matches) == 1:
        return matches[0].parent
    raise FileNotFoundError(f"cannot locate unique {verify.MANIFEST_NAME} under {install_dir}")


def _resolve_binary(install_dir: Path) -> Path:
    binary = install_dir / "mobe-desktop.exe"
    if binary.is_file():
        return binary
    raise FileNotFoundError(f"missing Windows desktop binary: {binary}")


def _windows_subsystem(binary: Path) -> int | None:
    with binary.open("rb") as stream:
        if stream.read(2) != b"MZ":
            return None
        stream.seek(0x3C)
        pe_offset = int.from_bytes(stream.read(4), "little")
        stream.seek(pe_offset)
        if stream.read(4) != b"PE\0\0":
            return None
        coff_header_size = 20
        stream.seek(coff_header_size, 1)
        optional_header = stream.read(70)
        if len(optional_header) != 70 or optional_header[:2] not in (b"\x0b\x01", b"\x0b\x02"):
            return None
        return int.from_bytes(optional_header[68:70], "little")


def _build_app_env(root: Path, *, app_home: bool) -> tuple[dict[str, str], Path, Path]:
    env = verify.isolated_environment(root)
    env.pop("MOBE_NODE_ID", None)
    if app_home:
        env.pop("MOBE_HOME", None)
        env.pop("HARNESS_STATE_DIR", None)
        state = root / "u" / ".mobe" / "state"
        expected_home = root / "u" / ".mobe"
    else:
        state = root / "s"
        expected_home = root / "h"
    wv2 = root / "wv2"
    wv2.mkdir(exist_ok=True)
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(wv2)
    return env, state, expected_home


def _start_app(binary: Path, env: dict[str, str], root: Path, log: Path) -> subprocess.Popen[bytes]:
    with log.open("ab") as sink:
        return subprocess.Popen(
            [str(binary)],
            cwd=str(root / "u"),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )


def _close_main_window(pid: int) -> bool:
    script = (
        f"$p = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
        "if ($null -eq $p) { exit 0 }; "
        "$sent = $p.CloseMainWindow(); "
        "if ($sent) { exit 0 } else { exit 1 }"
    )
    probe = subprocess.run(
        [verify._windows_shell(), "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=verify.PS_TIMEOUT,
    )
    return probe.returncode == 0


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


def _drive(
    install_dir: Path,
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
    install_dir = install_dir.resolve()
    evidence.update({"installDir": str(install_dir), "stop": stop, "appHome": app_home})

    if sys.platform != "win32":
        steps.append(Step("preflight", "BLOCKED", f"Windows smoke requires win32 host, got {sys.platform}"))
        return
    if app_home:
        steps.append(
            Step(
                "preflight",
                "BLOCKED",
                "Tauri home_dir() on Windows resolves Win32 FOLDERID_Profile and ignores USERPROFILE/HOME; --app-home cannot isolate without touching the real user profile",
            )
        )
        return
    others = running_shells()
    if others:
        steps.append(Step("preflight", "BLOCKED", f"mobe-desktop.exe already running: {others}"))
        return

    binary = _resolve_binary(install_dir)
    subsystem = _windows_subsystem(binary)
    if subsystem != IMAGE_SUBSYSTEM_WINDOWS_GUI:
        steps.append(Step("desktop-subsystem", "FAIL", f"expected Windows GUI (2), got {subsystem}"))
        return
    steps.append(Step("desktop-subsystem", "PASS", "Windows GUI (2)"))
    runtime_dir = _resolve_runtime_dir(install_dir)
    manifest = json.loads((runtime_dir / verify.MANIFEST_NAME).read_text(encoding="utf-8"))
    interpreter = str(runtime_dir / verify.interpreter_relpath(manifest))

    root = Path(tempfile.mkdtemp(prefix="sm-", dir=root_parent))
    held.root, held.interpreter = root, interpreter
    env, state, expected_home = _build_app_env(root, app_home=app_home)
    verify.harden_windows_directories(
        interpreter,
        env,
        [root, *(root / name for name in (*verify.WINDOWS_ISOLATED_SUBDIRS, "wv2"))],
    )
    stop_env = {**env, "MOBE_HOME": str(expected_home)} if app_home else env
    steps.append(Step("preflight", "PASS", f"isolated root under {root_parent}, binary {binary.name}"))

    log = root / "app.log"
    shell = _start_app(binary, env, root, log)
    held.shells.append(shell)
    evidence["appPid"] = shell.pid
    launch = state / "gui" / "daemon" / "launch.url"
    appeared, consumed, problem = _await_launch(shell, launch, startup_timeout)
    cli = cli_children(shell.pid, interpreter)
    evidence["cli"] = [{"pid": pid, "command": text.replace(str(install_dir), "<installDir>")} for pid, text in cli]
    if problem:
        if log.is_file():
            evidence["appLogTail"] = log.read_text(encoding="utf-8", errors="replace")[-2000:]
        launcher_tail = _launcher_log_tail(root)
        if launcher_tail:
            evidence["launcherLogTail"] = launcher_tail
        steps.append(Step("launch", "FAIL", problem))
        return

    evidence["launchUrlAppearedSeconds"] = round(appeared or 0.0, 2)
    evidence["launchUrlConsumedAfterSeconds"] = round(consumed or 0.0, 2)
    unused_empty = not app_home or (not any((root / "h").iterdir()) and not any((root / "s").iterdir()))
    evidence["identityCreated"] = (expected_home / "node-id").is_file()
    home_ok = len(cli) == 1 and unused_empty and evidence["identityCreated"]
    if not home_ok:
        all_rows = _processes()
        evidence["appChildren"] = [
            {"pid": child, "ppid": parent, "name": name, "command": text.replace(str(install_dir), "<installDir>")}
            for child, parent, name, text in all_rows
            if parent == shell.pid
        ]
        needle = _norm(interpreter)
        evidence["pythonProcesses"] = [
            {"pid": child, "ppid": parent, "name": name, "command": text.replace(str(install_dir), "<installDir>")}
            for child, parent, name, text in all_rows
            if name.lower() == "python.exe" or needle in _norm(text)
        ]
        launcher_tail = _launcher_log_tail(root)
        if launcher_tail:
            evidence["launcherLogTail"] = launcher_tail
    steps.append(
        Step(
            "launch",
            "PASS" if home_ok else "FAIL",
            f"appeared after {appeared:.2f} s under <root>/{state.relative_to(root).as_posix()}, consumed {consumed:.2f} s later; CLI children {len(cli)}; unused isolated dirs empty {unused_empty}",
        )
    )
    if not home_ok:
        return

    if second_start:
        with log.open("ab") as sink:
            second = subprocess.run(
                [str(binary)],
                cwd=str(root / "u"),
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
    if stop == "kill":
        shell.kill()
        shell.wait(timeout=10)
        gone = _wait(lambda: not verify._alive(cli_pid), 10.0)
        steps.append(Step("kill", "PASS" if gone is not None else "FAIL", f"CLI {cli_pid} gone {gone:.2f} s after TerminateProcess (Job Object)" if gone is not None else "CLI still running 10 s after kill"))
        problem, _ = _one_daemon(verify.home_daemons(root, state, interpreter), daemon_pid)
        steps.append(Step("daemon-survives", "FAIL" if problem else "PASS", problem or f"daemon {daemon_pid} survived app kill"))
        restarted = _start_app(binary, env, root, log)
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
        _close_main_window(restarted.pid)
        try:
            status = restarted.wait(timeout=30)
        except subprocess.TimeoutExpired:
            restarted.kill()
            restarted.wait(timeout=10)
            status = None
        steps.append(Step("restart-stop", "PASS" if status is not None else "FAIL", f"restarted app exit {status} after WM_CLOSE"))
    else:
        sent = _close_main_window(shell.pid)
        try:
            status = shell.wait(timeout=30)
        except subprocess.TimeoutExpired:
            status = None
        steps.append(Step("close", "PASS" if status is not None else "FAIL", f"WM_CLOSE sent={sent}, app exit {status} after {time.monotonic() - started:.2f} s"))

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
                _close_main_window(shell.pid)
                shell.wait(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                shell.kill()
                try:
                    shell.wait(timeout=5)
                except subprocess.TimeoutExpired:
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
    install_dir: Path,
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
            install_dir,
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
    finally:
        failure = _cleanup(held, evidence, keep)
    if failure:
        steps.append(Step("cleanup", "BLOCKED", failure))
    code, line = verify._verdict(steps)
    evidence["steps"] = [item.__dict__ for item in steps]
    evidence["verdict"] = line
    return code, line, evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", type=Path, required=True)
    parser.add_argument("--root-parent", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--stop", choices=("close", "kill"), default="close")
    parser.add_argument("--app-home", action="store_true")
    parser.add_argument("--second-start", action="store_true")
    parser.add_argument("--startup-timeout", type=float, default=200.0)
    parser.add_argument("--daemon-stop-timeout", type=float, default=30.0)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args(argv)

    code, line, evidence = run(
        args.install_dir,
        root_parent=args.root_parent,
        stop=args.stop,
        app_home=args.app_home,
        second_start=args.second_start,
        startup_timeout=args.startup_timeout,
        keep=args.keep,
        daemon_stop_timeout=args.daemon_stop_timeout,
    )
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
