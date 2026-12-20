#!/usr/bin/env python3
"""Exercise isolated script-channel install, upgrade, refusal, and uninstall."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import (
    free_tcp_endpoint,
    refuse_unisolatable_daemon,
)
from _runner_shared.wheel_channel import (
    LoopbackWheelChannel,
    build_channel_wheels,
    run,
)
from mobe.core.app.configuration.daemon_proxy.policy import resolve as resolve_proxy

ROOT = Path(__file__).resolve().parents[2]
INSTALL_SCRIPT = ROOT / "install.sh"
INITIAL_VERSION = "0.4.0.dev0"
UPGRADED_VERSION = "0.4.0"
DEFAULT_TRACK = "stable"
DOWNGRADE_TRACK = "nightly"
MISSING_TRACK = "internal"
RETIRED_FLAG_INVOCATIONS: tuple[tuple[str, ...], ...] = (
    ("daemon", "upgrade", "--source", "local", "--ref", "deadbeef", "--json"),
    ("daemon", "upgrade", "--tag", f"v{UPGRADED_VERSION}", "--json"),
)


def loopback_no_proxy(existing: str | None = None) -> str:
    """Merge shared mandatory loopback NO_PROXY entries with any ambient value."""

    mandatory = resolve_proxy("off", None, (), environ={}, system=lambda: {}).no_proxy
    entries = [item.strip() for item in (existing or "").split(",") if item.strip()]
    for entry in mandatory:
        if entry not in entries:
            entries.append(entry)
    return ",".join(entries)


def version(executable: Path, env: dict[str, str]) -> dict[str, Any]:
    value = json.loads(run(executable, "version", "--json", env=env))
    if not isinstance(value, dict):
        raise TypeError("mobe version --json must return an object")
    return value


def build_isolated_environment(
    root: Path,
    *,
    uv: str,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Prepare isolated directories and environment for E2E-005."""

    home = root / "home"
    xdg_config = home / ".config"
    tool_dir = root / "tools"
    bin_dir = root / "bin"
    cache_dir = root / "cache"
    tmp_dir = root / "tmp"
    py_bin = Path(sys.executable).resolve().parent
    for directory in (home, xdg_config, tool_dir, bin_dir, cache_dir, tmp_dir):
        directory.mkdir(parents=True, exist_ok=True)
    (home / ".mobe").mkdir(mode=0o700, exist_ok=True)
    source = os.environ if base_env is None else base_env
    environment = {
        key: value for key, value in source.items()
        if key in {"MOBE_CARGO", "MOBE_RUSTC"} or (
            not key.startswith(("MOBE_", "HARNESS_", "XDG_", "GIT_"))
            and key not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT",
                            "UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "UV_INSTALL_DIR", "UV_PYTHON"}
        )
    }
    no_proxy = loopback_no_proxy(environment.get("NO_PROXY") or environment.get("no_proxy"))
    path_parts = [
        str(bin_dir),
        str(py_bin),
        str(Path(uv).resolve().parent),
        environment.get("PATH", ""),
    ]
    environment.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg_config),
            "TMPDIR": str(tmp_dir),
            "UV_NO_CONFIG": "1",
            "UV_TOOL_DIR": str(tool_dir),
            "UV_TOOL_BIN_DIR": str(bin_dir),
            "UV_CACHE_DIR": str(cache_dir),
            "UV_LINK_MODE": "copy",
            "UV_NO_PROGRESS": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "GIT_CONFIG_NOSYSTEM": "1",
            "NO_PROXY": no_proxy,
            "no_proxy": no_proxy,
            "PATH": os.pathsep.join(part for part in path_parts if part),
            "MOBE_NETWORK_ISOLATED": "1",
            "MOBE_OWNER": "e2e",
            "MOBE_NODE_ID": "e2e-uv-install-flow",
            "MOBE_ZENOH_LISTEN": free_tcp_endpoint(),
        }
    )
    return environment


def check_install_prerequisites() -> dict[str, str]:
    """Verify required executables and install.sh are present."""

    resolved: dict[str, str] = {}
    for binary in ("uv", "git", "curl", "sh"):
        found = shutil.which(binary)
        if found is None:
            raise AssertionError(f"required executable is missing: {binary}")
        resolved[binary] = found
    if shutil.which("sha256sum") is None and shutil.which("shasum") is None:
        raise AssertionError("required executable is missing: sha256sum or shasum")
    if not INSTALL_SCRIPT.is_file():
        raise AssertionError(f"install script is missing: {INSTALL_SCRIPT}")
    return resolved


def assert_install_receipt(
    receipt_path: Path,
    *,
    track: str,
    installed_version: str,
    wheel_name: str,
    wheel_sha256: str,
    tool_dir: Path,
) -> None:
    """Assert schema-1 install.json fields match the installed wheel."""

    if not receipt_path.is_file():
        raise AssertionError(f"install receipt missing: {receipt_path}")
    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    install = payload.get("install") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("schema") != 1 or not isinstance(install, dict):
        raise AssertionError(f"unexpected install receipt shape: {payload}")
    expected = {
        "method": "wheel",
        "track": track,
        "installed_version": installed_version,
        "wheel_asset_name": wheel_name,
        "wheel_sha256": wheel_sha256.lower(),
        "wheel_sha256_index": wheel_sha256.lower(),
        "digest_verification": "pass",
    }
    for key, value in expected.items():
        if install.get(key) != value:
            raise AssertionError(
                f"install receipt {key} mismatch: expected {value!r}, got {install.get(key)!r}"
            )
    recorded_tool_dir = install.get("tool_dir")
    if (
        not isinstance(recorded_tool_dir, str)
        or Path(recorded_tool_dir).resolve() != tool_dir.resolve()
    ):
        raise AssertionError(
            f"install receipt tool_dir mismatch: expected {tool_dir.resolve()}, "
            f"got {recorded_tool_dir!r}"
        )


def assert_retired_flags_refused(executable: Path, env: dict[str, str]) -> None:
    """Verify retired Git-tag upgrade flags exit 2 without installing."""

    for invocation in RETIRED_FLAG_INVOCATIONS:
        completed = subprocess.run(
            [str(executable), *invocation],
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if completed.returncode != 2:
            raise AssertionError(
                f"retired upgrade flag was not rejected with exit 2: {' '.join(invocation)} "
                f"-> rc={completed.returncode} stdout={completed.stdout!r} stderr={completed.stderr!r}"
            )


def _switch_track(executable: Path, root: Path, env: dict[str, str], track: str) -> None:
    absent_home = root / "absent-home"
    result = json.loads(
        run(
            executable,
            "config",
            "set",
            "updateTrack",
            track,
            "--json",
            env={**env, "MOBE_HOME": str(absent_home)},
        )
    )
    if result.get("ok") is not True or result.get("value") != track or absent_home.exists():
        raise AssertionError(f"failed to switch updateTrack to {track}: {result}")


def assert_digest_refused(
    executable: Path, environment: dict[str, str], receipt_path: Path, *flags: str,
) -> None:
    before = receipt_path.read_bytes()
    installed = version(executable, environment)
    tampered = subprocess.run(
        [str(executable), "daemon", "upgrade", *flags, "--json"],
        env=environment,
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if tampered.returncode == 0:
        raise AssertionError(f"SHA-256 mismatch did not fail: {tampered.stdout}")
    payload = json.loads(tampered.stdout.strip().splitlines()[-1])
    if (
        payload.get("code") != "UPGRADE_CHECK_FAILED"
        or "SHA-256 mismatch" not in str(payload.get("error"))
    ):
        raise AssertionError(f"SHA-256 mismatch failed wrong: {tampered.stdout}")
    if receipt_path.read_bytes() != before or version(executable, environment) != installed:
        raise AssertionError("digest refusal changed the installation or receipt")


def main() -> int:
    tools = check_install_prerequisites()
    uv = tools["uv"]

    with tempfile.TemporaryDirectory(prefix="mobe-uv-install-flow-") as temporary:
        root = Path(temporary)
        home = root / "home"
        tool_dir = root / "tools"
        bin_dir = root / "bin"
        receipt_path = home / ".config" / "mobe" / "install.json"

        environment = build_isolated_environment(root, uv=uv)
        refused = refuse_unisolatable_daemon("uv-install-flow", environment)
        if refused is not None:
            return refused

        prebuilt = os.environ.get("MOBE_TAILCAT_BINARY", "")
        if not Path(prebuilt).is_file() or not os.access(prebuilt, os.X_OK):
            print(
                "RESULT BLOCKED E2E-005 uv-install-flow needs MOBE_TAILCAT_BINARY "
                "(an executable mobe-tailcat) for the wheel build hook"
            )
            return 2
        environment["MOBE_TAILCAT_PREBUILT"] = str(Path(prebuilt).resolve())

        (initial_path, initial_sha), (upgraded_path, upgraded_sha) = build_channel_wheels(
            ROOT, INITIAL_VERSION, UPGRADED_VERSION, root, uv, environment
        )
        executable = bin_dir / "mobe"
        installed = False

        with LoopbackWheelChannel() as channel:
            environment["MOBE_DL_BASE"] = channel.base_url
            channel.publish(DEFAULT_TRACK, initial_path)
            try:
                run(tools["sh"], INSTALL_SCRIPT, env={**environment, "MOBE_TRACK": DEFAULT_TRACK})
                installed = True
                if not executable.is_file() or not os.access(executable, os.X_OK):
                    raise AssertionError("install.sh did not create an executable mobe")
                assert_install_receipt(
                    receipt_path,
                    track=DEFAULT_TRACK,
                    installed_version=INITIAL_VERSION,
                    wheel_name=initial_path.name,
                    wheel_sha256=initial_sha,
                    tool_dir=tool_dir,
                )

                bundled = subprocess.run(
                    [
                        str(tool_dir / "mobe" / "bin" / "python"),
                        "-c",
                        "import json, pathlib, sys; "
                        "from mobe.core.edge.adapters.transport.network.interface import "
                        "locate_tailcat_sidecar, verify_tailcat_sidecar; "
                        "home = pathlib.Path(sys.argv[1]); "
                        "path = locate_tailcat_sidecar(home); "
                        "print(json.dumps({'path': str(path), "
                        "'version': verify_tailcat_sidecar(home)}))",
                        str(home / ".mobe"),
                    ],
                    env=environment,
                    text=True,
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
                if bundled.returncode != 0:
                    raise AssertionError(
                        "the installed wheel has no usable mobe-tailcat: "
                        + (bundled.stderr or bundled.stdout)[-2000:]
                    )
                located = json.loads(bundled.stdout)
                sidecar_path = Path(located["path"]).resolve()
                if (
                    "_bin" not in sidecar_path.parts
                    or not sidecar_path.is_relative_to(tool_dir.resolve())
                    or not os.access(sidecar_path, os.X_OK)
                    or not str(located.get("version") or "").strip()
                ):
                    raise AssertionError(
                        f"mobe-tailcat was not located inside the installed wheel: {located}"
                    )
                if (home / ".mobe" / "secrets" / "login.json").exists():
                    raise AssertionError("locating the sidecar wrote login credentials")

                stable_source = f"{channel.base_url}/wheel/{DEFAULT_TRACK}"
                initial = version(executable, environment)
                if (
                    initial.get("packageVersion") != INITIAL_VERSION
                    or initial.get("localVersion") != "0.4.0-dev.0"
                    or initial.get("installKind") != "script"
                    or initial.get("track") != DEFAULT_TRACK
                    or initial.get("persistentUpdateSource") != stable_source
                ):
                    raise AssertionError(f"unexpected initial version: {initial}")

                assert_retired_flags_refused(executable, environment)

                channel.publish(DEFAULT_TRACK, upgraded_path, digest_override="0" * 64)
                assert_digest_refused(executable, environment, receipt_path)
                channel.publish(DEFAULT_TRACK, upgraded_path)
                upgrade = json.loads(
                    run(executable, "daemon", "upgrade", "--json", env=environment)
                )
                if (
                    not isinstance(upgrade, dict)
                    or upgrade.get("upgraded") is not True
                    or upgrade.get("installKind") != "script"
                    or upgrade.get("track") != DEFAULT_TRACK
                    or upgrade.get("source") != stable_source
                    or upgrade.get("installedVersion") != INITIAL_VERSION
                    or upgrade.get("resolvedVersion") != UPGRADED_VERSION
                    or upgrade.get("resolvedWheel") != upgraded_path.name
                    or upgrade.get("resolvedSha256") != upgraded_sha
                    or upgrade.get("restartRequired") is not False
                ):
                    raise AssertionError(f"script-channel upgrade failed: {upgrade}")
                assert_install_receipt(
                    receipt_path,
                    track=DEFAULT_TRACK,
                    installed_version=UPGRADED_VERSION,
                    wheel_name=upgraded_path.name,
                    wheel_sha256=upgraded_sha,
                    tool_dir=tool_dir,
                )
                upgraded = version(executable, environment)
                if (
                    upgraded.get("packageVersion") != UPGRADED_VERSION
                    or upgraded.get("localVersion") != "0.4.0"
                    or upgraded.get("installKind") != "script"
                    or upgraded.get("track") != DEFAULT_TRACK
                    or upgraded.get("persistentUpdateSource") != stable_source
                ):
                    raise AssertionError(f"unexpected upgraded version: {upgraded}")

                noop = json.loads(
                    run(executable, "daemon", "upgrade", "--json", env=environment)
                )
                if (
                    noop.get("upgraded") is not False
                    or noop.get("track") != DEFAULT_TRACK
                    or noop.get("resolvedVersion") != UPGRADED_VERSION
                    or noop.get("resolvedSha256") != upgraded_sha
                    or noop.get("restartRequired") is not False
                ):
                    raise AssertionError(f"current track did not resolve as a no-op: {noop}")

                channel.publish(DOWNGRADE_TRACK, initial_path)
                _switch_track(executable, root, environment, DOWNGRADE_TRACK)
                downgrade = json.loads(
                    run(executable, "daemon", "upgrade", "--json", env=environment)
                )
                if (
                    downgrade.get("upgraded") is not False
                    or downgrade.get("declinedDowngrade") is not True
                    or downgrade.get("track") != DOWNGRADE_TRACK
                    or downgrade.get("resolvedVersion") != INITIAL_VERSION
                ):
                    raise AssertionError(f"downgrade was not declined: {downgrade}")
                if version(executable, environment).get("packageVersion") != UPGRADED_VERSION:
                    raise AssertionError("declined downgrade changed installed version")

                channel.publish(DOWNGRADE_TRACK, upgraded_path, digest_override="0" * 64)
                before = receipt_path.read_bytes()
                same_version = json.loads(
                    run(executable, "daemon", "upgrade", "--json", env=environment)
                )
                if (
                    same_version.get("upgraded") is not False
                    or same_version.get("resolvedVersion") != UPGRADED_VERSION
                    or same_version.get("resolvedSha256") != "0" * 64
                    or receipt_path.read_bytes() != before
                ):
                    raise AssertionError(f"same version changed the install: {same_version}")
                assert_digest_refused(executable, environment, receipt_path, "--force")
                assert_install_receipt(
                    receipt_path,
                    track=DOWNGRADE_TRACK,
                    installed_version=UPGRADED_VERSION,
                    wheel_name=upgraded_path.name,
                    wheel_sha256=upgraded_sha,
                    tool_dir=tool_dir,
                )

                channel.unpublish(MISSING_TRACK)
                _switch_track(executable, root, environment, MISSING_TRACK)
                raw = subprocess.run(
                    [str(executable), "daemon", "upgrade", "--json"],
                    env=environment,
                    text=True,
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
                if raw.returncode == 0:
                    raise AssertionError(f"missing track manifest did not fail: {raw.stdout}")
                antifallback = json.loads(raw.stdout.strip().splitlines()[-1])
                if (
                    antifallback.get("code") != "UPGRADE_CHECK_FAILED"
                    or MISSING_TRACK not in str(antifallback.get("error"))
                    or "404" not in str(antifallback.get("error"))
                ):
                    raise AssertionError(f"missing track manifest failed wrong: {raw.stdout}")

                run(uv, "tool", "uninstall", "mobe", env=environment)
                installed = False
                if executable.exists() or (tool_dir / "mobe").exists():
                    raise AssertionError("uv uninstall left mobe files behind")
            finally:
                if installed:
                    run(uv, "tool", "uninstall", "mobe", env=environment)

    print(
        "RESULT PASS uv-install-flow "
        f"initial={INITIAL_VERSION} upgraded={UPGRADED_VERSION} uninstalled=true "
        "sidecar=installed-without-identity "
        "channel=script-wheel+receipt "
        "refusals=retired-flags+downgrade+digest+missing-track"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, TypeError, json.JSONDecodeError, OSError, subprocess.TimeoutExpired) as error:
        print(f"RESULT FAIL uv-install-flow {error}")
        raise SystemExit(1) from error
