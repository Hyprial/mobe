"""Orchestrate the live 5-journey mobile E2E test against real Stack A daemons.

Decisions (W4c feat/mobile-packaging-verify, 2026-12-07):
- Runs exclusively inside an isolated --work-dir (never touches ~/.mobe,
  ~/.android, or production daemon state) and never modifies --stack-a-root.
- Builds real Go mobe-tailcat, mobe-tailcat-labrelay, and host
  libmobe_tailcat_mobile.a with GOTELEMETRY=off and isolated caches, starts
  isolated PC-A and PC-B daemons with real OIDC HomeBinding and forwarding
  sidecars, and runs clients/native/mobile-bridge's ignored live_e2e test.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_OWNER = "alice"
TEST_USER_ID = "00000000-0000-4000-8000-000000000001"
TEST_OWNER_SCOPE = f"u.{TEST_USER_ID}"
TEST_ISSUER = "https://auth.example.test"


def _base_env(work_dir: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("MOBE_", "HARNESS_"))
        and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")
    }
    env.update(
        {
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "GOTELEMETRY": "off",
            "GOENV": str(work_dir / "go-env"),
            "GOTELEMETRYDIR": str(work_dir / "go-telemetry"),
            "GOCACHE": str(work_dir / "go-cache"),
            "GOMODCACHE": os.environ.get("GOMODCACHE", str(work_dir / "go-mod")),
            "XDG_CACHE_HOME": str(work_dir / "xdg-cache"),
            "XDG_CONFIG_HOME": str(work_dir / "xdg-config"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    for rel in ("go-cache", "go-mod", "go-telemetry", "xdg-cache", "xdg-config"):
        (work_dir / rel).mkdir(parents=True, exist_ok=True)
    return env


def _run(cmd: list[str], *, env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed (rc={proc.returncode}): {' '.join(cmd)}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def _pc_cli(python_exe: str, stack_a_src: Path, home: Path, env: dict[str, str], args: list[str]) -> dict[str, Any]:
    proc = _run([python_exe, "-m", "mobe.cli", *args], env={**env, "MOBE_HOME": str(home), "PYTHONPATH": str(stack_a_src)})
    return json.loads(proc.stdout)


def _bootstrap_pc_home(python_exe: str, stack_a_src: Path, home: Path, device_id: str, env: dict[str, str]) -> None:
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    script = (
        "from pathlib import Path; import os, secrets, sys; "
        "from mobe.core.edge.adapters.transport.network.interface import ensure_device_key; "
        "from mobe.identity import HomeBinding, write_settings_identity; "
        "home, dev = Path(sys.argv[1]), sys.argv[2]; "
        "(home / 'node-id').write_text(f'd.{secrets.token_hex(16)}\\n', encoding='utf-8'); "
        f"write_settings_identity({TEST_OWNER!r}, mode='oidc', issuer={TEST_ISSUER!r}, user_id={TEST_USER_ID!r}, "
        f"home_account=HomeBinding(issuer={TEST_ISSUER!r}, user_id={TEST_USER_ID!r}, owner={TEST_OWNER!r}), mobe_home=home); "
        f"ensure_device_key(home, owner={TEST_OWNER!r}, device_id=dev, name=f'w4c-{{dev}}', environ=os.environ)"
    )
    _run([python_exe, "-c", script, str(home), device_id], env={**env, "MOBE_HOME": str(home), "PYTHONPATH": str(stack_a_src)})


def _wait_daemon_ready(
    python_exe: str,
    stack_a_src: Path,
    home: Path,
    env: dict[str, str],
    proc: subprocess.Popen[Any],
    log_path: Path,
    timeout_s: float = 45.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    address_file = home / "state" / "tailcat" / "address"
    last_err = "daemon did not respond"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"daemon in {home} exited early (rc={proc.returncode}):\n"
                + log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            )
        try:
            status = _pc_cli(python_exe, stack_a_src, home, env, ["daemon", "status", "--json"])
            info = status.get("daemon") if isinstance(status.get("daemon"), dict) else status
            if status.get("ok") and info.get("running") and info.get("owner") == TEST_OWNER and address_file.is_file():
                if address_file.read_text(encoding="utf-8").strip().startswith("tc"):
                    return
            last_err = f"status={status} address_exists={address_file.is_file()}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise TimeoutError(
        f"timed out waiting for daemon & tailcat address in {home}: {last_err}\n"
        + log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
    )


def _terminate(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run live 5-journey mobile E2E against Stack A.")
    parser.add_argument("--stack-a-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--python-exe", default=sys.executable)
    parser.add_argument("--go-bin", default=os.environ.get("GO_BIN", "go"))
    parser.add_argument("--cargo-bin", default=os.environ.get("CARGO_BIN", "cargo"))
    parser.add_argument("--rustc-bin", default=os.environ.get("RUSTC_BIN", "rustc"))
    parser.add_argument("--report-out", type=Path, default=None)
    parser.add_argument("--keep-workdir", action="store_true")
    args = parser.parse_args()

    stack_a_root = args.stack_a_root.resolve()
    stack_a_src = stack_a_root / "src"
    if not (stack_a_src / "mobe").is_dir():
        raise SystemExit(f"invalid --stack-a-root (missing src/mobe): {stack_a_root}")

    auto_created = args.work_dir is None
    work_dir = Path(tempfile.mkdtemp(prefix="mobe-w4c-e2e-", dir="/var/tmp")) if auto_created else args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    env = _base_env(work_dir)
    bin_dir = work_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    sidecar_bin, relay_bin = bin_dir / "mobe-tailcat", bin_dir / "mobe-tailcat-labrelay"

    sidecar_mod = stack_a_root / "sidecar" / "mobe-tailcat"
    go_env = {**env, "GOFLAGS": "-mod=readonly", "GOTOOLCHAIN": "local"}
    _run([args.go_bin, "build", "-trimpath", "-o", str(sidecar_bin), "./cmd/mobe-tailcat"], env=go_env, cwd=sidecar_mod)
    _run([args.go_bin, "build", "-trimpath", "-o", str(relay_bin), "./cmd/mobe-tailcat-labrelay"], env=go_env, cwd=sidecar_mod)

    tailcat_out = work_dir / "tailcat-host"
    _run(
        [str(REPO_ROOT / "scripts" / "build" / "build-tailcat-mobile.sh"), "host"],
        env={**env, "MOBE_MOBILE_OUT": str(tailcat_out), "GO_BIN": args.go_bin, "CARGO_BIN": args.cargo_bin, "RUSTC_BIN": args.rustc_bin},
        cwd=REPO_ROOT,
    )
    host_lib_dir = tailcat_out / "stripped" / "host-darwin-arm64"
    if not (host_lib_dir / "libmobe_tailcat_mobile.a").is_file():
        raise RuntimeError(f"missing host libmobe_tailcat_mobile.a under {host_lib_dir}")

    relay_proc: subprocess.Popen[str] | None = None
    daemon_procs: list[subprocess.Popen[Any]] = []
    log_handles: list[Any] = []
    try:
        relay_proc = subprocess.Popen([str(relay_bin)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        assert relay_proc.stdout is not None
        relay_line = relay_proc.stdout.readline()
        if not relay_line:
            raise RuntimeError("mobe-tailcat-labrelay exited before emitting DERP JSON")
        derp_cfg = json.loads(relay_line)["derp"]
        daemon_env = {**env, "MOBE_TAILCAT_BINARY": str(sidecar_bin), "MOBE_TAILCAT_DERP": json.dumps(derp_cfg), "PYTHONPATH": str(stack_a_src)}

        pc_specs: dict[str, dict[str, str]] = {}
        for label, dev_id, agent_name in (("pcA", "pc-a", "bot-a"), ("pcB", "pc-b", "bot-b")):
            home = work_dir / dev_id
            _bootstrap_pc_home(args.python_exe, stack_a_src, home, dev_id, daemon_env)
            log_path = work_dir / f"{dev_id}-daemon.log"
            log_file = log_path.open("w", encoding="utf-8")
            log_handles.append(log_file)
            proc = subprocess.Popen([args.python_exe, "-m", "mobe.cli", "daemon", "run"], env={**daemon_env, "MOBE_HOME": str(home)}, stdout=log_file, stderr=subprocess.STDOUT)
            daemon_procs.append(proc)
            _wait_daemon_ready(args.python_exe, stack_a_src, home, daemon_env, proc, log_path)
            created = _pc_cli(args.python_exe, stack_a_src, home, daemon_env, ["agent", "create", "--name", agent_name, "--json"])
            agent_obj = created.get("agent") if isinstance(created.get("agent"), dict) else {}
            agent_uri = str(created.get("actor") or created.get("agentUri") or agent_obj.get("uri") or agent_obj.get("actor") or agent_name)
            _pc_cli(args.python_exe, stack_a_src, home, daemon_env, ["message", "send", "--from", f"user:{TEST_OWNER}", "--to", agent_uri, "--summary", f"seed {dev_id}", "--json", f"seed-hello-{dev_id}"])
            pc_specs[label] = {"home": str(home), "agentUri": agent_uri, "ownerScope": TEST_OWNER_SCOPE, "ownerUri": f"user:{TEST_OWNER}"}

        cfg_path = work_dir / "e2e-config.json"
        report_path = args.report_out.resolve() if args.report_out else (work_dir / "e2e-report.json")
        cfg_path.write_text(json.dumps({"pythonExe": os.path.abspath(args.python_exe), "pythonPath": str(stack_a_src), "workDir": str(work_dir), "pcA": pc_specs["pcA"], "pcB": pc_specs["pcB"]}, indent=2), encoding="utf-8")

        rustflags = (
            f"-L native={host_lib_dir} -l static=mobe_tailcat_mobile "
            "-C link-arg=-framework -C link-arg=CoreFoundation -C link-arg=-framework -C link-arg=Foundation "
            "-C link-arg=-framework -C link-arg=Security -C link-arg=-framework -C link-arg=SystemConfiguration -C link-arg=-lresolv"
        )
        cargo_env = {**daemon_env, "CARGO_TARGET_DIR": str(work_dir / "cargo-target"), "RUSTC": args.rustc_bin, "RUSTFLAGS": rustflags, "MOBE_LIVE_MOBILE_E2E": "1", "MOBE_E2E_CONFIG": str(cfg_path), "MOBE_E2E_REPORT": str(report_path)}
        _run([args.cargo_bin, "test", "--locked", "--offline", "--manifest-path", str(REPO_ROOT / "clients" / "native" / "mobile-bridge" / "Cargo.toml"), "--features", "native-tailcat", "--test", "live_e2e", "--", "--ignored", "--nocapture"], env=cargo_env, cwd=REPO_ROOT)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["derp"] = derp_cfg
        report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    finally:
        for proc in daemon_procs:
            _terminate(proc)
        _terminate(relay_proc)
        for fh in log_handles:
            fh.close()
        if auto_created and not args.keep_workdir:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
